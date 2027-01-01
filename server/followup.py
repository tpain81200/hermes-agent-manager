"""After a Live call: the agent keeps working, and the owner is told when it has finished (docs/API.md, section 6).

  POST /api/live/hangup    {profile, session_id, text?, interrupted?}  -> {ok, waiting}
  GET  /api/live/notices   ?after=<seconds>                            -> {notices: [...], now}
  GET  /api/push  POST /api/push/subscribe {subscription}  POST /api/push/unsubscribe {endpoint}

A turn in Hermes never depends on who is listening, so hanging up stops nothing. This module only keeps listening to the
conversation in the client's place. `text` is what was said right before hanging up and not handed over yet.
Notices are kept in memory for a day and hold a short preview of the answer with secrets masked."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid

from aiohttp import web

from . import auth, config, live, pictures, redact
from .gateway_bridge import GatewayError
from .security import bearer

try:
    from . import apns, push
except ImportError:  # the cryptography package is missing: everything but push works
    apns = push = None

log = logging.getLogger("ham.followup")

SETTLE_S = 2.5         # Hermes can report an answer and go straight on with the next step
CHECK_S = 20.0         # also look now and then: an event can be lost while Hermes restarts
START_S = 45.0         # words were handed over but no work ever began
GIVE_UP_S = 12 * 3600
KEEP_S = 86400


class Followup:
    def __init__(self, center: "Center", profile: str, sid: str):
        self.center, self.profile, self.sid = center, profile, sid
        self.wake = asyncio.Event()
        self.text, self.status, self.asked = "", None, set()
        self.started = self.completed = False
        self.since = time.monotonic()

    async def on_message(self, msg: dict) -> None:
        """Called by the bridge like a browser that is watching this conversation."""
        if msg.get("type") == "event":
            ev, payload = msg["event"], msg["event"].get("payload") or {}
            if ev["type"] == "message.start":
                self.started, self.text = True, ""
            elif ev["type"] == "message.complete":
                self.started = self.completed = True
                self.text, self.status = payload.get("text") or self.text, payload.get("status")
            elif ev["type"] not in ("approval.request", "clarify.request", "approval.settled", "clarify.settled", "session.info"):
                return
        self.wake.set()

    async def _running(self, watch) -> bool:
        """What Hermes itself says; the watch is only a hint between two steps."""
        if watch.running or watch.pending:
            return True
        try:
            res = await self.center.bridge.call("session.list", {"profile": self.profile, "limit": 50}, timeout=10)
        except GatewayError:
            return watch.subscription_id is None  # Hermes is restarting: ask again later
        ids = {watch.session_id, watch.requested_id}
        return any(isinstance(s, dict) and s.get("running") and ids & {s.get("session_id"), s.get("id")}
                   for s in (res.get("sessions") or []) if isinstance(res, dict))

    async def run(self) -> None:
        bridge = self.center.bridge
        try:
            while time.monotonic() - self.since < GIVE_UP_S:
                try:
                    await asyncio.wait_for(self.wake.wait(), CHECK_S)
                except asyncio.TimeoutError:
                    pass
                self.wake.clear()
                watch = bridge._find_watch(self.profile, self.sid)
                if watch is None or self.on_message not in watch.browsers:
                    watch = await bridge.watch(self.on_message, self.profile, self.sid)
                fresh = [p for p in watch.prompts if p.get("prompt_id") not in self.asked]
                if fresh:
                    self.asked |= {p.get("prompt_id") for p in fresh}
                    await self.center.tell(self, "waiting", fresh[0].get("description") or fresh[0].get("command") or "")
                if watch.prompts:
                    continue
                if self.completed:
                    await asyncio.sleep(SETTLE_S)
                elif not self.started and time.monotonic() - self.since < START_S:
                    continue
                if not watch.prompts and not await self._running(watch):
                    bad = self.status not in (None, "complete", "interrupted")
                    if self.status != "interrupted":  # stopped by the owner: nothing to tell
                        await self.center.tell(self, "problem" if bad else "done", self.text or await self._stored_answer())
                    return
        finally:
            self.center.active.pop((self.profile, self.sid), None)
            await bridge.unwatch(self.on_message, self.profile, self.sid)

    async def _stored_answer(self) -> str:
        store = self.center.app.get("store")
        rows = await asyncio.to_thread(store.messages, self.profile, self.sid, limit=20) if store else []
        return next((r["text"] for r in reversed(rows) if r.get("kind") == "assistant" and r.get("text")), "")


class Center:
    """The follow-ups that are running and the notices they made."""

    def __init__(self, app):
        self.app = app
        self.active: dict[tuple[str, str], Followup] = {}
        self.notices: list[dict] = []
        self.tasks: set[asyncio.Task] = set()

    @property
    def bridge(self):
        return self.app["bridge"]

    def spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def hangup(self, profile: str, sid: str, text: str, interrupted: bool) -> bool:
        """True when there is work to wait for."""
        have = self.active.get((profile, sid))
        f = have or Followup(self, profile, sid)
        watch = await self.bridge.watch(f.on_message, profile, sid)
        keep = have is not None
        try:
            if watch.subscription_id is None:
                raise GatewayError(-3, (watch.error or {}).get("message") or "Hermes is not connected for this agent")
            if text:
                f.started = f.completed = False
                f.since = time.monotonic()
                await self.bridge.live_send(profile, sid, text, interrupted=interrupted)
            elif watch.running or watch.prompts:
                f.started = True
                f.asked |= {p.get("prompt_id") for p in watch.prompts}  # seen on the screen of the call
            if have is None and (text or watch.running or watch.pending or watch.prompts):
                keep = True
                self.active[(profile, sid)] = f
                self.spawn(f.run())
            return keep
        finally:
            if not keep:
                await self.bridge.unwatch(f.on_message, profile, sid)

    async def tell(self, f: Followup, kind: str, text: str) -> None:
        text = " ".join(redact.mask_live_secrets(live.plain(text)).split())
        label = config.PROFILE_LABELS.get(f.profile, f.profile)
        notice = {"id": uuid.uuid4().hex, "kind": kind, "profile": f.profile, "session_id": f.sid, "label": label, "at": time.time(),
                  "picture": pictures.version(f.profile),
                  "title": {"done": f"{label} is done", "waiting": f"{label} needs your answer"}.get(kind, f"{label} stopped with a problem"),
                  "text": text[:177] + "…" if len(text) > 178 else text}
        self.notices = [n for n in self.notices if n["at"] > time.time() - KEEP_S][-49:] + [notice]
        log.info("call follow-up profile=%s: %s", f.profile, kind)
        await self.app["broadcast"](self.app, {"type": "notice", "notice": notice})
        if push:
            self.spawn(push.send_all(notice))
            self.spawn(apns.send_all(notice, "calls"))

    def told(self, profile: str, sid: str) -> bool:
        """Was a call in this conversation just reported as done? Then its answer is not news a second time."""
        return any(n["kind"] != "waiting" and (n["profile"], n["session_id"]) == (profile, sid) and n["at"] > time.time() - 60 for n in self.notices)

    async def pass_on(self, n: dict) -> None:
        """A notice of another server (server/servers.py), already named for this one."""
        notice = {**{k: str(n.get(k) or "")[:300] for k in ("id", "kind", "profile", "session_id", "label", "title", "text", "picture")}, "at": time.time()}
        self.notices = [x for x in self.notices if x["at"] > time.time() - KEEP_S][-49:] + [notice]
        await self.app["broadcast"](self.app, {"type": "notice", "notice": notice}, own=True)
        if push:
            self.spawn(push.send_all(notice))
            self.spawn(apns.send_all(notice, "calls"))


def jerr(message, status=400):
    return web.json_response({"ok": False, "error": message}, status=status)


async def hangup(request):
    body = await live._json(request)
    profile, sid = body.get("profile"), body.get("session_id")
    if not live._known(profile) or not isinstance(sid, str) or not 0 < len(sid) <= 128:
        return jerr("invalid session")
    store = request.app.get("store")
    if store and not await asyncio.to_thread(store.session, profile, sid):
        return jerr("unknown session", 404)
    try:
        waiting = await request.app["followup"].hangup(profile, sid, live.spoken_text(body.get("text")), body.get("interrupted") is True)
    except GatewayError as exc:
        return jerr(exc.message, 502)
    return web.json_response({"ok": True, "waiting": waiting})


async def notices(request):
    try:
        after = float(request.query.get("after") or 0)
    except ValueError:
        return jerr("invalid time")
    center = request.app["followup"]
    return web.json_response({"notices": [n for n in center.notices if n["at"] > after], "now": time.time(),
                              "waiting": [{"profile": p, "session_id": s} for p, s in center.active]})


async def push_info(request):
    return web.json_response({"available": push is not None, "key": await asyncio.to_thread(push.public_key) if push else None})


async def push_subscribe(request):
    if not push:
        return jerr("Web Push is not available on this server.", 501)
    if bearer(request) is not None:
        return jerr("only for browsers")
    sub = (await live._json(request)).get("subscription")
    if not await asyncio.to_thread(push.subscribe, sub, auth.login_id(auth.credential(request))):
        return jerr("this browser's push service is not supported")
    return web.json_response({"ok": True})


async def push_unsubscribe(request):
    if push:
        await asyncio.to_thread(push.unsubscribe, (await live._json(request)).get("endpoint"))
    return web.json_response({"ok": True})


def register(app: web.Application) -> None:
    center = app["followup"] = Center(app)
    r = app.router
    r.add_post("/api/live/hangup", hangup)
    r.add_get("/api/live/notices", notices)
    r.add_get("/api/push", push_info)
    r.add_post("/api/push/subscribe", push_subscribe)
    r.add_post("/api/push/unsubscribe", push_unsubscribe)
    if apns:
        apns.register(app)

    async def cleanup(app):
        for t in list(center.tasks):
            t.cancel()
        await asyncio.gather(*center.tasks, return_exceptions=True)
    app.on_cleanup.append(cleanup)
