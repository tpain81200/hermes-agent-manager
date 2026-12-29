"""App only: agents keep their Signal conversations, but nothing goes to Signal any more (docs/APP-ONLY.md).

Hermes ties a conversation to the chat app it began in. Without a connected adapter for that app the conversation can
still be read and continued here, but results of background helpers and scheduled reports are refused. So instead of
switching Signal off, Hermes' Signal adapter is pointed at this module (SIGNAL_HTTP_URL in the agent's .env). It speaks
the few calls of signal-cli's HTTP daemon that the adapter uses:

  GET  /api/v1/check     the daemon is there
  GET  /api/v1/events    the stream of received messages: always empty. Nothing can ever come IN through here, so nobody
                         can pose as the owner; what the owner writes goes through the app and its sign-in only.
  POST /api/v1/rpc       `send` is accepted for the owner and refused for anybody else

Replies and reports are already in the conversation, which tells the owner itself (server/news.py). Only what is NOT
there (Hermes going down or coming back, for example) is told as news. Listens on 127.0.0.1, and only with HAM_CHANNEL_PORT.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid

from aiohttp import web

from . import config, live, settings

log = logging.getLogger("ham.channel")

WAIT_S = 6.0        # a reply is stored about when it is sent
KEEPALIVE_S = 15.0
MAX_WAITING = 50
QUIET = {"sendTyping": {}, "sendReaction": {}, "sendReceipt": {}, "listContacts": [], "getContact": {}}


def _env(profile: str, name: str) -> str:
    return settings._env_line(config.profile_home(profile) / ".env", name) or ""


def url() -> str:
    return f"http://127.0.0.1:{config.CHANNEL_PORT}"


def profile_of(account) -> str | None:
    return next((p for p in config.discover_profiles() if account and _env(p, "SIGNAL_ACCOUNT") == account), None)


def is_owner(profile: str, who) -> bool:
    known = {_env(profile, "SIGNAL_HOME_CHANNEL"), *(x.strip() for x in _env(profile, "SIGNAL_ALLOWED_USERS").split(","))}
    return isinstance(who, str) and who in known - {"", "*"}


def app_only() -> bool:
    """Do all agents that had Signal use this module now?"""
    urls = [u for u in (_env(p, "SIGNAL_HTTP_URL") for p in config.discover_profiles()) if u] if config.CHANNEL_PORT else []
    return bool(urls) and all(u.rstrip("/") == url() for u in urls)


def _letters(text) -> str:
    return re.sub(r"[\W_]+", "", live.plain(str(text or ""))).lower()


def _stored(app, profile: str, text: str) -> tuple[bool, str]:
    """(is it in the agent's main conversation, that conversation's id)"""
    store = app["store"]
    s = store.chat_session(profile)
    if not s:
        return False, ""
    want = _letters(text)
    piece = want[:80]
    return any(piece in _letters(r.get("text")) for r in store.messages(profile, s["id"], limit=30)), s["id"]


async def _tell(app, profile: str, text: str) -> None:
    if "/approve" in text:  # a question: nearly always there as a live card; if not, it becomes one
        if "```" not in text:
            return
        at = time.time()
        await asyncio.sleep(min(WAIT_S, 1.5))
        await app["courier"].ask(profile, {"id": uuid.uuid4().hex, "at": at, "text": text})
        return
    await asyncio.sleep(WAIT_S)
    known, sid = await asyncio.to_thread(_stored, app, profile, text)
    if known or not sid or any((profile, sid) in c.watching for c in app["browsers"]):
        return
    await app["news"].add("reply", profile, config.PROFILE_LABELS.get(profile, profile), text, sid=sid)


def _answer(app, method: str, params: dict):
    """The result, or ValueError with the reason why not."""
    profile = profile_of(params.get("account"))
    if profile is None:
        raise ValueError("unknown account")
    if method in QUIET:
        return QUIET[method]
    if method != "send":
        raise ValueError(f"{method} is not available: this agent only talks through the app")
    to = params.get("recipient")
    if params.get("groupId") or not isinstance(to, list) or not to or not all(is_owner(profile, x) for x in to):
        log.warning("refused a message of %s to somebody else than the owner", profile)
        raise ValueError("not sent: this agent only reaches its owner, through the app")
    text = params.get("message")
    waiting = app["channel_tasks"]
    if isinstance(text, str) and text.strip() and len(waiting) < MAX_WAITING:
        task = asyncio.create_task(_tell(app, profile, text))
        waiting.add(task)
        task.add_done_callback(_done(waiting))
    return {"timestamp": int(time.time() * 1000), "results": [{"type": "SUCCESS"}]}


def _done(waiting: set):
    def done(task):
        waiting.discard(task)
        if not task.cancelled() and task.exception():
            log.error("telling failed", exc_info=task.exception())
    return done


@web.middleware
async def local_only(request, handler):
    """Programs on this computer only; a web page that reaches 127.0.0.1 sends an Origin or another Host."""
    if request.headers.get("Origin") or request.host.lower() not in (f"127.0.0.1:{config.CHANNEL_PORT}", f"localhost:{config.CHANNEL_PORT}"):
        raise web.HTTPForbidden()
    return await handler(request)


def make_channel(app: web.Application) -> web.Application:
    ch = web.Application(middlewares=[local_only], client_max_size=4 * 1024 * 1024)

    async def check(request):
        return web.Response(text="ok")

    async def events(request):
        resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "Cache-Control": "no-store"})
        await resp.prepare(request)
        try:
            while True:
                await resp.write(b": nothing\n\n")
                await asyncio.sleep(KEEPALIVE_S)
        except (ConnectionError, asyncio.CancelledError):
            pass
        return resp

    async def rpc(request):
        try:
            body = await request.json()
            method, params, rid = str(body["method"]), body.get("params") or {}, body.get("id")
            if not isinstance(params, dict):
                raise TypeError
        except (ValueError, KeyError, TypeError, AttributeError):
            raise web.HTTPBadRequest()
        try:
            return web.json_response({"jsonrpc": "2.0", "id": rid, "result": _answer(app, method, params)})
        except ValueError as exc:
            return web.json_response({"jsonrpc": "2.0", "id": rid, "error": {"code": -1, "message": str(exc)}})

    ch.router.add_get("/api/v1/check", check)
    ch.router.add_get("/api/v1/events", events)
    ch.router.add_post("/api/v1/rpc", rpc)
    return ch


def register(app: web.Application) -> None:
    app["channel_tasks"] = set()
    if not config.CHANNEL_PORT:
        return

    async def run(app):
        runner = web.AppRunner(make_channel(app), access_log=None, shutdown_timeout=1)
        await runner.setup()
        try:
            await web.TCPSite(runner, "127.0.0.1", config.CHANNEL_PORT).start()
            log.info("app-only channel for Hermes on %s", url())
        except OSError as exc:
            log.error("the app-only channel cannot use port %d: %s", config.CHANNEL_PORT, exc.strerror)
        yield
        for t in list(app["channel_tasks"]):
            t.cancel()
        await runner.cleanup()
    app.cleanup_ctx.append(run)
