"""Interactive Claude Code sessions driven from the web app.

One managed `claude` subprocess per open session, spoken to over Claude Code's supported programmatic
interface (the same one the Agent SDK uses):

    claude -p --input-format stream-json --output-format stream-json --verbose
           --include-partial-messages --replay-user-messages
           --permission-mode auto --permission-prompt-tool stdio
           --resume <session-id>            (or --session-id <new uuid> for a new session)

* `--resume <id>` appends to the SAME session id (verified on 2.1.332: no fork without --fork-session).
  The manager double-checks the id reported by the process's `system/init` and stops the process if
  it ever differs.
* Permission prompts arrive as `control_request{subtype:"can_use_tool"}` on stdout and are answered
  with `control_response` on stdin. Nothing is ever auto-approved here: every request becomes an
  Approve/Deny card in the browser; an unanswered request is denied after APPROVAL_TIMEOUT.
* Remote Control is toggled with `control_request{subtype:"remote_control", enabled}`; the response
  carries the claude.ai session URL. It lives as long as the process does.
* Sub-agents / background tasks report through `system/task_*` messages and can be stopped with
  `control_request{subtype:"stop_task", task_id}`.

Safety: a session already open in another `claude` process (~/.claude/sessions/<pid>.json verified
against process start time) or in Claude's remote-control host is refused; one browser tab at a time
drives a session (lock keyed by a per-page-load client id that dies with its WebSocket); at most
MAX_SESSIONS processes; idle processes stop after IDLE_TIMEOUT; the child environment is scrubbed of
Hermes secrets. Every byte read from the process is untrusted data and is only parsed as JSON.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import shutil
import signal
import time
import uuid
from collections import deque
from pathlib import Path
from typing import Awaitable, Callable

from . import claude_sessions as cs
from . import config
from .redact import redact_text

log = logging.getLogger("ham.claude_live")

MAX_SESSIONS = int(os.environ.get("HAM_CC_MAX_SESSIONS", "2"))
IDLE_TIMEOUT = float(os.environ.get("HAM_CC_IDLE_SECONDS", "600"))
REMOTE_IDLE_TIMEOUT = float(os.environ.get("HAM_CC_REMOTE_IDLE_SECONDS", "3600"))
APPROVAL_TIMEOUT = float(os.environ.get("HAM_CC_APPROVAL_SECONDS", "600"))
CONTROL_TIMEOUT = 30.0
REMOTE_CONTROL_TIMEOUT = 60.0
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_TEXT = 100_000
APPROVAL_INPUT_MAX = 400_000      # larger inputs are flagged on the card, never cut silently
STAGED_TOTAL_MAX = 40 * 1024 * 1024
STALL_SECONDS = float(os.environ.get("HAM_CC_STALL_SECONDS", "1800"))
PERMISSION_MODES = ("auto", "default", "acceptEdits", "plan")
CLIENT_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,80}$")
REQ_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
IMAGE_MAGIC = {b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg", b"GIF87a": "image/gif",
               b"GIF89a": "image/gif"}

# The service runs with UMask=0077 for its own files; Claude edits the owner's projects and should
# create files the way a Terminal does.
CHILD_UMASK = int(os.environ.get("HAM_CC_UMASK", "0o002"), 8)

Emit = Callable[[str, dict], Awaitable[None] | None]


class LiveError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = "error", **extra):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.extra = extra

    def to_dict(self) -> dict:
        return {"error": self.message, "code": self.code, **self.extra}


# --------------------------------------------------------------------------------------------
# Environment, binary, allowed project roots
# --------------------------------------------------------------------------------------------

def claude_bin() -> str:
    explicit = os.environ.get("HAM_CLAUDE_BIN")
    if explicit:
        return explicit
    found = shutil.which("claude")
    if found:
        return found
    return str(config.HOME / ".local" / "bin" / "claude")


def _env_file_keys(path: Path) -> set[str]:
    """Variable NAMES defined in an env file (values are never read into memory beyond the line)."""
    keys: set[str] = set()
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=", line)
                if m:
                    keys.add(m.group(1))
    except OSError:
        pass
    return keys


SCRUB_PREFIXES = ("HERMES_", "HAM_", "GATEWAY_")


def child_env(base: dict | None = None) -> dict[str, str]:
    """Environment for a managed claude: no Hermes variables, nothing named in ~/.hermes/.env
    (or a profile .env), and PATH with ~/.local/bin."""
    base = dict(os.environ if base is None else base)
    banned = _env_file_keys(config.HERMES_HOME / ".env") | _env_file_keys(Path(config.GATEWAY_ENV_FILE))
    for p in config.PROFILES:
        banned |= _env_file_keys(config.profile_home(p) / ".env")
    env = {k: v for k, v in base.items() if not k.startswith(SCRUB_PREFIXES) and k not in banned}
    path = env.get("PATH") or "/usr/local/bin:/usr/bin:/bin"
    local_bin = str(config.HOME / ".local" / "bin")
    if local_bin not in path.split(":"):
        path = f"{local_bin}:{path}"
    env["PATH"] = path
    env.setdefault("HOME", str(config.HOME))
    env.pop("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", None)
    return env


def allowed_roots() -> list[Path]:
    roots = [config.HOME]
    extra = os.environ.get("HAM_CC_EXTRA_ROOTS", "")
    roots += [Path(x) for x in extra.split(":") if x.strip()]
    return [r.resolve() for r in roots]


def validate_project_dir(raw: str) -> Path:
    if not isinstance(raw, str) or not raw.strip() or "\0" in raw or len(raw) > 1024:
        raise LiveError("choose a project folder")
    p = Path(os.path.expanduser(raw.strip()))
    if not p.is_absolute():
        raise LiveError("the project folder must be an absolute path")
    try:
        real = p.resolve(strict=True)
    except (OSError, RuntimeError):
        raise LiveError("that folder does not exist", 404)
    if not real.is_dir():
        raise LiveError("that path is not a folder")
    if not any(real == r or r in real.parents for r in allowed_roots()):
        raise LiveError("project folders must be inside your home directory")
    claude_dir = Path(config.CLAUDE_DIR).resolve()
    if real == claude_dir or claude_dir in real.parents:
        raise LiveError("Claude's own data folder can't be a project")
    return real


def known_project_dirs(claude_dir: Path | None = None, limit: int = 40) -> list[dict]:
    """Working directories of existing saved sessions that still exist (for the new-session picker)."""
    seen: dict[str, float] = {}
    for s in cs.list_sessions(claude_dir):
        cwd = s.get("cwd") or s.get("project_path")
        if not cwd or s.get("state") != "saved":
            continue
        if cwd not in seen or s["mtime"] > seen[cwd]:
            seen[cwd] = s["mtime"]
    out = []
    for cwd, mt in sorted(seen.items(), key=lambda kv: kv[1], reverse=True):
        try:
            validate_project_dir(cwd)
        except LiveError:
            continue
        out.append({"path": cwd, "label": cs.project_label("", cwd), "last_used": mt})
        if len(out) >= limit:
            break
    return out


def sniff_image(data: bytes) -> str | None:
    for magic, mime in IMAGE_MAGIC.items():
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _clip(s, n: int) -> str:
    s = "" if s is None else str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


def _safe_url(u) -> str | None:
    if isinstance(u, str) and u.startswith("https://") and len(u) < 2048 and not any(c in u for c in "\"'<> \n"):
        return u
    return None


# --------------------------------------------------------------------------------------------
# One managed process
# --------------------------------------------------------------------------------------------

SEND_NOW_CAP = "interrupt_send_now_v1"


class LiveSession:
    def __init__(self, mgr: "ClaudeLiveManager", sid: str, cwd: Path, project: str | None, *, new: bool,
                 mode: str, owner: str | None, title: str | None = None):
        self.mgr = mgr
        self.sid = sid
        self.cwd = cwd
        self.project = project
        self.new = new
        self.title = title
        self.mode = mode
        self.owner = owner
        self.proc: asyncio.subprocess.Process | None = None
        self.state = "starting"          # starting | ready | busy | stopping | restarting | exited
        self.started_at = time.time()
        self.last_activity = time.monotonic()
        self.exit: dict | None = None
        self.model: str | None = None
        self.status_line: str | None = None     # e.g. "requesting", "compacting"
        self.turn_active = False
        self.caps: set[str] | None = None              # capabilities the CLI advertised on system/init
        self.commands: dict[str, dict] = {}      # our user-message uuid -> {text, state, at, images}
        self.approvals: dict[str, dict] = {}     # request_id -> card
        self.tasks: dict[str, dict] = {}         # task_id -> sub-agent / background task
        self.remote: dict = {"enabled": False, "state": "off"}
        self.usage: dict = {}
        self.context: dict | None = None
        self.cost_total = 0.0
        self.turns = 0
        self.partial: dict | None = None         # {msg_id, blocks: {index: {type, text, name}}, done: n}
        self.pending: dict[str, asyncio.Future] = {}
        self.stderr: deque[str] = deque(maxlen=40)
        self.notes: deque[dict] = deque(maxlen=20)
        self.reader_task: asyncio.Task | None = None
        self.err_task: asyncio.Task | None = None
        self.write_lock = asyncio.Lock()
        self.init_seen = asyncio.Event()
        self._delta_buf: list[dict] = []
        self._delta_flush: asyncio.TimerHandle | None = None
        self._req_seq = 0

    # ------------------------------------------------------------------ process
    def argv(self) -> list[str]:
        a = [self.mgr.bin, "-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose",
             "--include-partial-messages", "--replay-user-messages", "--permission-mode", self.mode,
             "--permission-prompt-tool", "stdio"]
        a += ["--session-id", self.sid] if self.new else ["--resume", self.sid]
        if self.new and self.title:
            a += ["--name", self.title]
        return a

    async def spawn(self):
        self.proc = await asyncio.create_subprocess_exec(
            *self.argv(), cwd=str(self.cwd), env=self.mgr.env_factory(),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=64 * 1024 * 1024, start_new_session=True, umask=CHILD_UMASK)
        self.reader_task = asyncio.create_task(self._read_stdout())
        self.err_task = asyncio.create_task(self._read_stderr())
        try:
            init = await self.control({"subtype": "initialize"}, timeout=CONTROL_TIMEOUT)
            if isinstance(init.get("capabilities"), list):
                self.caps = {c for c in init["capabilities"] if isinstance(c, str)}
        except LiveError:
            if self.proc.returncode is not None:
                raise LiveError(f"Claude Code exited while starting: {self.stderr_tail() or 'no output'}", 502, "start_failed")
            raise
        if self.state == "starting":
            self.state = "ready"
        self.touch()

    def stderr_tail(self) -> str:
        return redact_text(" | ".join(list(self.stderr)[-4:]))[:600]

    @property
    def pid(self) -> int | None:
        return self.proc.pid if self.proc else None

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    def touch(self):
        self.last_activity = time.monotonic()

    async def write(self, obj: dict):
        if not self.alive or self.proc.stdin is None:
            raise LiveError("the Claude Code process is not running", 409, "not_running")
        data = (json.dumps(obj, ensure_ascii=False) + "\n").encode()
        async with self.write_lock:
            try:
                self.proc.stdin.write(data)
                await self.proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError) as exc:
                raise LiveError("the Claude Code process closed its input", 409, "not_running") from exc

    async def control(self, request: dict, timeout: float = CONTROL_TIMEOUT) -> dict:
        self._req_seq += 1
        rid = f"ham_{self._req_seq}_{uuid.uuid4().hex[:8]}"
        fut = asyncio.get_running_loop().create_future()
        self.pending[rid] = fut
        try:
            await self.write({"type": "control_request", "request_id": rid, "request": request})
            try:
                resp = await asyncio.wait_for(fut, timeout)
            except asyncio.TimeoutError:
                raise LiveError(f"Claude Code did not answer {request.get('subtype')} in time", 504, "timeout")
        finally:
            self.pending.pop(rid, None)
        if resp.get("subtype") == "error":
            raise LiveError(_clip(resp.get("error") or "Claude Code refused the request", 400), 409, "refused")
        r = resp.get("response")
        return r if isinstance(r, dict) else {}

    async def stop(self, reason: str):
        if not self.proc:
            return
        if self.state not in ("exited",):
            self.state = "stopping"
        if self.exit is None:  # before signalling, so the reader doesn't report it as a crash
            self.exit = {"reason": reason, "code": None, "at": time.time()}
        self.mgr._notify_state(self)
        for rid, card in list(self.approvals.items()):
            card["status"] = "cancelled"
        self.approvals.clear()
        try:
            if self.proc.stdin and not self.proc.stdin.is_closing():
                self.proc.stdin.close()
        except Exception:  # noqa: BLE001
            pass
        for sig, wait in ((None, 6.0), (signal.SIGTERM, 5.0), (signal.SIGKILL, 5.0)):
            if self.proc.returncode is not None:
                break
            if sig is not None:
                try:
                    os.killpg(self.proc.pid, sig)
                except (ProcessLookupError, PermissionError):
                    try:
                        self.proc.send_signal(sig)
                    except ProcessLookupError:
                        pass
            try:
                await asyncio.wait_for(self.proc.wait(), wait)
            except asyncio.TimeoutError:
                continue
        self.kill_group()
        self.exit["code"] = self.proc.returncode

    def kill_group(self, sig=signal.SIGTERM):
        """Leftover children of the session (background shells, MCP servers) share its process group."""
        if self.proc is None:
            return
        try:
            os.killpg(self.proc.pid, sig)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    # ------------------------------------------------------------------ reading
    async def _read_stderr(self):
        assert self.proc and self.proc.stderr
        while True:
            line = await self.proc.stderr.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").rstrip()
            if text:
                self.stderr.append(_clip(text, 400))

    async def _read_stdout(self):
        assert self.proc and self.proc.stdout
        try:
            while True:
                try:
                    line = await self.proc.stdout.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    continue
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except Exception:  # noqa: BLE001 - ValueError, RecursionError on absurd nesting, ...
                    continue
                if isinstance(msg, dict):
                    self.touch()
                    try:
                        await self._dispatch(msg)
                    except Exception:  # noqa: BLE001 - one odd message must not kill the session
                        log.exception("claude live: failed to handle a %s message", msg.get("type"))
        finally:
            if self.proc.returncode is None:
                # the reader stopped while the process lives on: never leave it running unread
                self.kill_group(signal.SIGTERM)
                try:
                    await asyncio.wait_for(self.proc.wait(), 5)
                except asyncio.TimeoutError:
                    self.kill_group(signal.SIGKILL)
            rc = await self.proc.wait()
            self.kill_group()
            for fut in self.pending.values():
                if not fut.done():
                    fut.set_result({"subtype": "error", "error": "the Claude Code process exited"})
            if self.exit is None:
                self.exit = {"reason": "exited", "code": rc, "at": time.time()}
            self.state = "exited"
            self.turn_active = False
            self.approvals.clear()
            self.remote = {"enabled": False, "state": "off"}
            for t in self.tasks.values():
                if t.get("status") == "running":
                    t["status"] = "stopped"
            if rc not in (0, None) and self.exit.get("reason") == "exited":
                self.exit["detail"] = self.stderr_tail()
            await self.mgr._on_exit(self)

    async def _dispatch(self, m: dict):
        t = m.get("type")
        if t == "control_response":
            r = m.get("response") or {}
            fut = self.pending.get(str(r.get("request_id")))
            if fut and not fut.done():
                fut.set_result(r)
            return
        if t == "control_request":
            await self._on_control_request(m)
            return
        if t == "control_cancel_request":
            rid = str(m.get("request_id"))
            if self.approvals.pop(rid, None) is not None:
                await self.emit({"k": "approval_done", "id": rid, "decision": "cancelled"})
                self.mgr._notify_state(self)
            return
        if t == "stream_event":
            if m.get("parent_tool_use_id"):
                return
            self._on_stream(m.get("event") or {})
            return
        if t == "assistant":
            if m.get("parent_tool_use_id"):
                return
            msg = m.get("message") or {}
            if self.partial and self.partial.get("msg_id") == msg.get("id"):
                self.partial["done"] = self.partial.get("done", 0) + len(msg.get("content") or [])
            if isinstance(msg.get("model"), str):
                self.model = msg["model"]
            items = cs.entry_items(m)
            done = self.partial.get("done") if self.partial and self.partial.get("msg_id") == msg.get("id") else None
            await self.emit({"k": "items", "items": items, "msg": msg.get("id"), "done": done})
            return
        if t == "user":
            if m.get("parent_tool_use_id"):
                return
            u = m.get("uuid")
            cmd = self.commands.get(u) if isinstance(u, str) else None
            if cmd is not None:
                cmd["state"] = "started"
            items = cs.entry_items(m)
            if items:
                await self.emit({"k": "items", "items": items})
            if cmd is not None:
                self.mgr._notify_state(self)
            return
        if t == "command_lifecycle":
            cu = m.get("command_uuid")
            cmd = self.commands.get(cu) if isinstance(cu, str) else None
            st = m.get("state")
            if cmd is not None and isinstance(st, str):
                cmd["state"] = st
                if st in ("completed", "cancelled", "failed"):
                    self.commands.pop(cu, None)
                self.mgr._notify_state(self)
            return
        if t == "result":
            await self._on_result(m)
            return
        if t == "system":
            await self._on_system(m)
            return
        if t == "rate_limit_event":
            info = m.get("rate_limit_info") or {}
            if info.get("status") not in (None, "allowed", "allowed_warning"):
                await self.note("warn", f"Rate limit: {_clip(info.get('status'), 40)}")
            return

    def _on_stream(self, ev: dict):
        et = ev.get("type")
        if et == "message_start":
            mid = (ev.get("message") or {}).get("id")
            self.partial = {"msg_id": mid, "blocks": {}, "done": 0}
            self.status_line = None
            self._queue_delta({"k": "pstart", "msg": mid})
            return
        if not self.partial:
            return
        if et == "content_block_start":
            idx = ev.get("index")
            cb = ev.get("content_block") or {}
            bt = cb.get("type")
            if not isinstance(idx, int) or bt not in ("text", "thinking", "tool_use", "redacted_thinking"):
                return
            blk = {"type": bt, "text": "", "name": _clip(cb.get("name"), 80) if bt == "tool_use" else None}
            self.partial["blocks"][idx] = blk
            self._queue_delta({"k": "pblock", "msg": self.partial["msg_id"], "index": idx, "type": bt, "name": blk["name"]})
        elif et == "content_block_delta":
            idx = ev.get("index")
            d = ev.get("delta") or {}
            blk = self.partial["blocks"].get(idx)
            if blk is None:
                return
            chunk = d.get("text") if d.get("type") == "text_delta" else d.get("thinking") if d.get("type") == "thinking_delta" \
                else d.get("partial_json") if d.get("type") == "input_json_delta" else None
            if isinstance(chunk, str) and chunk:
                if len(blk["text"]) < 400_000:
                    blk["text"] += chunk
                self._queue_delta({"k": "delta", "msg": self.partial["msg_id"], "index": idx, "text": chunk})
        elif et == "message_stop":
            self._queue_delta({"k": "pstop", "msg": self.partial["msg_id"]})

    def _queue_delta(self, d: dict):
        """Coalesce stream deltas into one browser frame per ~50 ms."""
        self._delta_buf.append(d)
        if self._delta_flush is None:
            loop = asyncio.get_running_loop()
            self._delta_flush = loop.call_later(0.05, lambda: asyncio.ensure_future(self._flush_deltas()))

    async def _flush_deltas(self):
        if self._delta_flush is not None:
            self._delta_flush.cancel()
        self._delta_flush = None
        buf, self._delta_buf = self._delta_buf, []
        merged: list[dict] = []
        for d in buf:
            if d["k"] == "delta" and merged and merged[-1]["k"] == "delta" and merged[-1]["index"] == d["index"] \
                    and merged[-1]["msg"] == d["msg"]:
                merged[-1]["text"] += d["text"]
            else:
                merged.append(dict(d))
        if merged:
            await self.emit({"k": "stream", "ops": merged})

    async def _on_result(self, m: dict):
        # Messages already "started" were folded into the turn that just ended; only ones still waiting
        # in Claude's queue (or not yet acknowledged) start another turn.
        for k in [k for k, c in self.commands.items() if c.get("state") not in ("queued", "sending")]:
            self.commands.pop(k, None)  # folded into the turn that just ended
        self.turn_active = any(c.get("state") in ("queued", "sending") for c in self.commands.values())
        self.partial = None
        self.status_line = None
        self.turns += 1
        cost = m.get("total_cost_usd")
        if isinstance(cost, (int, float)):
            self.cost_total = float(cost)  # cumulative for this process
        u = m.get("usage") or {}
        self.usage = {k: u.get(k) for k in ("input_tokens", "output_tokens", "cache_read_input_tokens",
                                            "cache_creation_input_tokens") if isinstance(u.get(k), int)}
        mu = m.get("modelUsage") or {}
        win = next((v.get("contextWindow") for v in mu.values() if isinstance(v, dict) and v.get("contextWindow")), None)
        if win:
            self.usage["context_window"] = win
        if not self.turn_active and self.state in ("busy", "ready"):
            self.state = "ready"
        res = {"k": "result", "subtype": _clip(m.get("subtype"), 40), "is_error": bool(m.get("is_error")),
               "duration_ms": m.get("duration_ms"), "num_turns": m.get("num_turns"),
               "cost": self.cost_total, "usage": self.usage,
               "denials": len(m.get("permission_denials") or []),
               "error": _clip(m.get("result"), 600) if m.get("is_error") else None}
        await self.emit(res)
        self.mgr._notify_state(self)
        self.mgr.spawn_bg(self._refresh_context())

    async def _refresh_context(self):
        try:
            r = await self.control({"subtype": "get_context_usage"}, timeout=15)
        except LiveError:
            return
        self.context = {k: r.get(k) for k in ("totalTokens", "maxTokens", "percentage", "model", "autoCompactThreshold")
                        if isinstance(r.get(k), (int, float, str))}
        self.mgr._notify_state(self)

    async def _on_system(self, m: dict):
        st = m.get("subtype")
        if st == "init":
            sid = m.get("session_id")
            if sid != self.sid:
                log.error("claude live: process reported session %s instead of %s; stopping it", sid, self.sid)
                await self.note("err", "Claude Code switched to a different session id; the process was stopped so nothing forks.")
                asyncio.ensure_future(self.mgr.stop(self.sid, None, reason="forked", force=True))
                return
            if isinstance(m.get("model"), str):
                self.model = m["model"]
            if m.get("permissionMode") in PERMISSION_MODES:
                self.mode = m["permissionMode"]
            if isinstance(m.get("capabilities"), list):
                self.caps = {c for c in m["capabilities"] if isinstance(c, str)}
            self.init_seen.set()
            self.mgr._notify_state(self)
        elif st == "status":
            s = m.get("status")
            self.status_line = _clip(s, 40) if isinstance(s, str) and s else None
            if isinstance(m.get("permissionMode"), str) and m["permissionMode"] in PERMISSION_MODES:
                self.mode = m["permissionMode"]
            self.mgr._notify_state(self)
        elif st in ("task_started", "task_progress", "task_notification", "task_updated"):
            self._on_task(st, m)
            self.mgr._notify_state(self)
        elif st == "bridge_state":
            state = m.get("state")
            if isinstance(state, str):
                self.remote["state"] = _clip(state, 40)
                if state in ("failed", "disconnected", "off"):
                    self.remote["enabled"] = state != "off" and self.remote.get("enabled", False) and state != "failed"
                if m.get("detail"):
                    self.remote["detail"] = _clip(m.get("detail"), 300)
                self.mgr._notify_state(self)
        elif st == "compact_boundary":
            await self.note("info", "Conversation compacted to free up context.")
        elif st == "api_retry":
            await self.note("warn", f"API error, retrying (attempt {m.get('attempt', '?')})")
        elif st in ("model_fallback", "model_refusal_fallback"):
            await self.note("warn", _clip(m.get("message") or "Model fallback", 300))

    def _on_task(self, st: str, m: dict):
        tid = m.get("task_id")
        if not isinstance(tid, str) or not TASK_ID_RE.match(tid):
            return
        t = self.tasks.setdefault(tid, {"task_id": tid, "status": "running", "started_at": time.time()})
        if st == "task_started":
            t.update({"tool_use_id": _clip(m.get("tool_use_id"), 80) or None, "description": _clip(m.get("description"), 300),
                      "subagent_type": _clip(m.get("subagent_type"), 80) or None, "task_type": _clip(m.get("task_type"), 40),
                      "background": bool(m.get("is_backgrounded")), "prompt": _clip(m.get("prompt"), 2000) or None})
        elif st == "task_progress":
            u = m.get("usage") or {}
            t.update({"total_tokens": u.get("total_tokens"), "tool_uses": u.get("tool_uses"), "duration_ms": u.get("duration_ms"),
                      "last_tool": _clip(m.get("last_tool_name"), 60) or None, "summary": _clip(m.get("summary"), 600) or t.get("summary")})
            if m.get("subagent_type"):
                t["subagent_type"] = _clip(m.get("subagent_type"), 80)
        elif st == "task_updated":
            patch = m.get("patch") or {}
            if isinstance(patch.get("status"), str):
                t["status"] = _clip(patch["status"], 20)
        elif st == "task_notification":
            t["status"] = _clip(m.get("status") or "completed", 20)
            if m.get("summary"):
                t["summary"] = _clip(m.get("summary"), 2000)
            u = m.get("usage") or {}
            if isinstance(u, dict) and u.get("total_tokens"):
                t["total_tokens"] = u.get("total_tokens")
            t["ended_at"] = time.time()
        if len(self.tasks) > 200:
            for k in list(self.tasks)[:50]:
                if self.tasks[k].get("status") != "running":
                    self.tasks.pop(k, None)

    async def _on_control_request(self, m: dict):
        rid = m.get("request_id")
        req = m.get("request") or {}
        if not isinstance(rid, str) or not REQ_ID_RE.match(rid):
            return
        if req.get("subtype") != "can_use_tool":
            # hooks, SDK MCP servers, elicitations: not offered by this host
            await self.write({"type": "control_response", "response": {
                "subtype": "error", "request_id": rid, "error": f"{_clip(req.get('subtype'), 40)} is not supported by Hermes Agent Manager"}})
            return
        inp = req.get("input") if isinstance(req.get("input"), dict) else {}
        full_input = json.dumps(inp, ensure_ascii=False, indent=1)
        card = {
            "id": rid, "tool": _clip(req.get("display_name") or req.get("tool_name"), 80),
            "tool_name": _clip(req.get("tool_name"), 120),
            "description": _clip(req.get("description") or req.get("title"), 600),
            "input": _clip(full_input, APPROVAL_INPUT_MAX), "input_size": len(full_input),
            "input_truncated": len(full_input) > APPROVAL_INPUT_MAX,
            "blocked_path": _clip(req.get("blocked_path"), 500) or None,
            "reason": _clip(req.get("decision_reason"), 1200) or None,
            "tool_use_id": _clip(req.get("tool_use_id"), 80) or None,
            "created": time.time(), "expires": time.time() + self.mgr.approval_timeout,
            "_input": inp, "_mono": time.monotonic(),
        }
        self.approvals[rid] = card
        await self.emit({"k": "approval", "card": public_card(card)})
        self.mgr._notify_state(self)

    async def answer(self, rid: str, allow: bool, message: str = "", *, by: str = "owner") -> None:
        card = self.approvals.pop(rid, None)
        if card is None:
            raise LiveError("that approval is no longer pending", 404, "gone")
        if allow:
            resp = {"behavior": "allow", "updatedInput": card["_input"]}
        else:
            resp = {"behavior": "deny", "message": message or "The owner denied this action in Hermes Agent Manager."}
        await self.write({"type": "control_response", "response": {"subtype": "success", "request_id": rid, "response": resp}})
        await self.emit({"k": "approval_done", "id": rid, "decision": "allow" if allow else "deny", "by": by})
        self.mgr._notify_state(self)

    async def note(self, level: str, text: str):
        n = {"level": level, "text": text, "at": time.time()}
        self.notes.append(n)
        await self.emit({"k": "note", **n})

    async def emit(self, ev: dict):
        if ev.get("k") != "stream" and self._delta_buf:
            await self._flush_deltas()  # keep stream text ahead of the items/result that complete it
        await self.mgr._emit(self.sid, {"type": "cc", "sid": self.sid, "ev": ev})

    # ------------------------------------------------------------------ snapshot
    def snapshot(self) -> dict:
        partial = None
        if self.partial and self.state != "exited":
            blocks = sorted(self.partial["blocks"].items())
            partial = {"msg": self.partial["msg_id"], "done": self.partial.get("done", 0),
                       "blocks": [{"index": i, "type": b["type"], "name": b["name"], "text": b["text"][-200_000:]} for i, b in blocks]}
        return {
            "sid": self.sid, "managed": True, "state": self.state, "pid": self.pid, "owner": self.owner,
            "cwd": str(self.cwd), "project": self.project, "new": self.new, "mode": self.mode, "model": self.model,
            "status_line": self.status_line, "busy": self.turn_active, "send_now": None if self.caps is None else SEND_NOW_CAP in self.caps,
            "started_at": self.started_at,
            "idle_for": round(time.monotonic() - self.last_activity, 1),
            "idle_limit": self.mgr.idle_limit(self),
            "queue": [{"uuid": k, "text": _clip(v["text"], 300), "images": v.get("images", 0), "state": v["state"]}
                      for k, v in self.commands.items() if v["state"] == "queued" and v.get("was_queued")],
            "approvals": [public_card(c) for c in self.approvals.values()],
            "tasks": sorted(self.tasks.values(), key=lambda t: t.get("started_at", 0), reverse=True)[:50],
            "remote": dict(self.remote), "usage": self.usage, "context": self.context,
            "cost": round(self.cost_total, 4), "turns": self.turns, "exit": self.exit,
            "notes": list(self.notes)[-5:], "partial": partial,
        }


def public_card(card: dict) -> dict:
    return {k: v for k, v in card.items() if not k.startswith("_")}


# --------------------------------------------------------------------------------------------
# Manager
# --------------------------------------------------------------------------------------------

class ClaudeLiveManager:
    def __init__(self, *, bin_path: str | None = None, claude_dir: Path | None = None, max_sessions: int | None = None,
                 idle_timeout: float | None = None, approval_timeout: float | None = None,
                 remote_idle_timeout: float | None = None,
                 env_factory: Callable[[], dict] | None = None,
                 busy_probe: Callable[[str, set[int]], dict | None] | None = None,
                 client_alive: Callable[[str], bool] | None = None,
                 on_created: Callable[[str, Path], None] | None = None):
        self.bin = bin_path or claude_bin()
        self.claude_dir = claude_dir
        self.max_sessions = max_sessions or MAX_SESSIONS
        self.idle_timeout = idle_timeout if idle_timeout is not None else IDLE_TIMEOUT
        self.remote_idle_timeout = remote_idle_timeout if remote_idle_timeout is not None else REMOTE_IDLE_TIMEOUT
        self.stall_seconds = STALL_SECONDS
        self._bg: set[asyncio.Task] = set()
        self.approval_timeout = approval_timeout if approval_timeout is not None else APPROVAL_TIMEOUT
        self.env_factory = env_factory or child_env
        self.busy_probe = busy_probe or self._default_busy_probe
        self.client_alive = client_alive or (lambda c: True)
        self.on_created = on_created  # e.g. record a web-created session as the owner's
        self.sessions: dict[str, LiveSession] = {}
        self.recent_exits: dict[str, dict] = {}
        self.staged: dict[str, dict] = {}
        self.listeners: set[Callable[[str, dict], Awaitable[None]]] = set()
        self._start_lock = asyncio.Lock()
        self._reaper: asyncio.Task | None = None

    # ------------------------------------------------------------------ lifecycle
    def spawn_bg(self, coro):
        """Fire-and-forget with a kept reference (so the task can't be collected mid-flight)."""
        t = asyncio.ensure_future(coro)
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    def start_reaper(self, interval: float = 10.0):
        if self._reaper is None:
            self._reaper = asyncio.create_task(self._reap_loop(interval))

    async def close(self):
        if self._reaper:
            self._reaper.cancel()
            self._reaper = None
        await asyncio.gather(*(s.stop("server shutdown") for s in list(self.sessions.values())), return_exceptions=True)

    async def _reap_loop(self, interval: float):
        while True:
            await asyncio.sleep(interval)
            try:
                await self.reap()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("claude live reaper failed")

    def idle_limit(self, s: LiveSession) -> float:
        return self.remote_idle_timeout if s.remote.get("enabled") else self.idle_timeout

    async def reap(self):
        now = time.monotonic()
        for s in list(self.sessions.values()):
            for rid, card in list(s.approvals.items()):
                if now - card["_mono"] >= self.approval_timeout:
                    try:
                        await s.answer(rid, False, "No answer from the owner within 10 minutes, so this was denied.", by="timeout")
                        await s.note("warn", f"Approval for {card['tool']} timed out and was denied.")
                    except LiveError:
                        pass
            if s.owner and not self.client_alive(s.owner):
                s.owner = None
                self._notify_state(s)
            tasks_running = any(t.get("status") == "running" for t in s.tasks.values())
            silent = now - s.last_activity
            if s.turn_active and not s.approvals and silent >= max(self.stall_seconds, self.idle_limit(s)):
                # nothing from the process for a long time although a turn looks active: the turn is
                # treated as over (e.g. a lifecycle event never came), so the idle rule applies again
                log.warning("claude live: %s busy but silent for %ds; treating the turn as ended", s.sid, silent)
                s.turn_active = False
                s.commands.clear()
                if s.state == "busy":
                    s.state = "ready"
                await s.note("warn", "No activity from Claude Code for a long time; the turn was marked as ended.")
                self._notify_state(s)
            busy = s.turn_active or s.approvals or tasks_running or s.state in ("starting", "stopping", "restarting")
            if s.alive and not busy and now - s.last_activity >= self.idle_limit(s):
                log.info("claude live: stopping idle session %s", s.sid)
                await self.stop(s.sid, None, reason="idle", force=True)
        cutoff = time.time() - 300
        for k in [k for k, v in self.staged.items() if v["at"] < cutoff]:
            self.staged.pop(k, None)
        for k in [k for k, v in self.recent_exits.items() if v.get("at", 0) < time.time() - 3600]:
            self.recent_exits.pop(k, None)

    # ------------------------------------------------------------------ events
    async def _emit(self, sid: str, msg: dict):
        for fn in list(self.listeners):
            try:
                await fn(sid, msg)
            except Exception:  # noqa: BLE001
                log.exception("claude live listener failed")

    def _notify_state(self, s: LiveSession):
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if getattr(s, "_state_pending", False):
            return
        s._state_pending = True

        def fire():
            s._state_pending = False
            self.spawn_bg(self._emit(s.sid, {"type": "cc_state", "sid": s.sid, "state": s.snapshot()}))
            self.spawn_bg(self._emit("*", {"type": "cc_managed", "sessions": self.summary()}))
        loop.call_later(0.03, fire)

    async def _on_exit(self, s: LiveSession):
        if self.sessions.get(s.sid) is s:
            self.sessions.pop(s.sid, None)
        self.recent_exits[s.sid] = {**(s.exit or {}), "at": time.time()}
        await self._emit(s.sid, {"type": "cc_state", "sid": s.sid, "state": s.snapshot()})
        await self._emit("*", {"type": "cc_managed", "sessions": self.summary()})

    def summary(self) -> list[dict]:
        return [{"sid": s.sid, "state": s.state, "busy": s.turn_active, "pid": s.pid, "cwd": str(s.cwd),
                 "approvals": len(s.approvals), "remote": bool(s.remote.get("enabled")), "owner": s.owner,
                 "started_at": s.started_at, "title": s.title} for s in self.sessions.values()]

    def pids(self) -> set[int]:
        return {s.pid for s in self.sessions.values() if s.pid}

    def snapshot(self, sid: str) -> dict:
        s = self.sessions.get(sid)
        if s:
            return s.snapshot()
        return {"sid": sid, "managed": False, "state": "stopped", "exit": self.recent_exits.get(sid)}

    # ------------------------------------------------------------------ checks
    def _default_busy_probe(self, sid: str, ours: set[int]) -> dict | None:
        """Who else has this session open: a live claude process (registry verified against process start time)."""
        for p in cs.running_processes(self.claude_dir):
            if p.get("session_id") == sid and p["pid"] not in ours:
                return {"kind": "process", "pid": p["pid"], "uptime": p.get("uptime"), "cwd": p.get("cwd"),
                        "entrypoint": p.get("entrypoint"), "process_kind": p.get("kind"), "name": p.get("name"),
                        "headless": p.get("headless"), "status": p.get("status")}
        # Remote Control history, or the remote-control host merely running, is not a reason to refuse:
        # only a live process (above) is.
        return None

    def _resolve_saved(self, sid: str) -> tuple[str, Path, str | None]:
        if not isinstance(sid, str) or not cs.SESSION_ID_RE.fullmatch(sid):
            raise LiveError("invalid session id")
        found = cs.find_session(sid, self.claude_dir)
        if not found:
            raise LiveError("session not found", 404, "not_found")
        state, proj, path = found
        if state != "saved":
            raise LiveError("archived sessions are read-only; restore it first", 409, "archived")
        summ = cs.summarize(path)
        cwd = summ.get("cwd") or cs.project_to_path(proj)
        try:
            real = validate_project_dir(cwd)
        except LiveError as exc:
            raise LiveError(f"the session's project folder is not usable ({exc.message}): {cwd}", 409, "bad_cwd")
        return proj, real, summ.get("title")

    def _check_owner(self, s: LiveSession, client: str, *, claim: bool = False, take: bool = False):
        if s.owner and s.owner != client and self.client_alive(s.owner) and not take:
            raise LiveError("This session is being driven from another tab. Take over here to continue.", 423, "locked")
        if claim or s.owner is None or take or (s.owner != client and not self.client_alive(s.owner)):
            if s.owner != client:
                prev = s.owner
                s.owner = client
                if prev and prev != client:
                    asyncio.ensure_future(s.emit({"k": "taken_over", "by": client, "prev": prev}))
                self._notify_state(s)

    def _require(self, sid: str, client: str) -> LiveSession:
        s = self.sessions.get(sid)
        if not s or not s.alive:
            raise LiveError("this session is not running in the web app", 409, "not_running")
        if s.state == "stopping":
            raise LiveError("this session is stopping; try again in a few seconds", 409, "stopping")
        if s.owner != client:
            if s.owner and self.client_alive(s.owner):
                raise LiveError("This session is being driven from another tab. Take over here to continue.", 423, "locked")
            s.owner = client
            self._notify_state(s)
        return s

    def _check_capacity(self):
        live = [s for s in self.sessions.values() if s.alive]
        if len(live) >= self.max_sessions:
            raise LiveError(f"{len(live)} Claude Code sessions are already running in the web app (limit {self.max_sessions}). "
                            "Stop one first.", 429, "capacity", live=self.summary())

    # ------------------------------------------------------------------ operations
    async def start(self, sid: str, client: str, *, mode: str = "auto", take: bool = False) -> dict:
        _check_client(client)
        if mode not in PERMISSION_MODES:
            raise LiveError("unknown permission mode")
        async with self._start_lock:
            s = self.sessions.get(sid)
            if s and s.alive:
                self._check_owner(s, client, claim=True, take=take)
                return s.snapshot()
            proj, cwd, title = await asyncio.to_thread(self._resolve_saved, sid)
            who = await asyncio.to_thread(self.busy_probe, sid, self.pids())
            if who:
                raise LiveError(_busy_message(who), 409, "busy", who=who)
            self._check_capacity()
            s = LiveSession(self, sid, cwd, proj, new=False, mode=mode, owner=client, title=title)
            self.sessions[sid] = s
            try:
                await s.spawn()
            except Exception as exc:
                if self.sessions.get(sid) is s:
                    self.sessions.pop(sid, None)
                if s.alive:
                    await s.stop("start failed")
                if isinstance(exc, LiveError):
                    raise
                raise LiveError(f"could not start Claude Code: {exc}", 502, "start_failed")
            log.info("claude live: resumed %s in %s (pid %s)", sid, cwd, s.pid)
            self._notify_state(s)
            return s.snapshot()

    async def create(self, client: str, cwd_raw: str, *, mode: str = "auto", title: str | None = None) -> dict:
        _check_client(client)
        if mode not in PERMISSION_MODES:
            raise LiveError("unknown permission mode")
        cwd = await asyncio.to_thread(validate_project_dir, cwd_raw)
        title = " ".join(str(title or "").split())[:120] or None
        async with self._start_lock:
            self._check_capacity()
            sid = str(uuid.uuid4())
            s = LiveSession(self, sid, cwd, None, new=True, mode=mode, owner=client, title=title)
            self.sessions[sid] = s
            try:
                await s.spawn()
            except Exception as exc:
                if self.sessions.get(sid) is s:
                    self.sessions.pop(sid, None)
                if s.alive:
                    await s.stop("start failed")
                if isinstance(exc, LiveError):
                    raise
                raise LiveError(f"could not start Claude Code: {exc}", 502, "start_failed")
            log.info("claude live: new session %s in %s (pid %s)", sid, cwd, s.pid)
            if self.on_created:
                try:
                    await asyncio.to_thread(self.on_created, sid, cwd)
                except Exception:  # noqa: BLE001 - classification is cosmetic; never fail the start
                    log.exception("claude live: on_created hook failed for %s", sid)
            self._notify_state(s)
            return s.snapshot()

    def stage_image(self, data_b64: str, name: str = "image") -> dict:
        try:
            raw = base64.b64decode(data_b64 or "", validate=True)
        except (ValueError, TypeError):
            raise LiveError("the image is not valid base64")
        if not raw:
            raise LiveError("empty image")
        if len(raw) > MAX_IMAGE_BYTES:
            raise LiveError("images up to 5 MB")
        mime = sniff_image(raw)
        if not mime:
            raise LiveError("only PNG, JPEG, GIF and WebP images")
        while self.staged and (len(self.staged) >= 64 or
                               sum(len(v["b64"]) for v in self.staged.values()) + len(raw) * 4 // 3 > STAGED_TOTAL_MAX):
            oldest = min(self.staged, key=lambda k: self.staged[k]["at"])
            self.staged.pop(oldest, None)
        handle = uuid.uuid4().hex
        self.staged[handle] = {"mime": mime, "b64": base64.b64encode(raw).decode(), "name": _clip(name, 120), "at": time.time()}
        return {"handle": handle, "mime": mime, "bytes": len(raw)}

    async def send(self, sid: str, client: str, text: str, images: list[str] | None = None, *, mode: str = "auto") -> dict:
        _check_client(client)
        text = text if isinstance(text, str) else ""
        if len(text) > MAX_TEXT:
            raise LiveError("message too long")
        handles = [h for h in (images or []) if isinstance(h, str)][:8]
        for h in handles:
            if h not in self.staged:
                raise LiveError("an attached image expired; attach it again", 410, "image_expired")
        if not text.strip() and not handles:
            raise LiveError("message is empty")
        s = self.sessions.get(sid)
        if not s or not s.alive:
            await self.start(sid, client, mode=mode)
        s = self._require(sid, client)
        # Someone may have opened this session in a terminal since the web process started.
        who = await asyncio.to_thread(self.busy_probe, sid, self.pids())
        if who and who.get("kind") == "process":
            raise LiveError(_busy_message(who) + " Stop the web session before continuing there.", 409, "busy", who=who)
        imgs = []
        for h in handles:
            st = self.staged.pop(h, None)
            if not st:
                raise LiveError("an attached image expired; attach it again", 410, "image_expired")
            imgs.append(st)
        content: list[dict] | str
        if imgs:
            content = [{"type": "image", "source": {"type": "base64", "media_type": i["mime"], "data": i["b64"]}} for i in imgs]
            if text.strip():
                content.append({"type": "text", "text": text})
        else:
            content = text
        u = str(uuid.uuid4())
        queued = s.turn_active
        s.commands[u] = {"text": text, "images": len(imgs), "state": "queued" if queued else "sending", "at": time.time(),
                         "was_queued": queued}
        await s.write({"type": "user", "uuid": u, "session_id": sid, "parent_tool_use_id": None,
                       "message": {"role": "user", "content": content}})
        s.turn_active = True
        s.new = False
        if s.state == "ready":
            s.state = "busy"
        s.touch()
        self._notify_state(s)
        return {"uuid": u, "queued": queued}

    async def send_now(self, sid: str, client: str, msg_uuid: str | None = None, text: str | None = None,
                       images: list[str] | None = None, *, mode: str = "auto") -> dict:
        """Force a message into the running turn instead of leaving it queued (the Claude app's Send now).

        Uses the CLI's own `interrupt` control request with send_now:true, which moves what the turn waits on to
        the background so the turn takes the waiting message in (or, failing that, ends the turn so it runs next);
        it cancels nothing else that is queued. With `text` the message is sent first (queued) and then pushed.
        An idle session just sends normally. A CLI that does not advertise `interrupt_send_now_v1` is refused
        (it would treat the request as a plain Stop)."""
        _check_client(client)
        has_new = bool((text or "").strip()) or bool(images)
        s = self.sessions.get(sid)
        if has_new and (not s or not s.alive or not s.turn_active):
            r = await self.send(sid, client, text or "", images, mode=mode)
            return {**r, "send_now": "idle", "sent_now": False}
        s = self._require(sid, client)
        if not has_new and msg_uuid not in s.commands:
            raise LiveError("that message is no longer waiting; Claude already took it", 404, "gone")
        if s.caps is not None and SEND_NOW_CAP not in s.caps:
            raise LiveError("This Claude Code version cannot take a message into a running turn (no Send now support). "
                            "Stop the turn instead; your queued message then runs next.", 501, "unsupported")
        out: dict = {}
        if has_new:
            out = await self.send(sid, client, text or "", images, mode=mode)
            msg_uuid = out["uuid"]
            # The CLI answers Send now only for a message it already holds: wait for its queue acknowledgement.
            for _ in range(40):
                c = s.commands.get(msg_uuid)
                if c is None or c.get("state") != "sending":
                    break
                await asyncio.sleep(0.05)
        elif not isinstance(msg_uuid, str) or not msg_uuid:
            raise LiveError("which message?")
        r = await s.control({"subtype": "interrupt", "send_now": True, "message_uuid": msg_uuid})
        verdict = r.get("send_now") if isinstance(r.get("send_now"), str) else "unknown"
        s.touch()
        self._notify_state(s)
        return {**out, "uuid": msg_uuid, "send_now": _clip(verdict, 40), "sent_now": verdict in ("stopped", "delivering")}

    async def cancel_queued(self, sid: str, client: str, msg_uuid: str) -> dict:
        s = self._require(sid, client)
        if msg_uuid not in s.commands:
            raise LiveError("that message is no longer queued", 404, "gone")
        r = await s.control({"subtype": "cancel_async_message", "message_uuid": msg_uuid})
        if r.get("cancelled"):
            s.commands.pop(msg_uuid, None)
            self._notify_state(s)
        return {"cancelled": bool(r.get("cancelled"))}

    async def interrupt(self, sid: str, client: str) -> dict:
        s = self._require(sid, client)
        r = await s.control({"subtype": "interrupt"})
        still = [x for x in r.get("still_queued") or [] if isinstance(x, str)] if isinstance(r.get("still_queued"), list) else []
        for k in [k for k, c in s.commands.items() if c.get("state") in ("queued", "sending") and k not in still]:
            s.commands.pop(k, None)  # dropped by the interrupt; they will not start a turn
        self._notify_state(s)
        return {"ok": True, "still_queued": still}

    async def respond(self, sid: str, client: str, request_id: str, allow: bool, message: str = "") -> dict:
        s = self._require(sid, client)
        await s.answer(str(request_id), bool(allow), _clip(message, 1000))
        return {"ok": True}

    async def set_mode(self, sid: str, client: str, mode: str) -> dict:
        if mode not in PERMISSION_MODES:
            raise LiveError("unknown permission mode")
        s = self._require(sid, client)
        await s.control({"subtype": "set_permission_mode", "mode": mode})
        s.mode = mode
        self._notify_state(s)
        return {"mode": mode}

    async def stop_task(self, sid: str, client: str, task_id: str) -> dict:
        if not isinstance(task_id, str) or not TASK_ID_RE.match(task_id):
            raise LiveError("invalid task id")
        s = self._require(sid, client)
        t = s.tasks.get(task_id)
        if not t:
            raise LiveError("that sub-agent is not part of this live session", 404, "gone")
        if t.get("status") != "running":
            return {"ok": True, "already": t.get("status")}
        await s.control({"subtype": "stop_task", "task_id": task_id})
        return {"ok": True}

    async def remote_control(self, sid: str, client: str, enabled: bool, *, mode: str = "auto") -> dict:
        s = self.sessions.get(sid)
        if enabled and (not s or not s.alive):
            await self.start(sid, client, mode=mode)
        s = self._require(sid, client)
        prev = dict(s.remote)
        s.remote = {**prev, "state": "connecting" if enabled else "disconnecting"}
        self._notify_state(s)
        try:
            r = await s.control({"subtype": "remote_control", "enabled": bool(enabled)}, timeout=REMOTE_CONTROL_TIMEOUT)
        except LiveError:
            s.remote = prev
            self._notify_state(s)
            raise
        if enabled:
            s.remote = {"enabled": True, "state": "connected", "session_url": _safe_url(r.get("session_url")),
                        "connect_url": _safe_url(r.get("connect_url")), "since": time.time()}
        else:
            s.remote = {"enabled": False, "state": "off"}
        self._notify_state(s)
        return dict(s.remote)

    async def claim(self, sid: str, client: str) -> dict:
        _check_client(client)
        s = self.sessions.get(sid)
        if not s or not s.alive:
            raise LiveError("this session is not running in the web app", 409, "not_running")
        self._check_owner(s, client, claim=True, take=True)
        return s.snapshot()

    async def stop(self, sid: str, client: str | None, *, reason: str = "stopped", force: bool = False) -> dict:
        s = self.sessions.get(sid)
        if not s:
            return {"ok": True, "already": True}
        if not force:
            self._require(sid, client or "")
        await s.stop(reason)
        if s.reader_task:
            try:
                await asyncio.wait_for(asyncio.shield(s.reader_task), 5)
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                pass
        if self.sessions.get(sid) is s:  # a newer process for the same id may have started meanwhile
            self.sessions.pop(sid, None)
        return {"ok": True}

    def release_client(self, client: str):
        for s in self.sessions.values():
            if s.owner == client:
                s.owner = None
                self._notify_state(s)


def _check_client(client: str):
    if not isinstance(client, str) or not CLIENT_RE.match(client):
        raise LiveError("missing client id", 400, "client")


def _busy_message(who: dict) -> str:
    if who.get("kind") == "remote":
        return f"This session is open in Claude's remote-control host ({who.get('detail')}). Close it there first."
    bits = [f"pid {who.get('pid')}"]
    if who.get("entrypoint"):
        bits.append(str(who["entrypoint"]))
    if who.get("process_kind"):
        bits.append(str(who["process_kind"]))
    if who.get("headless"):
        bits.append("headless")
    up = who.get("uptime")
    if isinstance(up, (int, float)):
        bits.append(f"running for {int(up // 3600)}h {int(up % 3600 // 60)}m" if up >= 3600 else f"running for {int(up // 60)}m")
    if who.get("cwd"):
        bits.append(cs.project_label("", who["cwd"]))
    return "This session is open in another Claude Code process (" + ", ".join(bits) + "). Close it there to chat here."
