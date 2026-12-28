"""Claude Code sessions on this machine: listing, transcripts, running detection, archive/restore.

Layout (relative to CLAUDE_DIR, normally ~/.claude):
  projects/<project>/<uuid>.jsonl            saved sessions (project = cwd with '/' -> '-')
  projects/<project>/<uuid>/                 optional sibling dir (subagents, tool-results, custom-title.json)
  archived-projects/<project>/<uuid>.jsonl   archived sessions, same layout
  sessions/<pid>.json                        live process registry {pid, sessionId, cwd, startedAt, procStart, ...}

Every byte read from these files is untrusted data. Nothing here interprets it beyond JSON parsing.
Archive/restore only ever MOVES files; nothing is deleted.
"""
from __future__ import annotations

import calendar
import json
import os
import re
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import psutil

from . import config

SESSION_ID_RE = re.compile(r"^[0-9a-f-]{36}$")
PROJECT_RE = re.compile(r"^[A-Za-z0-9._-]{1,255}$")
ACTIVE_WRITE_SECONDS = 60  # a jsonl written in the last minute is treated as possibly in use

_cache_lock = threading.Lock()
_summary_cache: dict[str, tuple[tuple[float, int], dict]] = {}


class MoveError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def roots(claude_dir: Path | None = None) -> dict[str, Path]:
    base = Path(claude_dir or config.CLAUDE_DIR)
    return {"saved": base / "projects", "archived": base / "archived-projects", "sessions": base / "sessions"}


def project_to_path(project: str) -> str:
    """Best-effort decode of the project folder name back into the working directory."""
    if project.startswith("-"):
        return "/" + project[1:].replace("-", "/")
    return project


def project_label(project: str, cwd: str | None = None) -> str:
    path = cwd or project_to_path(project)
    home = str(config.HOME)
    if path == home:
        return "~"
    if path.startswith(home + "/"):
        return "~/" + path[len(home) + 1:]
    return path


# --------------------------------------------------------------------------------------------
# Summaries
# --------------------------------------------------------------------------------------------

_SYNTHETIC_PREFIXES = (
    "This session is being continued", "<command-", "<local-command", "<system-reminder", "Caveat:",
    "[Request interrupted", "<task-notification", "<user-prompt-submit-hook", "<agent-message",
)


def _msg(entry) -> dict:
    m = entry.get("message") if isinstance(entry, dict) else None
    return m if isinstance(m, dict) else {}


