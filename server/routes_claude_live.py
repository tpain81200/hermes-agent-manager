"""HTTP + WebSocket glue for interactive Claude Code sessions (see claude_live.py).

State-changing operations travel over the browser WebSocket (`/ws`, Origin-checked at the upgrade)
as `cc.*` ops, because the per-session driving lock belongs to a browser tab and dies with its socket.
Image staging is a POST (Origin + X-HAM-Request checked by the guard middleware).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from aiohttp import web

from . import claude_sessions as cs
from . import config, helper_agents
from .claude_live import ClaudeLiveManager, LiveError, known_project_dirs, CLIENT_RE, PERMISSION_MODES

log = logging.getLogger("ham.claude_live.routes")

READ_OPS = {"cc.attach", "cc.detach", "cc.state"}


def jerr(message, status=400, **extra):
    return web.json_response({"error": message, **extra}, status=status)


def manager(app) -> ClaudeLiveManager:
    return app["cc"]


# ------------------------------------------------------------------------------------- websocket ops

def _bind_client(conn, client: str):
    app = conn.app
    if not isinstance(client, str) or not CLIENT_RE.match(client):
        raise LiveError("missing client id", 400, "client")
    prev = app["cc_clients"].get(client)
    if prev is not None and prev is not conn:
        # The same tab reconnected (its old socket may linger until the heartbeat notices): the newest
        # connection takes the id over, and the old one stops receiving this tab's session events.
        getattr(prev, "cc_clients", set()).discard(client)
        for sid in list(getattr(prev, "cc_watch", set())):
            app["cc_watchers"].get(sid, set()).discard(prev)
        if not prev.ws.closed:
            asyncio.ensure_future(prev.ws.close())
    app["cc_clients"][client] = conn
    if not hasattr(conn, "cc_clients"):
        conn.cc_clients = set()
        conn.cc_watch = set()
    conn.cc_clients.add(client)


async def handle_ws(conn, data: dict):
    op = data.get("op")
    nonce = data.get("nonce")
    mgr = manager(conn.app)
    sid = data.get("sid")
    client = data.get("client")
    try:
        _bind_client(conn, client)
        if op not in READ_OPS and not config.ALLOW_WRITES:
            raise LiveError("writes are disabled on this deployment", 403, "readonly")
        if op != "cc.new" and (not isinstance(sid, str) or not cs.SESSION_ID_RE.fullmatch(sid)):
            raise LiveError("invalid session id")
        mode = data.get("mode") if data.get("mode") in PERMISSION_MODES else "auto"
        result: dict
        if op == "cc.attach":
            if len(conn.cc_watch) >= 8 and sid not in conn.cc_watch:
                raise LiveError("too many Claude sessions open in this tab")
            conn.cc_watch.add(sid)
            conn.app["cc_watchers"].setdefault(sid, set()).add(conn)
            result = {"state": mgr.snapshot(sid)}
        elif op == "cc.detach":
            conn.cc_watch.discard(sid)
            conn.app["cc_watchers"].get(sid, set()).discard(conn)
            result = {}
        elif op == "cc.state":
            result = {"state": mgr.snapshot(sid)}
        elif op == "cc.start":
            result = {"state": await mgr.start(sid, client, mode=mode, take=data.get("take") is True)}
        elif op == "cc.new":
            if data.get("confirm") is not True:
                raise LiveError("confirmation required")
            st = await mgr.create(client, str(data.get("cwd") or ""), mode=mode, title=data.get("title"))
            sid = st["sid"]
            conn.cc_watch.add(sid)
            conn.app["cc_watchers"].setdefault(sid, set()).add(conn)
            log.info("claude live: new session %s requested from the web (cwd %s)", sid, st["cwd"])
            result = {"state": st, "sid": sid}
        elif op == "cc.send":
            text = data.get("text") if isinstance(data.get("text"), str) else ""
            r = await mgr.send(sid, client, text, data.get("images") or [], mode=mode)
            log.info("claude live: message to %s (%d chars, queued=%s)", sid, len(text), r["queued"])
            result = r
        elif op == "cc.send_now":
            text = data.get("text") if isinstance(data.get("text"), str) else None
            result = await mgr.send_now(sid, client, str(data.get("uuid") or "") or None, text, data.get("images") or [], mode=mode)
            log.info("claude live: send now on %s -> %s", sid, result.get("send_now"))
        elif op == "cc.cancel":
            result = await mgr.cancel_queued(sid, client, str(data.get("uuid") or ""))
        elif op == "cc.interrupt":
            result = await mgr.interrupt(sid, client)
        elif op == "cc.respond":
            allow = data.get("decision") == "allow"
            if data.get("decision") not in ("allow", "deny"):
                raise LiveError("decision must be allow or deny")
            result = await mgr.respond(sid, client, str(data.get("request_id") or ""), allow, str(data.get("message") or ""))
            log.info("claude live: approval %s for %s -> %s", data.get("request_id"), sid, "allow" if allow else "deny")
        elif op == "cc.mode":
            result = await mgr.set_mode(sid, client, str(data.get("mode_value") or ""))
        elif op == "cc.stop_task":
            if data.get("confirm") is not True:
                raise LiveError("confirmation required")
            result = await mgr.stop_task(sid, client, str(data.get("task_id") or ""))
        elif op == "cc.remote":
            if data.get("confirm") is not True:
                raise LiveError("confirmation required")
            result = await mgr.remote_control(sid, client, data.get("enabled") is True, mode=mode)
            log.info("claude live: remote control %s for %s", "on" if data.get("enabled") is True else "off", sid)
        elif op == "cc.claim":
            result = {"state": await mgr.claim(sid, client)}
        elif op == "cc.stop":
            result = await mgr.stop(sid, client, reason="stopped from the web")
        else:
            raise LiveError("unknown operation")
        await conn.send({"type": "ack", "nonce": nonce, "ok": True, "op": op, **result})
    except LiveError as exc:
        try:
            await conn.send({"type": "ack", "nonce": nonce, "ok": False, "op": op, "status": exc.status, **exc.to_dict()})
        except ConnectionError:
            pass
    except ConnectionError:
        pass
    except Exception as exc:  # noqa: BLE001
        log.exception("claude live op %s failed", op)
        try:
            await conn.send({"type": "ack", "nonce": nonce, "ok": False, "op": op, "error": f"internal error: {type(exc).__name__}"})
        except ConnectionError:
            pass


def on_disconnect(conn):
    app = conn.app
    for sid in getattr(conn, "cc_watch", set()):
        app["cc_watchers"].get(sid, set()).discard(conn)
    for client in getattr(conn, "cc_clients", set()):
        if app["cc_clients"].get(client) is conn:
            app["cc_clients"].pop(client, None)
            manager(app).release_client(client)


# ------------------------------------------------------------------------------------- HTTP

async def api_live(request):
    mgr = manager(request.app)
    return web.json_response({"sessions": mgr.summary(), "max_sessions": mgr.max_sessions,
                              "idle_timeout": mgr.idle_timeout, "approval_timeout": mgr.approval_timeout,
                              "modes": list(PERMISSION_MODES), "allow_writes": config.ALLOW_WRITES})


async def api_projects(request):
    rows = await asyncio.to_thread(known_project_dirs)
    return web.json_response({"projects": rows, "home": str(config.HOME)})


async def api_stage(request):
    if not config.ALLOW_WRITES:
        return jerr("writes are disabled on this deployment", 403)
    if request.content_length and request.content_length > 8 * 1024 * 1024:
        return jerr("images up to 5 MB", 413)
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        return jerr("invalid JSON")
    if not isinstance(body, dict):
        return jerr("JSON object expected")
    try:
        return web.json_response(manager(request.app).stage_image(str(body.get("data_b64") or ""), str(body.get("filename") or "image")))
    except LiveError as exc:
        return jerr(exc.message, exc.status)


def annotate_remote(app, rows: list[dict]) -> list[dict]:
    """For sessions this app runs, Remote Control state comes from the process itself, not the file."""
    mgr = manager(app)
    for r in rows:
        s = mgr.sessions.get(r.get("id"))
        if s is not None and s.alive:
            r["remote_on"] = bool(s.remote.get("enabled"))
    return rows


def annotate_running(app, running: list[dict]) -> list[dict]:
    pids = manager(app).pids()
    for p in running:
        p["managed"] = p.get("pid") in pids
    return running


def new_session_stub(app, sid: str) -> dict | None:
    """Transcript placeholder for a session started from the web whose file does not exist yet."""
    s = manager(app).sessions.get(sid)
    if not s:
        return None
    return {"id": sid, "project": None, "project_label": cs.project_label("", str(s.cwd)), "state": "saved",
            "title": s.title or "New session", "cwd": str(s.cwd), "size": 0, "total": 0, "start": 0, "end": 0,
            "items": [], "running": True, "subagents": [], "helper": False, "launcher": "agent", "launcher_label": "an agent", "entrypoint": "sdk-cli", "subagent_by_tool": {},
            "pending_file": True}


# ------------------------------------------------------------------------------------- wiring

async def _send_one(conn, msg: dict):
    try:
        await asyncio.wait_for(conn.send(msg), 10)
    except (ConnectionError, asyncio.TimeoutError):
        if not conn.ws.closed:  # a stalled browser must not hold up the session for everyone else
            await conn.ws.close()
    except Exception:  # noqa: BLE001
        pass


async def _listener(app, sid: str, msg: dict):
    """Never awaits a browser: each send is its own task (FIFO through the connection's lock), so the
    process reader keeps draining stdout even if one tab's socket is stuck."""
    targets = list(app["browsers"]) if sid == "*" else list(app["cc_watchers"].get(sid, ()))
    for conn in targets:
        app["cc"].spawn_bg(_send_one(conn, msg))


async def _startup(app):
    app["cc"].start_reaper()


async def _cleanup(app):
    await app["cc"].close()


def register(app):
    app["cc_clients"] = {}
    app["cc_watchers"] = {}

    def alive(client: str) -> bool:
        c = app["cc_clients"].get(client)
        return c is not None and not c.ws.closed

    def created(sid: str, cwd):
        # A session the owner starts here is their own chat even though the process is headless
        # ("sdk-cli"). Scratch/test folders under /tmp stay helpers (the automatic rule applies).
        if not str(cwd).startswith(("/tmp/", "/private/tmp/")):
            helper_agents.mark_mine(sid)

    mgr = ClaudeLiveManager(client_alive=alive, on_created=created)
    app["cc"] = mgr
    mgr.listeners.add(lambda sid, msg: _listener(app, sid, msg))
    r = app.router
    r.add_get("/api/claude/live", api_live)
    r.add_get("/api/claude/projects", api_projects)
    r.add_post("/api/claude/live/stage", api_stage)
    app.on_startup.append(_startup)
    app.on_cleanup.append(_cleanup)
