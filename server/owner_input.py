"""Owner input: let an agent ask the owner for something they must type privately (a password, an API key, a
one-time code) or ask them to run a command in their own terminal, without the value ever entering the chat.

Two sides:

* Agents (Hermes profiles; they only have shell tools) run the helper `ask-owner` (tools/ask-owner; the installer puts
  it in ~/.local/bin). It connects to a unix socket in this app's data dir (`data/owner-input/agent.sock`, mode 0600,
  no TCP port), authenticates with its profile's token file (`data/owner-input/tokens/<profile>.token`, mode 0600) and
  sends ONE request. The connection stays open while the owner decides; the answer goes back on that same connection
  and nowhere else. There is no "list" or "get by id" operation on the socket, so no profile can see, enumerate or
  claim another request. If the helper goes away, its request is cancelled.
* The browser or app (signed in) lists pending requests (labels only) and answers them with POST
  /api/owner-input/respond. The secret is passed straight to the waiting helper connection and dropped; it is never
  stored, logged, broadcast, or sent to the gateway / state.db.

Every profile runs as the same unix user, so the token and peer checks stop accidents and confused agents, not a
deliberately malicious process running as that user (docs/SECURITY.md).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import re
import secrets
import socket
import stat
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path

import psutil
from aiohttp import web

from . import config, redact

log = logging.getLogger("ham.owner_input")

DIR = Path(os.environ.get("HAM_OWNER_INPUT_DIR", str(config.DATA_DIR / "owner-input")))
TERMINAL_URL = os.environ.get("HAM_TERMINAL_URL", "")  # a web terminal of the owner's, if there is one

KINDS = ("secret", "terminal", "confirm")
DEFAULT_TIMEOUT = 300
MIN_TIMEOUT, MAX_TIMEOUT = 20, 900
MAX_PENDING_PER_PROFILE = 3
MAX_PENDING_TOTAL = 10
MAX_CREATED_PER_WINDOW = 20      # per profile
RATE_WINDOW = 600                # seconds
MAX_SECRET_LEN = 4096
MAX_OUTPUT_LEN = 4000
MAX_LINE = 64 * 1024
MAX_ACTION_LEN = 12_000           # the exact action on an approval card: refused when longer, never cut
MAX_APPROVALS_PER_WINDOW = 60    # per profile; counted apart from the other requests
RECENT_KEEP = 20
ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class InputError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def _clean(value, limit: int, multiline: bool = False) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InputError("text fields must be strings")
    value = value.replace("\r\n", "\n")
    if not multiline:
        value = value.replace("\n", " ")
    value = _CTRL_RE.sub("", value).strip()
    if len(value) > limit:
        raise InputError(f"text too long ({limit} characters max)")
    return value


@dataclass
class Request:
    id: str
    profile: str
    kind: str
    label: str
    purpose: str
    command: str
    watch_for: str
    created: float
    expires: float
    pid: int
    status: str = "pending"
    finished: float = 0.0
    future: asyncio.Future = field(default=None, repr=False)
    approval: bool = False           # a yes/no about one exact action: shown with Approve and Deny
    handler: object = field(default=None, repr=False)  # async callable(yes): answers an approval that Hermes itself asks for

    def public(self) -> dict:
        """What the browser may see. Never contains an answer."""
        return {"id": self.id, "profile": self.profile, "label_profile": config.PROFILE_LABELS.get(self.profile, self.profile),
                "kind": self.kind, "label": self.label, "purpose": self.purpose, "command": self.command,
                "watch_for": self.watch_for, "created": self.created, "expires": self.expires, "status": self.status,
                "approval": self.approval}

    def summary(self) -> dict:
        return {"id": self.id, "profile": self.profile, "label_profile": config.PROFILE_LABELS.get(self.profile, self.profile),
                "kind": self.kind, "label": self.label, "status": self.status, "finished": self.finished, "approval": self.approval}


# ----------------------------------------------------------------------------------------------- tokens

def token_path(profile: str, base: Path | None = None) -> Path:
    return (base or DIR) / "tokens" / f"{profile}.token"


def ensure_tokens(base: Path | None = None, profiles: list[str] | None = None) -> None:
    """Create the private dir, and a random token per profile if missing (mode 0600, dir 0700)."""
    base = base or DIR
    for d in (base, base / "tokens"):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for p in profiles or config.PROFILES:
        path = token_path(p, base)
        if path.exists() and not path.is_symlink():
            os.chmod(path, 0o600)
            continue
        if path.is_symlink():
            path.unlink()
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")


def read_token(profile: str, base: Path | None = None) -> str | None:
    try:
        path = token_path(profile, base)
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
            return None
        return path.read_text("utf-8").strip() or None
    except OSError:
        return None


def _peer(writer) -> tuple[int, int, int] | None:
    """(pid, uid, gid) of the process at the other end, as the kernel tells it."""
    sock = writer.get_extra_info("socket")
    try:
        if config.IS_MAC:
            cred = sock.getsockopt(0, 0x001, 76)  # SOL_LOCAL, LOCAL_PEERCRED: struct xucred {version, uid, ngroups, groups}
            pid = sock.getsockopt(0, 0x002, 4)    # LOCAL_PEERPID
            return struct.unpack("i", pid)[0], struct.unpack_from("II", cred)[1], 0
        raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        return struct.unpack("3i", raw)
    except (OSError, AttributeError, struct.error):
        return None


def profile_from_environ(pid: int) -> str | None:
    """The profile the connecting process runs under, from its HERMES_HOME (None if unreadable/unset)."""
    try:
        env = psutil.Process(pid).environ()
    except (psutil.Error, OSError):
        return None
    home = env.get("HERMES_HOME")
    if home:
        p = Path(home)
        if p.parent.name == "profiles":
            return p.name
        if p == config.HERMES_HOME:
            return "default"
    return env.get("HERMES_SESSION_PROFILE") or None


# ----------------------------------------------------------------------------------------------- broker

class Broker:
    def __init__(self, base: Path | None = None, profiles: list[str] | None = None, notify=None,
                 check_environ: bool = True):
        self.base = base or DIR
        self._profiles = list(profiles) if profiles else None
        self.pending: dict[str, Request] = {}
        self.recent: list[dict] = []
        self.created_at: dict[str, list[float]] = {}
        self.notify = notify            # async callable(snapshot) -> None
        self.opened = None              # async callable(request): a new approval, for a notification
        self.server: asyncio.AbstractServer | None = None
        self.check_environ = check_environ

    @property
    def profiles(self) -> list[str]:
        return self._profiles or config.PROFILES

    @property
    def socket_path(self) -> Path:
        return self.base / "agent.sock"

    # ------------------------------------------------------------------ lifecycle
    async def start(self):
        ensure_tokens(self.base, self.profiles)
        path = self.socket_path
        if path.exists() or path.is_symlink():
            if path.is_socket() and not path.is_symlink():
                # Never steal a live socket (e.g. a test instance started while the service runs): only a stale
                # one, nobody listening, is replaced.
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                probe.settimeout(1)
                try:
                    probe.connect(str(path))
                    live = True
                except OSError:
                    live = False
                finally:
                    probe.close()
                if live:
                    raise RuntimeError("another Hermes Agent Manager instance already serves owner input here")
                path.unlink()
            else:
                raise RuntimeError(f"{path} exists and is not a socket")
        old = os.umask(0o177)
        try:
            self.server = await asyncio.start_unix_server(self._handle, path=str(path), limit=MAX_LINE)
        finally:
            os.umask(old)
        os.chmod(path, 0o600)
        log.info("owner-input socket ready (%d profiles)", len(self.profiles))

    async def stop(self):
        for r in list(self.pending.values()):
            self._finish(r, "cancelled", {"status": "cancelled", "reason": "Hermes Agent Manager is shutting down"})
        if not self.server:
            return  # never started (or refused to take over a live socket): leave the path alone
        self.server.close()
        try:
            await asyncio.wait_for(self.server.wait_closed(), 2)
        except (asyncio.TimeoutError, Exception):  # noqa: BLE001
            pass
        self.server = None
        try:
            if self.socket_path.is_socket():
                self.socket_path.unlink()
        except OSError:
            pass

    # ------------------------------------------------------------------ snapshot for the browser
    def snapshot(self) -> dict:
        now = time.time()
        return {"pending": [r.public() for r in sorted(self.pending.values(), key=lambda r: r.created) if r.expires > now],
                "recent": list(self.recent), "terminal_url": TERMINAL_URL, "now": now}

    async def _changed(self):
        if self.notify:
            try:
                await self.notify(self.snapshot())
            except Exception:  # noqa: BLE001
                log.warning("owner-input notify failed")

    async def _tell_opened(self, r: Request):
        if self.opened:
            try:
                await self.opened(r)
            except Exception:  # noqa: BLE001
                log.warning("notification for an approval failed", exc_info=True)

    # ------------------------------------------------------------------ approvals of Hermes itself (server/approvals.py)
    async def put(self, profile: str, label: str, action: str, expires: float, handler, tell: bool = True) -> Request:
        now = time.time()
        r = Request(id=secrets.token_urlsafe(18), profile=profile, kind="confirm", label=label, purpose=action, command="", watch_for="",
                    created=now, expires=expires, pid=0, approval=True, handler=handler)
        self.pending[r.id] = r
        await self._changed()
        if tell:
            await self._tell_opened(r)
        return r

    async def withdraw(self, r: Request):
        if r.status == "pending" and self._finish(r, "expired" if time.time() >= r.expires - 2 else "closed", {}):
            await self._changed()

    def _finish(self, r: Request, status: str, result: dict) -> bool:
        if r.status != "pending":
            return False
        r.status = status
        r.finished = time.time()
        self.pending.pop(r.id, None)
        self.recent.insert(0, r.summary())
        del self.recent[RECENT_KEEP:]
        if r.future and not r.future.done():
            r.future.set_result(result)
        log.info("owner-input request %s… profile=%s kind=%s -> %s", r.id[:6], r.profile, r.kind, status)
        return True

    # ------------------------------------------------------------------ agent side (unix socket)
    def _rate_ok(self, profile: str, approval: bool = False) -> str | None:
        now = time.time()
        key = f"{profile} approvals" if approval else profile
        hist = [t for t in self.created_at.get(key, []) if now - t < RATE_WINDOW]
        self.created_at[key] = hist
        if len(hist) >= (MAX_APPROVALS_PER_WINDOW if approval else MAX_CREATED_PER_WINDOW):
            return "too many requests from this agent in the last 10 minutes; try again later"
        if sum(1 for r in self.pending.values() if r.profile == profile and not r.handler and r.approval == approval) >= MAX_PENDING_PER_PROFILE:
            return "this agent already has the maximum number of requests waiting for the owner"
        if sum(1 for r in self.pending.values() if not r.handler) >= MAX_PENDING_TOTAL:
            return "too many requests are waiting for the owner"
        return None

    def validate(self, msg: dict, peer: tuple[int, int, int] | None) -> tuple[str, dict]:
        """Check one request line from the helper. Returns (op, cleaned fields) or raises InputError."""
        if not isinstance(msg, dict) or msg.get("v") != 1:
            raise InputError("bad request (protocol version)")
        if peer is None or peer[1] != os.getuid():
            raise InputError("refused: the helper must run as the same user as Hermes Agent Manager", 403)
        profile = msg.get("profile")
        if profile not in self.profiles:
            raise InputError("refused: unknown agent profile", 403)
        ensure_tokens(self.base, [profile])  # a profile made after this app started
        token = read_token(profile, self.base)
        given = msg.get("token")
        if not token or not isinstance(given, str) or not hmac.compare_digest(token, given):
            raise InputError("refused: bad or missing profile token", 403)
        if self.check_environ:
            env_profile = profile_from_environ(peer[0])
            # The gateway runs the plugins of every agent in one process that has the main home. From there only an approval
            # is accepted for another agent: it gives nothing back but the owner's yes or no.
            served = env_profile == "default" and msg.get("op") == "confirm" and msg.get("style") == "approval"
            if env_profile and env_profile != profile and not served:
                raise InputError("refused: the request names a different profile than the process runs under", 403)
        op = msg.get("op")
        if op == "ping":
            return op, {"profile": profile}
        if op not in KINDS:
            raise InputError("unknown operation")
        try:
            timeout = int(msg.get("timeout") or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            raise InputError("timeout must be a number of seconds")
        timeout = max(MIN_TIMEOUT, min(MAX_TIMEOUT, timeout))
        approval = op == "confirm" and msg.get("style") == "approval"
        f = {"profile": profile, "kind": op, "timeout": timeout, "approval": approval, "label": _clean(msg.get("label"), 200),
             "purpose": _clean(msg.get("purpose"), MAX_ACTION_LEN if approval else 600, multiline=True),
             "command": _clean(msg.get("command"), 4000, multiline=True), "watch_for": _clean(msg.get("watch_for"), 200)}
        if op == "terminal" and not f["command"]:
            raise InputError("a terminal request needs --command")
        if op != "terminal" and not f["label"]:
            raise InputError("a request needs --label (the text shown to the owner)")
        if approval and not f["purpose"]:
            raise InputError("an approval needs the exact action in purpose")
        if op == "terminal" and not f["label"]:
            f["label"] = "Please run this command in your terminal"
        return op, f

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        req: Request | None = None
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), 10)
            except (asyncio.TimeoutError, ValueError, asyncio.LimitOverrunError):
                return
            try:
                msg = json.loads(line.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                await self._send(writer, {"ok": False, "error": "bad request"})
                return
            peer = _peer(writer)
            try:
                op, f = self.validate(msg, peer)
            except InputError as exc:
                log.warning("owner-input request refused: %s", exc.message)
                await self._send(writer, {"ok": False, "error": exc.message})
                return
            if op == "ping":
                await self._send(writer, {"ok": True, "profile": f["profile"]})
                return
            why = self._rate_ok(f["profile"], f["approval"])
            if why:
                await self._send(writer, {"ok": False, "error": why})
                return
            now = time.time()
            self.created_at.setdefault(f"{f['profile']} approvals" if f["approval"] else f["profile"], []).append(now)
            req = Request(id=secrets.token_urlsafe(18), profile=f["profile"], kind=f["kind"], label=f["label"],
                          purpose=f["purpose"], command=f["command"], watch_for=f["watch_for"], created=now,
                          expires=now + f["timeout"], pid=peer[0] if peer else 0, approval=f["approval"],
                          future=asyncio.get_running_loop().create_future())
            self.pending[req.id] = req
            log.info("owner-input request %s… created profile=%s kind=%s timeout=%ds", req.id[:6], req.profile,
                     req.kind, f["timeout"])
            await self._send(writer, {"ok": True, "id": req.id, "expires": req.expires})
            await self._changed()
            if req.approval:
                await self._tell_opened(req)

            eof = asyncio.ensure_future(reader.read(1))   # the helper never sends more: data or EOF = it went away
            try:
                done, _ = await asyncio.wait({req.future, eof}, timeout=max(0.0, req.expires - time.time()),
                                             return_when=asyncio.FIRST_COMPLETED)
            finally:
                if not eof.done():
                    eof.cancel()
            if req.future in done:
                result = req.future.result()
            elif eof in done:
                self._finish(req, "cancelled", {"status": "cancelled"})
                result = None
            else:
                self._finish(req, "expired", {"status": "expired"})
                result = {"status": "expired"}
            if result is not None:
                await self._send(writer, result)
            result = None  # drop our reference to any answer
            await self._changed()
        except (ConnectionError, asyncio.IncompleteReadError):
            if req:
                self._finish(req, "cancelled", {"status": "cancelled"})
                await self._changed()
        except asyncio.CancelledError:
            if req:
                self._finish(req, "cancelled", {"status": "cancelled"})
            raise
        finally:
            try:
                writer.close()
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    async def _send(writer, obj: dict):
        writer.write(json.dumps(obj).encode("utf-8") + b"\n")
        await writer.drain()

    # ------------------------------------------------------------------ browser side
    async def respond(self, body: dict) -> dict:
        rid = body.get("id")
        profile = body.get("profile")
        action = body.get("action")
        if not isinstance(rid, str) or not ID_RE.match(rid):
            raise InputError("unknown request", 404)
        r = self.pending.get(rid)
        if not r or r.profile != profile:
            raise InputError("this request is no longer waiting (answered, cancelled or expired)", 404)
        if time.time() > r.expires:
            self._finish(r, "expired", {"status": "expired"})
            await self._changed()
            raise InputError("this request has expired", 410)
        if action == "cancel" and not r.handler:
            self._finish(r, "cancelled", {"status": "cancelled", "by": "owner"})
        elif action == "secret":
            if r.kind != "secret":
                raise InputError("this request does not take a secret")
            value = body.get("secret")
            if not isinstance(value, str) or not value or len(value) > MAX_SECRET_LEN or "\0" in value or "\n" in value:
                raise InputError("enter a value (one line, up to 4096 characters)")
            redact.register_secret(value)
            self._finish(r, "answered", {"status": "answered", "secret": value})
            value = None
            body.pop("secret", None)
        elif action == "done":
            if r.kind != "terminal":
                raise InputError("this request is not a terminal request")
            ok = body.get("ok") is True
            output = _clean(body.get("output"), MAX_OUTPUT_LEN, multiline=True)
            output = redact.redact_text(output) if output else ""
            seen = bool(r.watch_for) and bool(output) and r.watch_for in output
            self._finish(r, "done" if ok else "failed", {"status": "done" if ok else "failed", "output": output,
                                                         "watch_for_seen": seen if output else None})
        elif action == "confirm":
            if r.kind != "confirm":
                raise InputError("this request is not a yes/no question")
            yes = body.get("answer") is True
            if r.handler:  # out of the list first, so that a second tap finds nothing
                self.pending.pop(r.id, None)
                r.status = "answering"
                try:
                    await r.handler(yes)
                    r.status = "pending"
                except InputError:
                    r.status = "pending"
                    self._finish(r, "failed", {})
                    await self._changed()
                    raise
            self._finish(r, "answered", {"status": "answered", "answer": "yes" if yes else "no"})
            if r.approval:
                self.recent[0]["status"] = "approved" if yes else "denied"
                log.info("approval %s… %s by the owner", r.id[:6], self.recent[0]["status"])
        else:
            raise InputError("unknown action")
        await self._changed()
        return {"ok": True, "status": r.status}


# ----------------------------------------------------------------------------------------------- routes

async def api_list(request):
    return web.json_response(request.app["owner_input"].snapshot())


async def api_respond(request):
    broker: Broker = request.app["owner_input"]
    if request.content_length is not None and request.content_length > MAX_LINE:
        return web.json_response({"error": "request too large"}, status=413)
    try:
        raw = request["body"] if "body" in request else await request.content.read(MAX_LINE + 1)  # servers.py may have read it
        if len(raw) > MAX_LINE:
            return web.json_response({"error": "request too large"}, status=413)
        body = json.loads(raw.decode("utf-8"))
        raw = None
    except (UnicodeDecodeError, ValueError):
        return web.json_response({"error": "invalid JSON"}, status=400)
    if not isinstance(body, dict):
        return web.json_response({"error": "JSON object expected"}, status=400)
    try:
        res = await broker.respond(body)
    except InputError as exc:
        return web.json_response({"error": exc.message}, status=exc.status)
    finally:
        body.clear()
    return web.json_response(res)


async def _on_startup(app):
    try:
        await app["owner_input"].start()
    except Exception as exc:  # noqa: BLE001  (the rest of the app must still come up)
        log.error("owner-input socket could not start: %s", exc.__class__.__name__)


async def _on_cleanup(app):
    await app["owner_input"].stop()


def register(app, broadcast=None) -> Broker:
    async def notify(snap):
        if broadcast:
            await broadcast(app, {"type": "owner_input", **snap})
    broker = Broker(notify=notify)
    app["owner_input"] = broker
    app.router.add_get("/api/owner-input", api_list)
    app.router.add_post("/api/owner-input/respond", api_respond)
    app.on_startup.append(_on_startup)
    app.on_cleanup.append(_on_cleanup)
    return broker