def _text_of(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _is_real_prompt(entry: dict) -> str | None:
    if entry.get("type") != "user" or entry.get("isMeta") or entry.get("isSidechain"):
        return None
    msg = entry.get("message")
    if not isinstance(msg, dict):
        return None
    content = msg.get("content")
    if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
        return None
    text = _text_of(content).strip()
    if not text or text.startswith(_SYNTHETIC_PREFIXES):
        return None
    return text


def _clip(text: str, n: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def summarize(path: Path) -> dict:
    """Title, counts and timestamps for one jsonl (cached on mtime+size)."""
    st = path.stat()
    key = str(path)
    sig = (st.st_mtime, st.st_size)
    with _cache_lock:
        hit = _summary_cache.get(key)
        if hit and hit[0] == sig:
            return dict(hit[1])
    custom_title = ai_title = first_prompt = last_prompt = None
    users = assistants = 0
    first_ts = last_ts = None
    cwd = None
    git_branch = None
    remote = False
    last_bridge_ts = None
    last_entrypoint = first_entrypoint = None
    try:
        with path.open("rb") as fh:
            for raw in fh:
                if not raw.strip():
                    continue
                # Fast path: skip huge lines that are not interesting for the summary.
                try:
                    entry = json.loads(raw)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    continue
                if not isinstance(entry, dict):
                    continue
                kind = entry.get("type")
                ts = entry.get("timestamp")
                if isinstance(ts, str):
                    first_ts = first_ts or ts
                    last_ts = ts
                if isinstance(entry.get("entrypoint"), str):
                    last_entrypoint = entry["entrypoint"][:40]
                    first_entrypoint = first_entrypoint or last_entrypoint
                if kind == "custom-title" and isinstance(entry.get("customTitle"), str):
                    custom_title = entry["customTitle"]
                elif kind == "ai-title" and isinstance(entry.get("aiTitle"), str):
                    ai_title = entry["aiTitle"]
                elif kind == "summary" and isinstance(entry.get("summary"), str) and not ai_title:
                    ai_title = entry["summary"]
                elif kind == "last-prompt" and isinstance(entry.get("lastPrompt"), str):
                    last_prompt = entry["lastPrompt"]
                elif kind == "bridge-session" or (kind == "system" and entry.get("subtype") == "bridge_status"):
                    # Remote Control was used in this session at some point. bridge-session lines carry no
                    # timestamp, so the latest timestamp seen so far stands in for theirs.
                    remote = True
                    last_bridge_ts = ts if isinstance(ts, str) else last_ts
                elif kind == "user":
                    if not entry.get("isSidechain"):
                        prompt = _is_real_prompt(entry)
                        if prompt:
                            users += 1
                            if first_prompt is None:
                                first_prompt = prompt
                    if cwd is None and isinstance(entry.get("cwd"), str):
                        cwd = entry["cwd"]
                    if isinstance(entry.get("gitBranch"), str):
                        git_branch = entry["gitBranch"]
                elif kind == "assistant" and not entry.get("isSidechain"):
                    assistants += 1
    except OSError:
        pass
    side_title = _sidecar_title(path)
    title = side_title or custom_title or ai_title or first_prompt or last_prompt or "(untitled session)"
    summary = {
        "title": _clip(title, 140),
        "title_source": ("custom" if (side_title or custom_title) else "ai" if ai_title else
                         "prompt" if (first_prompt or last_prompt) else "none"),
        "first_prompt": _clip(first_prompt or "", 240),
        "user_messages": users,
        "assistant_messages": assistants,
        "message_count": users + assistants,
        "first_at": first_ts,
        "last_at": last_ts,
        "cwd": cwd,
        "git_branch": git_branch if git_branch not in (None, "HEAD") else None,
        "remote_control": remote,          # history only: Remote Control was used at some point
        "last_bridge_at": last_bridge_ts,
        # How the session was launched (first line carrying the field): "cli" = interactive terminal or
        # remote control, "sdk-cli" = headless/programmatic. Drives the helper classification.
        "entrypoint": first_entrypoint,
    }
    with _cache_lock:
        _summary_cache[key] = (sig, summary)
    return dict(summary)


def _sidecar_title(jsonl: Path) -> str | None:
    side = jsonl.with_suffix("") / "custom-title.json"
    try:
        if side.is_file() and side.stat().st_size < 64 * 1024:
            data = json.loads(side.read_text("utf-8"))
            title = data.get("customTitle") if isinstance(data, dict) else None
            return title if isinstance(title, str) and title.strip() else None
    except (OSError, ValueError):
        return None
    return None


def _count_subagents(d: Path) -> int:
    try:
        if d.is_symlink() or not d.is_dir():
            return 0
        return sum(1 for n in os.listdir(d) if n.endswith(".jsonl") and AGENT_ID_RE.match(n[:-6]))
    except OSError:
        return 0


def list_sessions(claude_dir: Path | None = None) -> list[dict]:
    r = roots(claude_dir)
    running = running_index(claude_dir)
    out = []
    now = time.time()
    for state, root in (("saved", r["saved"]), ("archived", r["archived"])):
        if not root.is_dir():
            continue
        for proj in sorted(os.listdir(root)):
            pdir = root / proj
            if not PROJECT_RE.match(proj) or not pdir.is_dir() or pdir.is_symlink():
                continue
            for name in os.listdir(pdir):
                if not name.endswith(".jsonl"):
                    continue
                sid = name[:-6]
                if not SESSION_ID_RE.match(sid):
                    continue
                path = pdir / name
                try:
                    st = path.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                summary = summarize(path)
                run = running.get(sid)
                out.append({
                    "id": sid,
                    "project": proj,
                    "project_path": summary.get("cwd") or project_to_path(proj),
                    "project_label": project_label(proj, summary.get("cwd")),
                    "state": state,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "has_dir": (pdir / sid).is_dir(),
                    "subagent_count": _count_subagents(pdir / sid / "subagents"),
                    "recently_written": (now - st.st_mtime) < ACTIVE_WRITE_SECONDS,
                    "running": run is not None,
                    "running_info": run,
                    **summary,
                })
                # "Remote control: ON" only while a live claude process that has this session open (registry
                # verified against its start time) turned Remote Control on after it started. History alone is no tag.
                out[-1]["remote_on"] = remote_on(run, summary)
    from . import helper_agents
    reg = helper_agents.load()
    for s in out:
        s.update(helper_agents.classify(reg, sid=s["id"], project=s["project"], cwd=s.get("cwd"),
                                        first_prompt=s.get("first_prompt"), entrypoint=s.get("entrypoint")))
    out.sort(key=lambda s: s["mtime"], reverse=True)
    return out


# --------------------------------------------------------------------------------------------
# Transcript
# --------------------------------------------------------------------------------------------

MAX_BLOCK = 60_000  # characters sent per block; the UI collapses anything long anyway


def _cut(text: str, limit: int = MAX_BLOCK) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def _jsonish(value) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(value)


def _tool_result_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, dict):
                if b.get("type") == "text":
                    parts.append(str(b.get("text", "")))
                elif b.get("type") == "image":
                    parts.append("[image]")
                else:
                    parts.append(_jsonish(b))
        return "\n".join(parts)
    return _jsonish(content)


def find_session(sid: str, claude_dir: Path | None = None) -> tuple[str, str, Path] | None:
    if not SESSION_ID_RE.match(sid or ""):
        return None
    r = roots(claude_dir)
    for state in ("saved", "archived"):
        root = r[state]
        if not root.is_dir():
            continue
        for proj in os.listdir(root):
            if not PROJECT_RE.match(proj):
                continue
            path = root / proj / f"{sid}.jsonl"
            try:
                if stat.S_ISREG(path.lstat().st_mode):
                    return state, proj, path
            except OSError:
                continue
    return None


def _queued_prompt(entry: dict) -> str | None:
    if entry.get("type") != "attachment":
        return None
    att = entry.get("attachment")
    if not isinstance(att, dict) or att.get("type") != "queued_command":
        return None
    p = att.get("prompt")
    if isinstance(p, list):
        p = _text_of(p)
    return p if isinstance(p, str) and p.strip() else None


def _user_kind(text: str, synthetic: bool) -> str:
    """A sub-agent's hand-back is injected as a user turn by Claude Code; it is not the owner speaking."""
    if text.lstrip().startswith("<agent-message"):
        return "agent_report"
    return "meta" if synthetic else "user"


def entry_items(entry: dict, *, subagent: bool = False, fallback_key: str = "") -> list[dict]:
    """Display items of one transcript entry (a jsonl line, or the same message as streamed by a live
    `claude -p --output-format stream-json` process: both carry the same `uuid`). Every item gets a stable
    `key` (<uuid>:<block index>) so the browser can reconcile file and live items without re-rendering."""
    items: list[dict] = []
    if not isinstance(entry, dict):
        return items
    kind = entry.get("type")
    ts = entry.get("timestamp")
    uid = entry.get("uuid") if isinstance(entry.get("uuid"), str) and len(entry["uuid"]) <= 64 else None
    base = uid or fallback_key or "x"
    side = False if subagent else bool(entry.get("isSidechain"))

    def add(i: int, item: dict):
        item["key"] = f"{base}:{i}"
        items.append(item)

    if kind == "system" and isinstance(entry.get("content"), str):
        add(0, {"kind": "system", "text": _cut(entry["content"], 4000)[0], "ts": ts})
        return items
    prompt = _queued_prompt(entry)
    if prompt is not None:
        # A message that arrived while Claude was busy (typed, or a sub-agent hand-back) is folded into the
        # running turn and stored as an attachment, not as a user entry.
        text, cut = _cut(prompt)
        add(0, {"kind": _user_kind(prompt, prompt.strip().startswith(_SYNTHETIC_PREFIXES)), "text": text, "truncated": cut,
                "ts": ts, "sidechain": side, "queued": True})
        return items
    if kind not in ("user", "assistant"):
        return items
    msg = entry.get("message")
    if not isinstance(msg, dict):
        return items
    content = msg.get("content")
    if kind == "user":
        if isinstance(content, str):
            text, cut = _cut(content)
            synthetic = bool(entry.get("isMeta")) or content.strip().startswith(_SYNTHETIC_PREFIXES)
            add(0, {"kind": _user_kind(content, synthetic), "text": text, "truncated": cut, "ts": ts, "sidechain": side})
            return items
        if not isinstance(content, list):
            return items
        images = 0
        for i, b in enumerate(content):
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_result":
                text, cut = _cut(_tool_result_text(b.get("content")))
                add(i, {"kind": "tool_result", "tool_use_id": str(b.get("tool_use_id", "")),
                        "text": text, "truncated": cut, "is_error": bool(b.get("is_error")), "ts": ts, "sidechain": side})
            elif b.get("type") == "text":
                t = str(b.get("text", ""))
                text, cut = _cut(t)
                synthetic = bool(entry.get("isMeta")) or t.strip().startswith(_SYNTHETIC_PREFIXES)
                add(i, {"kind": _user_kind(t, synthetic), "text": text, "truncated": cut, "ts": ts, "sidechain": side})
            elif b.get("type") == "image":
                images += 1
        if images:  # one chip per message: images are not served back to the browser
            prev = next((x for x in items if x["kind"] == "user"), None)
            if prev is not None:
                prev["images"] = images
            else:
                add(len(content), {"kind": "user", "text": "", "images": images, "ts": ts, "sidechain": side})
        return items
    model = msg.get("model") if isinstance(msg.get("model"), str) else None
    if not isinstance(content, list):
        return items
    for i, b in enumerate(content):
        if not isinstance(b, dict):
            continue
        bt = b.get("type")
        if bt == "text":
            text, cut = _cut(str(b.get("text", "")))
            if text.strip():
                add(i, {"kind": "assistant", "text": text, "truncated": cut, "ts": ts, "model": model, "sidechain": side})
        elif bt == "thinking":
            t = str(b.get("thinking", ""))
            if t.strip():
                text, cut = _cut(t, 20_000)
                add(i, {"kind": "thinking", "text": text, "truncated": cut, "ts": ts, "sidechain": side})
        elif bt == "tool_use":
            text, cut = _cut(_jsonish(b.get("input")), 20_000)
            add(i, {"kind": "tool_use", "id": str(b.get("id", "")), "name": str(b.get("name", "tool")),
                    "text": text, "truncated": cut, "ts": ts, "sidechain": side})
    return items


def _parse_items(path: Path, *, subagent: bool = False) -> list[dict]:
    """Normalised display items of one jsonl transcript. In a sub-agent transcript every entry is a
    sidechain of the parent, so the sidechain flag is ignored there."""
    items: list[dict] = []
    with path.open("rb") as fh:
        for n, raw in enumerate(fh):
            try:
                entry = json.loads(raw)
            except (ValueError, UnicodeDecodeError, RecursionError):
                continue
            items.extend(entry_items(entry, subagent=subagent, fallback_key=f"l{n}"))
    return items


def helper_info(sid: str, project: str, summary: dict) -> dict:
    from . import helper_agents
    return helper_agents.classify(helper_agents.load(), sid=sid, project=project, cwd=summary.get("cwd"),
                                  first_prompt=summary.get("first_prompt"), entrypoint=summary.get("entrypoint"))


def transcript(sid: str, *, before: int | None = None, limit: int = 300,
               claude_dir: Path | None = None) -> dict | None:
    """Normalised display items for a session, newest `limit` items before index `before`."""
    found = find_session(sid, claude_dir)
    if not found:
        return None
    state, proj, path = found
    items = _parse_items(path)
    total = len(items)
    end = total if before is None else max(0, min(before, total))
    start = max(0, end - max(1, min(limit, 2000)))
    summary = summarize(path)
    run = running_index(claude_dir).get(sid)
    running = run is not None
    subs = list_subagents(sid, claude_dir, parent_running=running)
    return {
        "id": sid, "project": proj, "project_label": project_label(proj, summary.get("cwd")), "state": state,
        "title": summary["title"], "cwd": summary.get("cwd"), "size": path.stat().st_size,
        "total": total, "start": start, "end": end, "items": items[start:end],
        "running": running, "subagents": subs,
        "remote_on": remote_on(run, summary), "remote_used": bool(summary.get("remote_control")),
        **helper_info(sid, proj, summary),
        "subagent_by_tool": {s["tool_use_id"]: s["agent_id"] for s in subs if s.get("tool_use_id")},
    }


# --------------------------------------------------------------------------------------------
# Sub-agents (<session>/subagents/agent-<id>.jsonl + agent-<id>.meta.json)
# --------------------------------------------------------------------------------------------

AGENT_ID_RE = re.compile(r"^agent-[0-9a-f]{6,64}$")
SUBAGENT_STALE_SECONDS = 600


def _subagent_dir(sid: str, claude_dir: Path | None = None) -> tuple[Path, Path] | None:
    found = find_session(sid, claude_dir)
    if not found:
        return None
    _state, _proj, path = found
    d = path.with_suffix("") / "subagents"
    if d.is_symlink() or d.parent.is_symlink() or not d.is_dir():
        return path, None
    return path, d


def _tool_results(path: Path, ids: set[str]) -> dict[str, dict]:
    """tool_result blocks in the parent transcript for the given tool_use ids (the sub-agent's reply)."""
    out: dict[str, dict] = {}
    if not ids:
        return out
    needles = [i.encode() for i in ids]
    with path.open("rb") as fh:
        for raw in fh:
            if b"tool_result" not in raw or not any(n in raw for n in needles):
                continue
            try:
                entry = json.loads(raw)
            except (ValueError, UnicodeDecodeError, RecursionError):
                continue
            content = _msg(entry).get("content") if isinstance(entry, dict) else None
            for b in content if isinstance(content, list) else []:
                if isinstance(b, dict) and b.get("type") == "tool_result" and b.get("tool_use_id") in ids:
                    out[b["tool_use_id"]] = {"text": _tool_result_text(b.get("content")), "is_error": bool(b.get("is_error"))}
    return out


_HANDBACK_RE = re.compile(r'^\s*<agent-message from="([0-9a-f]{6,64})">(.*?)</agent-message>\s*$', re.S)


def _handbacks(path: Path) -> dict[str, str]:
    """Sub-agent reports handed back into the parent transcript (Claude Code 2.1.3xx delivers them as an
    <agent-message from="<id>"> user turn and the Task tool_result only says so). agent id -> report text."""
    out: dict[str, str] = {}
    try:
        with path.open("rb") as fh:
            for raw in fh:
                if b"<agent-message" not in raw:
                    continue
                try:
                    entry = json.loads(raw)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    continue
                if not isinstance(entry, dict):
                    continue
                text = _queued_prompt(entry) if entry.get("type") == "attachment" else \
                    _text_of(_msg(entry).get("content")) if entry.get("type") == "user" else None
                m = _HANDBACK_RE.match(text or "")
                if not m:
                    continue
                body = m.group(2)
                i = body.find("The report follows:")
                body = body[i + len("The report follows:"):] if i >= 0 else body
                lines = body.strip("\n").split("\n")
                pad = min((len(l) - len(l.lstrip(" ")) for l in lines if l.strip()), default=0)
                out[f"agent-{m.group(1)}"] = "\n".join(l[pad:] for l in lines).strip()
    except OSError:
        pass
    return out


def _subagent_summary(jsonl: Path) -> dict:
    st = jsonl.stat()
    key = "sub:" + str(jsonl)
    sig = (st.st_mtime, st.st_size)
    with _cache_lock:
        hit = _summary_cache.get(key)
        if hit and hit[0] == sig:
            return dict(hit[1])
    goal = last_text = None
    msgs = 0
    out_tokens = 0
    ctx_tokens = 0
    first_ts = last_ts = None
    try:
        with jsonl.open("rb") as fh:
            for raw in fh:
                try:
                    e = json.loads(raw)
                except (ValueError, UnicodeDecodeError, RecursionError):
                    continue
                if not isinstance(e, dict):
                    continue
                if isinstance(e.get("timestamp"), str):
                    first_ts = first_ts or e["timestamp"]
                    last_ts = e["timestamp"]
                if e.get("type") == "user" and goal is None:
                    c = _msg(e).get("content")
                    t = _text_of(c).strip()
                    if t:
                        goal = t
                if e.get("type") in ("user", "assistant"):
                    msgs += 1
                if e.get("type") == "assistant":
                    t = _text_of(_msg(e).get("content")).strip()
                    if t:
                        last_text = t
                    u = _msg(e).get("usage")
                    if isinstance(u, dict):
                        vals = [u.get(k) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")]
                        ctx = sum(v for v in vals if isinstance(v, int))
                        if ctx:
                            ctx_tokens = ctx
                        if isinstance(u.get("output_tokens"), int):
                            out_tokens += u["output_tokens"]
    except OSError:
        pass
    out = {"goal": (goal or "")[:4000], "last_text": (last_text or "")[:4000], "messages": msgs,
           "first_at": first_ts, "last_at": last_ts, "output_tokens": out_tokens, "context_tokens": ctx_tokens,
           "tokens": out_tokens + ctx_tokens}
    with _cache_lock:
        _summary_cache[key] = (sig, out)
    return dict(out)


def list_subagents(sid: str, claude_dir: Path | None = None, *, parent_running: bool | None = None) -> list[dict]:
    got = _subagent_dir(sid, claude_dir)
    if not got or got[1] is None:
        return []
    parent, d = got
    if parent_running is None:
        parent_running = sid in running_index(claude_dir)
    now = time.time()
    rows = []
    for name in sorted(os.listdir(d)):
        if not name.endswith(".jsonl"):
            continue
        aid = name[:-6]
        if not AGENT_ID_RE.match(aid):
            continue
        f = d / name
        try:
            st = f.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode):
            continue
        meta = {}
        mf = d / f"{aid}.meta.json"
        try:
            if mf.is_file() and not mf.is_symlink() and mf.stat().st_size < 64 * 1024:
                meta = json.loads(mf.read_text("utf-8"))
        except (OSError, ValueError):
            meta = {}
        meta = meta if isinstance(meta, dict) else {}
        summ = _subagent_summary(f)
        rows.append({"agent_id": aid, "file_size": st.st_size, "mtime": st.st_mtime, "meta_finished": meta.get("finished"),
                     "type": str(meta.get("agentType") or "agent")[:80], "description": str(meta.get("description") or "")[:300],
                     "model": meta.get("model") if isinstance(meta.get("model"), str) else None,
                     "background": meta.get("requestShape") == "background",
                     "tool_use_id": meta.get("toolUseId") if isinstance(meta.get("toolUseId"), str) else None, **summ})
    results = _tool_results(parent, {r["tool_use_id"] for r in rows if r["tool_use_id"]})
    handbacks = _handbacks(parent) if rows else {}
    for r in rows:
        res = results.get(r["tool_use_id"] or "")
        finished = r.pop("meta_finished") is True
        if res and res["is_error"]:
            status = "failed"
        elif finished or (res and not r["background"]):
            status = "finished"
        elif parent_running and now - r["mtime"] < SUBAGENT_STALE_SECONDS:
            status = "running"
        else:
            status = "stopped"  # never marked finished and no longer active
        r["status"] = status
        # A background launch's tool_result is only the launch notice; its real answer is its last message.
        reply = None if r["background"] else (res or {}).get("text")
        if reply and "report was delivered to you as a message" in reply:
            reply = None  # 2.1.3xx: the tool_result is only a pointer to the hand-back
        r["summary"] = (handbacks.get(r["agent_id"]) or reply or r["last_text"] or "")[:4000]
    rows.sort(key=lambda r: r["mtime"], reverse=True)
    return rows


def subagent_transcript(sid: str, agent_id: str, claude_dir: Path | None = None) -> dict | None:
    if not AGENT_ID_RE.match(agent_id or ""):
        return None
    got = _subagent_dir(sid, claude_dir)
    if not got or got[1] is None:
        return None
    f = got[1] / f"{agent_id}.jsonl"
    try:
        if not stat.S_ISREG(f.lstat().st_mode):
            return None
    except OSError:
        return None
    info = next((r for r in list_subagents(sid, claude_dir) if r["agent_id"] == agent_id), None)
    items = _parse_items(f, subagent=True)
    parent = got[0]
    return {"id": sid, "agent_id": agent_id, "info": info, "items": items[-1500:], "total": len(items),
            "parent": {"id": sid, "title": summarize(parent)["title"]},
            "start": max(0, len(items) - 1500)}


# --------------------------------------------------------------------------------------------
# Running processes
# --------------------------------------------------------------------------------------------

def _start_matches(reg: dict, started: float, pid: int) -> bool:
    """Whether a ~/.claude/sessions/<pid>.json entry was written by the process that has this pid now."""
    raw = str(reg.get("procStart") or "")
    if raw.isdigit():  # on Linux: clock ticks since boot, as in /proc/<pid>/stat
        from .manage import proc_ticks
        return int(raw) == proc_ticks(pid)
    try:  # on a Mac: the start time as `ps -o lstart` prints it
        t = time.strptime(" ".join(raw.split()), "%a %b %d %H:%M:%S %Y")
        return min(abs(time.mktime(t) - started), abs(calendar.timegm(t) - started)) < 3
    except (ValueError, OverflowError):
        pass
    at = reg.get("startedAt")
    return isinstance(at, (int, float)) and -5 < at / 1000 - started < 60


_argv_cache: dict[tuple[int, float], list[str]] = {}


def _own_processes() -> list[tuple[psutil.Process, float, list[str]]]:
    """(process, start time, argv) of this user's processes. argv never changes in practice, so it is read once."""
    uid, out, keep = os.getuid(), [], {}
    for p in psutil.process_iter():
        try:
            started = p.create_time()
            key = (p.pid, started)
            argv = _argv_cache.get(key)
            if argv is None:
                argv = p.cmdline() if p.uids().real == uid else []
        except (psutil.Error, OSError):
            continue
        # A process seen between fork and exec still shows its parent's argv: look again while it is young.
        if time.time() - started > 5:
            keep[key] = argv
        if argv:
            out.append((p, started, argv))
    _argv_cache.clear()
    _argv_cache.update(keep)
    return out


def _is_claude_cmd(argv: list[str]) -> bool:
    if not argv:
        return False
    a0 = os.path.basename(argv[0])
    if a0 == "claude" or "/claude/versions/" in argv[0]:
        return True
    if a0 in ("node", "bun") and len(argv) > 1:
        a1 = argv[1]
        return os.path.basename(a1) in ("claude", "cli.js") and ("claude" in a1)
    return False


def _hermes_internal(cwd: str | None, entrypoint: str | None) -> bool:
    if entrypoint == "hermes-agent":
        return True
    if cwd:
        hp = str(config.HERMES_HOME)
        if cwd.startswith(hp + "/profiles/") and "/plugin-data/" in cwd:
            return True
        if cwd.startswith(hp + "/plugin-data/"):
            return True
    return False


def running_processes(claude_dir: Path | None = None) -> list[dict]:
    """Live `claude` processes owned by this user, joined with ~/.claude/sessions/<pid>.json."""
    now = time.time()
    registry: dict[int, dict] = {}
    sdir = roots(claude_dir)["sessions"]
    if sdir.is_dir():
        for name in os.listdir(sdir):
            if not re.fullmatch(r"\d{1,10}\.json", name):
                continue
            try:
                data = json.loads((sdir / name).read_text("utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(data, dict) and isinstance(data.get("pid"), int):
                registry[data["pid"]] = data
    out = []
    seen = set()
    for proc, started, argv in _own_processes():
        pid = proc.pid
        reg = registry.get(pid)
        if not _is_claude_cmd(argv):
            continue
        verified = reg is not None and _start_matches(reg, started, pid)
        try:
            cwd = proc.cwd()
        except (psutil.Error, OSError):
            cwd = reg.get("cwd") if reg else None
        if not verified and now - started < 15:
            continue  # short-lived helper invocation (e.g. `claude --version`), not a session
        sid = reg.get("sessionId") if (reg and verified) else None
        if sid is not None and not SESSION_ID_RE.match(str(sid)):
            sid = None
        entrypoint = reg.get("entrypoint") if reg and verified else None
        seen.add(pid)
        out.append({
            "pid": pid,
            "session_id": sid,
            "cwd": cwd,
            "started_at": started,
            "uptime": max(0, now - started),
            "kind": reg.get("kind") if reg and verified else None,
            "entrypoint": entrypoint,
            "status": reg.get("status") if reg and verified else None,
            "name": reg.get("name") if reg and verified else None,
            "registered": verified,
            "hermes_internal": _hermes_internal(cwd, entrypoint),
            "headless": "-p" in argv[1:3] or "--print" in argv,
        })
    out.sort(key=lambda p: p["started_at"], reverse=True)
    return out




def remote_server_alive() -> bool:
    """Whether Claude Code's remote-control host (~/.claude/remote/srv/<v>/server --serve) is running for us.
    Remote-control sessions run inside it, so an idle one has no `claude` process of its own."""
    for _proc, _started, argv in _own_processes():
        if "/.claude/remote/srv/" in argv[0] and "--serve" in argv[1:]:
            return True
    return False


def running_index(claude_dir: Path | None = None) -> dict[str, dict]:
    idx = {}
    for p in running_processes(claude_dir):
        if p["session_id"]:
            idx[p["session_id"]] = {k: p[k] for k in ("pid", "cwd", "uptime", "started_at", "hermes_internal",
                                                       "status", "entrypoint", "headless")}
    return idx


# --------------------------------------------------------------------------------------------
# Archive / restore (MOVE only)
# --------------------------------------------------------------------------------------------

def _validated(sid: str, project: str, src_root: Path) -> None:
    if not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
        raise MoveError("invalid session id")
    if not isinstance(project, str) or not PROJECT_RE.fullmatch(project) or project in (".", ".."):
        raise MoveError("invalid project name")
    if not src_root.is_dir():
        raise MoveError("source root missing", 404)
    # Whitelist: the project must be an existing, real (non-symlink) directory directly under the root.
    whitelist = {n for n in os.listdir(src_root) if (src_root / n).is_dir() and not (src_root / n).is_symlink()}
    if project not in whitelist:
        raise MoveError("unknown project", 404)


def _inside(child: Path, root: Path) -> bool:
    try:
        child.resolve(strict=False).relative_to(root.resolve(strict=False))
        return True
    except ValueError:
        return False


_RENAME_NOREPLACE = 1
_AT_FDCWD = -100


def _renameat2_noreplace(src: Path, dst: Path) -> bool:
    """Atomic rename that fails with EEXIST instead of replacing (Linux renameat2). False if unsupported."""
    import ctypes
    import errno
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        fn = libc.renameat2
    except (OSError, AttributeError):
        return False
    fn.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rc = fn(_AT_FDCWD, os.fsencode(src), _AT_FDCWD, os.fsencode(dst), _RENAME_NOREPLACE)
    if rc == 0:
        return True
    err = ctypes.get_errno()
    if err in (errno.ENOSYS, errno.EINVAL):
        return False
    raise OSError(err, os.strerror(err), str(dst))


def _move_noreplace(src: Path, dst: Path) -> None:
    """Move src to dst on the same filesystem without ever replacing an existing dst."""
    if _renameat2_noreplace(src, dst):
        return
    if src.is_dir() and not src.is_symlink():
        if dst.exists() or dst.is_symlink():
            raise FileExistsError(str(dst))
        os.rename(src, dst)
        return
    os.link(src, dst)  # EEXIST if dst exists
    os.unlink(src)


def _os_reason(prefix: str, exc: OSError) -> str:
    import errno
    if exc.errno == errno.EXDEV:
        return f"{prefix}: source and destination are on different mounts (check the service's ReadWritePaths)"
    if exc.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
        return f"{prefix}: not writable ({exc.strerror})"
    return f"{prefix} ({exc.strerror or exc.__class__.__name__})"


def move_session(sid: str, project: str, direction: str, claude_dir: Path | None = None) -> dict:
    """direction: 'archive' (projects -> archived-projects) or 'restore' (the reverse)."""
    r = roots(claude_dir)
    if direction == "archive":
        src_root, dst_root = r["saved"], r["archived"]
    elif direction == "restore":
        src_root, dst_root = r["archived"], r["saved"]
    else:
        raise MoveError("invalid direction")
    _validated(sid, project, src_root)
    src_dir = src_root / project
    src_file = src_dir / f"{sid}.jsonl"
    src_side = src_dir / sid
    try:
        st = src_file.lstat()
    except FileNotFoundError:
        raise MoveError("session file not found", 404)
    if not stat.S_ISREG(st.st_mode):
        raise MoveError("session file is not a regular file")
    if src_side.is_symlink():
        raise MoveError("session directory is a symlink; refusing")
    if not (_inside(src_file, src_root) and _inside(src_side, src_root)):
        raise MoveError("path escapes the Claude directory")
    _refuse_if_live(sid, src_file, claude_dir)

    dst_dir = dst_root / project
    dst_file = dst_dir / f"{sid}.jsonl"
    dst_side = dst_dir / sid
    if dst_root.is_symlink() or (dst_dir.exists() and (dst_dir.is_symlink() or not dst_dir.is_dir())):
        raise MoveError("destination is not a plain directory")
    if dst_file.exists() or dst_file.is_symlink():
        raise MoveError("destination session file already exists; refusing to overwrite", 409)
    if src_side.exists() and (dst_side.exists() or dst_side.is_symlink()):
        raise MoveError("destination session directory already exists; refusing to overwrite", 409)
    if not _inside(dst_file, dst_root):
        raise MoveError("path escapes the Claude directory")

    try:
        dst_root.mkdir(mode=0o700, exist_ok=True)
        dst_dir.mkdir(mode=0o700, exist_ok=True)
    except OSError as exc:
        raise MoveError(_os_reason("could not create the destination folder", exc), 500)
    if dst_dir.resolve().parent != dst_root.resolve():
        raise MoveError("destination resolved outside its root")

    try:
        _move_noreplace(src_file, dst_file)
    except FileExistsError:
        raise MoveError("destination session file already exists; refusing to overwrite", 409)
    except OSError as exc:
        raise MoveError(_os_reason("could not move the session file", exc), 500)
    moved_dir = False
    if src_side.is_dir():
        try:
            _move_noreplace(src_side, dst_side)
            moved_dir = True
        except OSError as exc:
            # Roll the file back so the pair stays together; report the real outcome.
            try:
                _move_noreplace(dst_file, src_file)
                state = "the session file was moved back"
            except OSError:
                state = f"the session file is now at {dst_file} and its folder is still at {src_side}"
            raise MoveError(_os_reason("could not move the session folder", exc) + f"; {state}", 500)
    with _cache_lock:
        _summary_cache.pop(str(src_file), None)
    return {"ok": True, "id": sid, "project": project, "direction": direction,
            "to": "archived" if direction == "archive" else "saved", "moved_dir": moved_dir}


# --------------------------------------------------------------------------------------------
# Rename / delete (Claude Code sessions, saved or archived)
# --------------------------------------------------------------------------------------------

TITLE_MAX = 120


def _locate(sid: str, project: str, claude_dir: Path | None) -> tuple[str, Path, Path]:
    """(state, root, jsonl) after the same validation archive/restore uses."""
    if not isinstance(sid, str) or not SESSION_ID_RE.fullmatch(sid):
        raise MoveError("invalid session id")
    found = find_session(sid, claude_dir)
    if not found:
        raise MoveError("session not found", 404)
    state, proj, path = found
    if proj != project:
        raise MoveError("session is not in that project", 404)
    root = roots(claude_dir)["saved" if state == "saved" else "archived"]
    _validated(sid, project, root)
    if not stat.S_ISREG(path.lstat().st_mode) or not _inside(path, root):
        raise MoveError("session file is not a regular file inside the Claude directory")
    return state, root, path


def live_blocker(sid: str, path: Path, claude_dir: Path | None = None, *, ignore_pids: set[int] | None = None) -> str | None:
    """What makes this session unsafe to move/rename/delete right now, in plain words, or None.
    Only two things count: a live claude process that has it open (~/.claude/sessions/<pid>.json verified
    against process start time) and a write to its transcript in the last minute. Past Remote Control use, or
    Claude's remote-control host merely running, is not a blocker."""
    run = running_index(claude_dir).get(sid)
    if run and run.get("pid") not in (ignore_pids or set()):
        bits = [f"pid {run['pid']}"]
        if run.get("entrypoint"):
            bits.append(str(run["entrypoint"]))
        up = run.get("uptime")
        if isinstance(up, (int, float)):
            bits.append(f"running for {int(up // 3600)}h {int(up % 3600 // 60)}m" if up >= 3600 else f"running for {max(1, int(up // 60))}m")
        return f"it is open in a running claude process ({', '.join(bits)}); stop that process first"
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return None
    if age < ACTIVE_WRITE_SECONDS:
        return (f"its transcript was written {max(0, int(age))} s ago, so a process may still be writing to it; "
                f"try again in {max(1, int(ACTIVE_WRITE_SECONDS - age))} s")
    return None


def _refuse_if_live(sid: str, path: Path, claude_dir: Path | None) -> None:
    why = live_blocker(sid, path, claude_dir)
    if why:
        raise MoveError(f"Not now: {why}.", 409)


def _ts_epoch(ts) -> float | None:
    if not isinstance(ts, str):
        return None
    try:
        from datetime import datetime
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def remote_on(run: dict | None, summary: dict) -> bool:
    """Remote Control is ON for a session only while a live process has it open and turned Remote Control
    on during this run (a bridge entry written after the process started)."""
    if not run or not summary.get("remote_control"):
        return False
    at = _ts_epoch(summary.get("last_bridge_at"))
    started = run.get("started_at")
    return at is not None and isinstance(started, (int, float)) and at >= started - 1


def rename_session(sid: str, project: str, title: str, claude_dir: Path | None = None) -> dict:
    """Set the title the way Claude Code stores it: append a {"type":"custom-title"} line to the transcript
    (and update <id>/custom-title.json when that sidecar exists). Backups go to the backups folder first."""
    from .fsutil import atomic_write, backup
    title = " ".join(str(title or "").split())
    if not title or len(title) > TITLE_MAX:
        raise MoveError(f"title must be 1–{TITLE_MAX} characters")
    _state, _root, path = _locate(sid, project, claude_dir)
    _refuse_if_live(sid, path, claude_dir)
    side = path.with_suffix("") / "custom-title.json"
    if side.is_symlink() or path.with_suffix("").is_symlink():
        raise MoveError("session folder is a symlink; refusing")
    saved = [backup(path, f"claude-rename-{sid}.jsonl")]
    if side.is_file():
        saved.append(backup(side, f"claude-rename-{sid}-custom-title.json"))
    line = (json.dumps({"type": "custom-title", "customTitle": title, "sessionId": sid}, ensure_ascii=False) + "\n").encode()
    with path.open("rb") as fh:  # keep the file newline-terminated before appending
        size = fh.seek(0, os.SEEK_END)
        needs_nl = False
        if size > 0:
            fh.seek(size - 1)
            needs_nl = fh.read(1) != b"\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.write(fd, (b"\n" if needs_nl else b"") + line)  # one O_APPEND write
    finally:
        os.close(fd)
    if side.is_file():
        try:
            data = json.loads(side.read_text("utf-8"))
        except (OSError, ValueError):
            data = {}
        data = data if isinstance(data, dict) else {}
        data["customTitle"] = title
        atomic_write(side, json.dumps(data), mode=0o664)
    with _cache_lock:
        _summary_cache.pop(str(path), None)
    return {"ok": True, "id": sid, "title": title, "backups": [str(b.relative_to(config.APP_DIR)) for b in saved if b]}


def delete_session(sid: str, project: str, confirm_text: str, claude_dir: Path | None = None) -> dict:
    """Permanently remove <id>.jsonl and its <id>/ folder (sub-agents, tool results). Needs the typed confirm."""
    import shutil
    state, root, path = _locate(sid, project, claude_dir)
    summary = summarize(path)
    if confirm_text not in ("DELETE", summary.get("title")):
        raise MoveError("type DELETE (or the session title) to confirm", 400)
    _refuse_if_live(sid, path, claude_dir)
    side = path.with_suffix("")
    if side.is_symlink():
        raise MoveError("session folder is a symlink; refusing")
    if side.exists() and not _inside(side, root):
        raise MoveError("session folder escapes the Claude directory")
    path.unlink()
    removed_dir = False
    if side.is_dir():
        shutil.rmtree(side)
        removed_dir = True
    with _cache_lock:
        _summary_cache.pop(str(path), None)
    return {"ok": True, "id": sid, "state": state, "removed_dir": removed_dir}
