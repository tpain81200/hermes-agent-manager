"""Server-side bridge to the Hermes gateway's canonical JSON-RPC WebSocket (/api/ws).

One authenticated socket per agent profile, because a gateway ticket is good for one profile. Each connection and each REST call uses a single-use ticket from the
gateway's owner-only control socket (server/gateway_ticket.py); nothing is stored. Browsers and apps talk to *our*
/ws; we multiplex their watches onto gateway subscriptions:

  session.resume {profile, session_id}      attach as a viewer (same live conversation, e.g. a Telegram chat)
  prompt.submit  {profile, session_id, text, submission_id}   admit a turn into that conversation
  session.interrupt / prompt.cancel / approval.respond / clarify.respond / image.attach_bytes

Gateway events ({"method":"event","params":{type,session_id,payload,...}}) are fanned out to every browser
watching that conversation. The gateway owns execution: for a session that belongs to a chat app the agent's reply is
delivered to that app by the gateway itself, and the turn lands in the same session history.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
import uuid

import aiohttp

from . import config, gateway_ticket

log = logging.getLogger("ham.bridge")

class GatewayError(Exception):
    def __init__(self, code, message, data=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data or {}

    def to_dict(self):
        reason = self.data.get("reason") if isinstance(self.data, dict) else None
        return {"code": self.code, "message": str(self.message)[:300], "reason": reason}


class Watch:
    """One gateway subscription shared by every browser watching the same conversation."""

    def __init__(self, profile: str, requested_id: str):
        self.profile = profile
        self.requested_id = requested_id
        self.session_id: str | None = None  # lineage-root id the gateway uses in events
        self.subscription_id: str | None = None
        self.execution_generation: int | None = None
        self.running = False
        self.pending: list = []
        self.prompts: list = []
        self.info: dict = {}
        self.browsers: set = set()
        self.error: dict | None = None
        self.resumed_at = 0.0

    def snapshot(self) -> dict:
        return {"profile": self.profile, "requested_id": self.requested_id, "session_id": self.session_id,
                "execution_generation": self.execution_generation, "running": self.running,
                "pending": self.pending, "prompts": self.prompts, "error": self.error,
                "attached": self.subscription_id is not None}


class Link:
    """One profile's connection to the gateway: connects, reconnects, matches answers to calls."""

    def __init__(self, bridge: "GatewayBridge", profile: str):
        self.bridge = bridge
        self.profile = profile
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.connected = False
        self.origin: str | None = None
        self.capabilities: list = []
        self.last_error: str | None = None
        self._ids = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._send_lock = asyncio.Lock()
        self._ready_evt = asyncio.Event()
        self.task: asyncio.Task | None = None

    async def stop(self):
        if self.task:
            self.task.cancel()
        if self.ws is not None:
            await self.ws.close()

    async def run(self):
        backoff = 1.0
        while True:
            reader = None
            try:
                self.origin, ticket = await asyncio.to_thread(gateway_ticket.mint, "interactive", self.profile)
                url = self.origin.replace("http://", "ws://") + "/api/ws"
                # No Origin header (server-side client). No pings: Hermes' own clients send none on loopback either.
                self.ws = await self.bridge.http().ws_connect(
                    url, protocols=(gateway_ticket.WS_PROTOCOL, gateway_ticket.WS_TICKET_PREFIX + ticket),
                    max_msg_size=32 * 1024 * 1024, timeout=aiohttp.ClientWSTimeout(ws_close=10))
                ticket = None
                reader = asyncio.create_task(self._reader())
                await asyncio.wait_for(self._ready_evt.wait(), timeout=20)
                await self._after_connect()
                backoff = 1.0
                await reader
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - reconnect on anything
                error = _safe_error(exc)
                if error != self.last_error:  # say it once, not at every try
                    log.warning("gateway connection for %s failed: %s", self.profile, error)
                self.last_error = error
            finally:
                if reader is not None:
                    reader.cancel()
                self._ready_evt.clear()
                self.connected = False
                for fut in self._pending.values():
                    if not fut.done():
                        fut.set_exception(GatewayError(-1, "gateway connection lost"))
                self._pending.clear()
                await self.bridge._link_changed(self)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 30)

    async def _after_connect(self):
        try:
            desc = await self.call("runtime.describe", {}, timeout=10)
            caps = desc.get("capabilities") if isinstance(desc, dict) else None
            self.capabilities = list(caps) if isinstance(caps, list) else []
        except GatewayError:
            self.capabilities = []
        if "client-identity-v1" in self.capabilities or "session-client-v1" in self.capabilities:
            try:
                client = {"name": config.APP_ID, "version": config.VERSION}
                if "client-identity-v1" in self.capabilities:
                    client["kind"] = "webapp"
                await self.call("client.capabilities", {"client": client}, timeout=10)
            except GatewayError:
                pass
        self.last_error = None
        self.connected = True
        await self.bridge._link_changed(self)

    async def _reader(self):
        assert self.ws is not None
        async for msg in self.ws:
            if msg.type == aiohttp.WSMsgType.TEXT:
                for line in msg.data.splitlines():
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        frame = json.loads(line)
                    except ValueError:
                        continue
                    await self._on_frame(frame)
            elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE):
                break
        code = self.ws.close_code
        if code and code != 1000:
            self.last_error = f"gateway closed the socket (code {code})"

    async def _on_frame(self, frame: dict):
        if not isinstance(frame, dict):
            return
        if "id" in frame and ("result" in frame or "error" in frame) and frame.get("method") is None:
            fut = self._pending.pop(frame["id"], None) if isinstance(frame["id"], int) else None
            if fut and not fut.done():
                if "error" in frame and frame["error"] is not None:
                    e = frame["error"] if isinstance(frame["error"], dict) else {"message": str(frame["error"])}
                    fut.set_exception(GatewayError(e.get("code"), e.get("message", "error"), e.get("data")))
                else:
                    fut.set_result(frame.get("result"))
            return
        method = frame.get("method")
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        if method == "event":
            if params.get("type") == "gateway.ready":
                self._ready_evt.set()
                return
            await self.bridge._on_event(params, self.profile)
        elif "id" in frame and method:
            # A server->client request (we never opt in to server_requests); refuse politely.
            await self._send({"jsonrpc": "2.0", "id": frame["id"],
                              "error": {"code": -32601, "message": "not supported by this client"}})

    async def _send(self, obj: dict):
        if self.ws is None or self.ws.closed:
            raise GatewayError(-1, "gateway not connected")
        async with self._send_lock:
            await self.ws.send_str(json.dumps(obj) + "\n")

    async def call(self, method: str, params: dict, timeout: float = 30):
        if self.ws is None or self.ws.closed:
            raise GatewayError(-1, "gateway not connected")
        self._ids += 1
        rid = self._ids
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        await self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            self._pending.pop(rid, None)
            raise GatewayError(-2, f"{method} timed out")


class GatewayBridge:
    def __init__(self):
        self.session: aiohttp.ClientSession | None = None
        self.links: dict[str, Link] = {}
        self.connected = False  # at least one agent is reachable
        self.connected_at: float | None = None
        self._task: asyncio.Task | None = None
        self.watches: dict[tuple[str, str], Watch] = {}
        self.listeners: set = set()  # callables(msg) for global status
        self.staged: dict[str, dict] = {}  # handle -> {path, mime, name, profile, session_id, at}
        self.cards: list[tuple[float, str, str]] = []  # (when, profile, command) of the approval cards seen lately
        self.asks: dict[tuple[str, str], list[dict]] = {}  # questions that Hermes only asks in words (add_ask)
        self.on_complete = None  # async callback(profile, session_id, admission_id, payload)

    # ------------------------------------------------------------------ lifecycle

    def http(self) -> aiohttp.ClientSession:
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession()
        return self.session

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._supervise(), name="gateway-bridge")

    async def _supervise(self):
        """Keep one link per discovered profile (profiles can appear and go while the app runs)."""
        while True:
            want = [p for p in config.PROFILES if config.profile_home(p).is_dir()]
            for p in want:
                if p not in self.links:
                    link = self.links[p] = Link(self, p)
                    link.task = asyncio.create_task(link.run(), name=f"gateway-{p}")
            for p in [p for p in self.links if p not in want]:
                await self.links.pop(p).stop()
            await asyncio.sleep(10)

    async def stop(self):
        if self._task:
            self._task.cancel()
        for link in self.links.values():
            await link.stop()
        if self.session is not None:
            await self.session.close()

    def status(self) -> dict:
        main = next((self.links[p] for p in config.PROFILES if p in self.links), None)
        offline = [p for p, k in self.links.items() if not k.connected]
        return {"connected": self.connected, "error": None if self.connected else (main.last_error if main else None),
                "connected_at": self.connected_at, "gateway_url": main.origin if main else None,
                "capabilities": main.capabilities[:80] if main else [], "offline": offline if self.connected else [],
                "token_present": gateway_ticket.available()}

    def reachable(self, profile: str) -> bool:
        return self.links[profile].connected if profile in self.links else self.connected and not self.links

    async def _link_changed(self, link: Link):
        if not link.connected:
            for w in self.watches.values():
                if w.profile == link.profile:
                    w.subscription_id = None
        now = any(k.connected for k in self.links.values())
        if now and not self.connected:
            self.connected_at = time.time()
        self.connected = now
        await self._broadcast_all({"type": "gateway", **self.status()})
        if link.connected:  # re-attach every conversation someone is still watching
            for w in list(self.watches.values()):
                if w.browsers and w.profile == link.profile:
                    asyncio.create_task(self._resume(w))

    async def call(self, method: str, params: dict, timeout: float = 30):
        """A JSON-RPC call on the connection of params["profile"]."""
        link = self.links.get(params.get("profile") or "default")
        if link is None or not link.connected:
            raise GatewayError(-1, "Hermes is not connected for this agent")
        return await link.call(method, params, timeout=timeout)

    # ------------------------------------------------------------------ watches

    def _find_watch(self, profile: str, session_id: str | None) -> Watch | None:
        if not session_id:
            return None
        w = self.watches.get((profile, session_id))
        if w:
            return w
        for w in self.watches.values():
            if w.profile == profile and session_id in (w.session_id, w.requested_id):
                return w
        return None

    async def watch(self, browser, profile: str, session_id: str) -> Watch:
        key = (profile, session_id)
        w = self._find_watch(profile, session_id)
        if w is None:
            w = Watch(profile, session_id)
            self.watches[key] = w
        w.browsers.add(browser)
        if self.reachable(profile) and (w.subscription_id is None or time.time() - w.resumed_at > 3600):
            await self._resume(w)
        return w

    async def unwatch(self, browser, profile: str | None = None, session_id: str | None = None):
        for key, w in list(self.watches.items()):
            if browser in w.browsers and (profile is None or (w.profile == profile and session_id in (w.requested_id, w.session_id))):
                w.browsers.discard(browser)
                if not w.browsers:
                    self.watches.pop(key, None)
                    if w.subscription_id and w.session_id and self.reachable(w.profile):
                        try:
                            await self.call("session.detach", {"profile": w.profile, "session_id": w.session_id,
                                                               "subscription_id": w.subscription_id}, timeout=10)
                        except GatewayError:
                            pass

    async def _resume(self, w: Watch):
        try:
            res = await self.call("session.resume", {"profile": w.profile, "session_id": w.requested_id,
                                                     "omit_messages": True}, timeout=60)
        except GatewayError as exc:
            w.error = exc.to_dict()
            w.subscription_id = None
            await self._to_watchers(w, {"type": "watch", **w.snapshot()})
            # Don't keep a dead watch around; a later watch from the browser retries from scratch.
            for key, val in list(self.watches.items()):
                if val is w:
                    self.watches.pop(key, None)
            return
        res = res if isinstance(res, dict) else {}
        w.session_id = res.get("session_id") or w.requested_id
        w.subscription_id = res.get("subscription_id")
        w.execution_generation = res.get("execution_generation")
        w.running = bool(res.get("running"))
        w.pending = _clean_pending(res.get("pending"))
        w.prompts = _clean_prompts(res.get("prompts") or res.get("open_requests"))
        w.prompts += [p for p in self.asks.get((w.profile, w.requested_id), []) if p["until"] > time.time()]
        w.info = {k: res.get(k) for k in ("message_count", "revision", "last_sequence") if k in res}
        w.error = None
        w.resumed_at = time.time()
        await self._to_watchers(w, {"type": "watch", **w.snapshot()})

    async def _on_event(self, params: dict, profile: str | None = None):
        sid = params.get("session_id")
        etype = params.get("type")
        payload = params.get("payload") if isinstance(params.get("payload"), dict) else {}
        targets = [w for w in self.watches.values() if sid and sid in (w.session_id, w.requested_id) and profile in (None, w.profile)]
        for w in targets:
            gen = params.get("execution_generation")
            if isinstance(gen, int):
                w.execution_generation = gen
            if etype == "session.info":
                if "running" in payload:
                    w.running = bool(payload.get("running"))
                if "pending" in payload:
                    w.pending = _clean_pending(payload.get("pending"))
                if isinstance(payload.get("execution_generation"), int):
                    w.execution_generation = payload["execution_generation"]
            elif etype == "message.start":
                w.running = True
            elif etype == "message.complete":
                w.running = False
            elif etype in ("approval.request", "clarify.request"):
                if etype == "approval.request":
                    self.cards = [c for c in self.cards if c[0] > time.time() - 600] + [
                        (time.time(), w.profile, str(payload.get("command") or ""))]
                w.prompts = [p for p in w.prompts if p.get("prompt_id") != payload.get("prompt_id")] + [
                    _clean_prompt(etype, payload)]
            elif etype in ("approval.settled", "clarify.settled"):
                w.prompts = [p for p in w.prompts if p.get("prompt_id") != payload.get("prompt_id")]
            if etype == "message.complete" and self.on_complete is not None:
                asyncio.create_task(self.on_complete(w.profile, w.requested_id, params.get("admission_id"), payload))
            await self._to_watchers(w, {
                "type": "event", "profile": w.profile, "session_id": w.requested_id, "root_id": w.session_id,
                "event": {"type": etype, "payload": _slim_payload(etype, payload), "seq": params.get("seq"),
                          "admission_id": params.get("admission_id"),
                          "execution_generation": params.get("execution_generation")},
                "state": {"running": w.running, "pending": w.pending, "prompts": w.prompts,
                          "execution_generation": w.execution_generation},
            })

    async def _to_watchers(self, w: Watch, msg: dict):
        msg.setdefault("profile", w.profile)
        msg.setdefault("session_id", w.requested_id)
        for b in list(w.browsers):
            try:
                await b(msg)
            except Exception:  # noqa: BLE001
                w.browsers.discard(b)

    async def _broadcast_all(self, msg: dict):
        for cb in list(self.listeners):
            try:
                await cb(msg)
            except Exception:  # noqa: BLE001
                self.listeners.discard(cb)

    # ------------------------------------------------------------------ actions

    def _attached(self, profile: str, session_id: str) -> Watch:
        w = self._find_watch(profile, session_id)
        if w is None or not w.subscription_id or not w.session_id:
            raise GatewayError(-3, "this conversation is not attached to the gateway yet; wait a moment and retry")
        return w

    async def submit(self, profile: str, session_id: str, text: str, attachments: list[str] | None = None,
                     *, voice_turn: bool = False, submission_id: str | None = None, interrupted: bool = False) -> dict:
        w = self._attached(profile, session_id)
        params = {"profile": profile, "session_id": w.session_id, "text": text,
                  "submission_id": submission_id or f"ham-{uuid.uuid4()}"}
        if voice_turn:
            params["voice_turn"] = True  # routes the turn like a voice message (auxiliary.voice_chat)
        if interrupted:
            params["interrupted"] = True  # the owner talked over the spoken reply: Hermes tells the agent so
        files = []
        for handle in attachments or []:
            st = self.staged.pop(handle, None)
            if st and st["profile"] == profile:
                files.append({"path": st["path"], "mime": st["mime"]})
        if files:
            params["attachments"] = files
        res = await self.call("prompt.submit", params, timeout=60)
        if isinstance(res, dict):
            res = {**res, "submission_id": params["submission_id"]}  # the key Hermes stores on the user row
        return res

    async def new_session(self, profile: str, title: str | None = None) -> str:
        """Start a fresh local conversation with an agent and return its id."""
        params = {"profile": profile, "request_id": f"ham-{uuid.uuid4().hex}", "source": "gui"}
        if title:
            params["title"] = title
        res = await self.call("session.create", params, timeout=60)
        sid = res.get("session_id") if isinstance(res, dict) else None
        if not isinstance(sid, str) or not sid:
            raise GatewayError(-3, "Hermes did not start a new conversation")
        if res.get("subscription_id"):  # creating also attached this socket; watch() attaches again when someone looks
            try:
                await self.call("session.detach", {"profile": profile, "session_id": sid, "subscription_id": res["subscription_id"]}, timeout=10)
            except GatewayError:
                pass
        return sid

    async def interrupt(self, profile: str, session_id: str) -> dict:
        w = self._attached(profile, session_id)
        if not isinstance(w.execution_generation, int):
            raise GatewayError(-3, "no running turn to stop")
        return await self.call("session.interrupt", {"profile": profile, "session_id": w.session_id,
                                                     "execution_generation": w.execution_generation}, timeout=20)

    async def cancel_queued(self, profile: str, session_id: str, admission_id: str) -> dict:
        w = self._attached(profile, session_id)
        # `profile` routes the verb to that profile's authority (the dispatcher accepts it on every verb).
        return await self.call("prompt.cancel", {"profile": profile, "session_id": w.session_id,
                                                 "admission_id": admission_id}, timeout=20)

    async def steer_queued(self, profile: str, session_id: str, admission_id: str) -> dict:
        """'Send now' on a queued bubble: hand its text to the running turn.

        Native path: gateway prompt.steer_queued (the row is transferred to the running turn). The gateway only
        offers it for sessions started from a local surface (cli/tui/desktop/acp); a chat app's rows list no
        'steer' control. For those, fall back to the same effect built from two native verbs: prompt.cancel the
        queued row, then session.steer its text (and if the steer cannot land, it is re-queued as a new prompt,
        never dropped). Attachments cannot be steered, so those rows are refused with a clear message."""
        w = self._attached(profile, session_id)
        item = next((p for p in w.pending if p.get("admission_id") == admission_id), None)
        controls = item.get("controls") if item else None
        if item is None:
            raise GatewayError(-3, _STEER_MESSAGES["not_found"])
        if controls is None or "steer" in controls:
            try:
                res = await self.call("prompt.steer_queued", {"profile": profile, "session_id": w.session_id,
                                                              "admission_id": admission_id}, timeout=20)
                return {"mode": "steered", "via": "gateway", **({k: res.get(k) for k in ("status", "outcome")}
                                                                if isinstance(res, dict) else {})}
            except GatewayError as exc:
                if _steer_refusal_reason(exc) != "unsupported_control":
                    raise GatewayError(exc.code, steer_refusal_message(exc), exc.data)
        if item.get("media_count"):
            raise GatewayError(-3, "This queued message has an attachment, and a steer carries text only. It stays in the queue.")
        text = item.get("text") or ""
        if not text.strip() or len(text) >= 2000:
            raise GatewayError(-3, "This queued message is too long to move into the running turn. It stays in the queue.")
        try:
            await self.cancel_queued(profile, session_id, admission_id)
        except GatewayError as exc:  # the agent already started it (or it is gone): nothing was changed
            raise GatewayError(exc.code, steer_refusal_message(exc), exc.data)
        out = await self.steer(profile, session_id, text)
        return {**out, "via": "cancel+steer"}

    async def live_send(self, profile: str, session_id: str, text: str, *, interrupted: bool = False) -> dict:
        """Words said in a live call. They must never stand in for a tap on an approval or question card, so nothing
        is delivered while one is open."""
        w = self._attached(profile, session_id)
        if w.prompts:
            raise GatewayError(-3, "The agent is waiting for an answer on the screen. Tap it first; voice cannot answer it.")
        if w.running:
            return await self.steer(profile, session_id, text, spoken=True)
        return {"mode": "sent", "receipt": await self.submit(profile, session_id, text, voice_turn=True, interrupted=interrupted)}

    async def steer(self, profile: str, session_id: str, text: str, attachments: list[str] | None = None, *,
                    spoken: bool = False) -> dict:
        """'Send now' from the composer. Steers the running turn (session.steer: the text lands after the next
        tool result). Idle agent, a refusal the gateway marks undelivered, or attachments (a steer is text only)
        all fall back to a normal submit, so the message is never lost."""
        w = self._attached(profile, session_id)
        gen = w.execution_generation
        voice = {"voice_turn": True} if spoken else {}  # a fallback submit of spoken words is a spoken turn
        aside = {"voice_aside": {"spoken": True, "mode": "chained"}} if spoken else {}  # Hermes' own voice-chat marker
        if attachments:
            return {"mode": "queued", "why": "attachments", "receipt": await self.submit(profile, session_id, text, attachments)}
        if not isinstance(gen, int):
            return {"mode": "sent", "why": "idle", "receipt": await self.submit(profile, session_id, text, **voice)}
        # w.running is only a hint (a mid-turn message.complete flips it); the gateway decides: an idle or
        # finished turn answers stale_generation, which is a refusal before anything was delivered.
        try:
            res = await self.call("session.steer", {"profile": profile, "session_id": w.session_id,
                                                    "execution_generation": gen, "text": text, **aside}, timeout=20)
        except GatewayError as exc:
            if _steer_refusal_reason(exc) == "stale_generation":
                return {"mode": "sent", "why": "idle", "receipt": await self.submit(profile, session_id, text, **voice)}
            if _steer_refusal_reason(exc) in ("execution_not_ready", "unsupported_control"):
                return {"mode": "queued", "why": "unsupported", "message": steer_refusal_message(exc),
                        "receipt": await self.submit(profile, session_id, text, **voice)}
            raise GatewayError(exc.code, steer_refusal_message(exc), exc.data)
        res = res if isinstance(res, dict) else {}
        if res.get("status") == "queued":
            return {"mode": "steered", "status": "queued"}
        if res.get("voice_stopped"):
            return {"mode": "voice_stopped"}
        if res.get("delivered") is False:  # no live agent saw it: safe to admit as the next prompt
            return {"mode": "queued", "why": "no_agent", "receipt": await self.submit(profile, session_id, text, **voice)}
        # 'rejected' after delivery is ambiguous: never re-send (it may already be in the turn).
        raise GatewayError(-3, "The agent did not accept the steer (it may have just finished). Check the chat before re-sending.")

    async def add_ask(self, profile: str, session_id: str, ask_id: str, command: str, description: str, until: float) -> None:
        """A question that Hermes puts to a chat app in words only (a scheduled job to agree to): shown as the same card as
        every other approval, and answered the way the words say."""
        p = {"kind": "approval", "prompt_id": f"words:{ask_id}", "execution_generation": None, "command": command,
             "description": description, "choices": ["once", "session", "always", "deny"], "until": until}
        self.asks[(profile, session_id)] = [x for x in self.asks.get((profile, session_id), []) if x["until"] > time.time()] + [p]
        if (w := self._find_watch(profile, session_id)) is not None:
            w.prompts = [*w.prompts, p]
            await self._tell_ask(w, "approval.request", p)
        asyncio.get_running_loop().call_later(max(1.0, until - time.time()), lambda: asyncio.ensure_future(self.end_ask(profile, session_id, p["prompt_id"])))

    async def end_ask(self, profile: str, session_id: str, prompt_id: str) -> bool:
        key = (profile, session_id)
        left = [x for x in self.asks.get(key, []) if x["prompt_id"] != prompt_id]
        known = len(left) != len(self.asks.get(key, []))
        self.asks[key] = left
        if known and (w := self._find_watch(profile, session_id)) is not None:
            w.prompts = [x for x in w.prompts if x.get("prompt_id") != prompt_id]
            await self._tell_ask(w, "approval.settled", {"prompt_id": prompt_id})
        return known

    async def _tell_ask(self, w: Watch, etype: str, payload: dict) -> None:
        await self._to_watchers(w, {
            "type": "event", "profile": w.profile, "session_id": w.requested_id, "root_id": w.session_id,
            "event": {"type": etype, "payload": payload, "seq": None, "admission_id": None, "execution_generation": None},
            "state": {"running": w.running, "pending": w.pending, "prompts": w.prompts, "execution_generation": w.execution_generation}})

    async def respond(self, profile: str, session_id: str, kind: str, prompt_id: str, answer: str) -> dict:
        w = self._attached(profile, session_id)
        if prompt_id.startswith("words:"):
            words = {"once": "/approve", "session": "/approve session", "always": "/approve always", "deny": "/deny"}.get(answer)
            if kind != "approval" or words is None:
                raise GatewayError(-3, "invalid choice")
            if not await self.end_ask(profile, session_id, prompt_id):
                raise GatewayError(-3, "This question is no longer open.")
            return await self.submit(profile, session_id, words)
        gen = w.execution_generation
        for p in w.prompts:
            if p.get("prompt_id") == prompt_id and isinstance(p.get("execution_generation"), int):
                gen = p["execution_generation"]
        if not isinstance(gen, int):
            raise GatewayError(-3, "unknown execution generation")
        if kind == "approval":
            if answer not in ("once", "session", "always", "deny"):
                raise GatewayError(-3, "invalid choice")
            return await self.call("approval.respond", {"profile": profile, "session_id": w.session_id,
                                                        "execution_generation": gen, "prompt_id": prompt_id,
                                                        "choice": answer})
        return await self.call("clarify.respond", {"profile": profile, "session_id": w.session_id, "execution_generation": gen,
                                                   "prompt_id": prompt_id, "answer": answer[:4000]})

    async def rest(self, method: str, path: str, *, profile: str | None = None, body: dict | None = None,
                   timeout: float = 120) -> dict:
        """Call the gateway's dashboard REST API with a single-use ticket (server-side only)."""
        try:
            origin, ticket = await asyncio.to_thread(gateway_ticket.mint, "native-http", profile or "default")
        except gateway_ticket.TicketError as exc:
            raise GatewayError(-1, str(exc))
        params = {"profile": profile} if profile else None
        try:
            async with self.http().request(method, origin + path, params=params, json=body,
                                            headers={gateway_ticket.HTTP_HEADER: ticket},
                                            timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                try:
                    data = await resp.json(content_type=None)
                except (ValueError, aiohttp.ContentTypeError):
                    data = {}
                if resp.status >= 400:
                    detail = data.get("detail") if isinstance(data, dict) else None
                    if isinstance(detail, dict):
                        detail = detail.get("message") or detail.get("error")
                    raise GatewayError(resp.status, str(detail or f"gateway HTTP {resp.status}")[:300])
                return data if isinstance(data, dict) else {"data": data}
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise GatewayError(-1, _safe_error(exc))

    async def subagent_list(self, profile: str, session_id: str) -> dict:
        """Live children of an attached parent (subagent.list). Finished ones disappear from it."""
        w = self._attached(profile, session_id)
        res = await self.call("subagent.list", {"profile": profile, "session_id": w.session_id}, timeout=15)
        rows = []
        for r in (res.get("subagents") or []) if isinstance(res, dict) else []:
            if isinstance(r, dict):
                rows.append({k: r.get(k) for k in ("subagent_id", "parent_id", "depth", "goal", "delegation_id", "model",
                                                   "started_at", "status", "tool_count", "last_tool",
                                                   "child_session_id")})
        return {"subagents": rows}

    async def subagent_interrupt(self, profile: str, session_id: str, subagent_id: str) -> dict:
        w = self._attached(profile, session_id)
        return await self.call("subagent.interrupt", {"profile": profile, "session_id": w.session_id,
                                                      "subagent_id": subagent_id}, timeout=20)

    async def stage_image(self, profile: str, session_id: str, data_b64: str, filename: str) -> dict:
        w = self._attached(profile, session_id)
        res = await self.call("image.attach_bytes", {"profile": profile, "session_id": w.session_id,
                                                     "content_base64": data_b64, "filename": filename[:120]},
                              timeout=60)
        if not isinstance(res, dict) or not res.get("path"):
            raise GatewayError(-3, "gateway did not stage the image")
        handle = secrets.token_urlsafe(16)
        now = time.time()
        for k, v in list(self.staged.items()):
            if now - v["at"] > 3600:
                self.staged.pop(k, None)
        self.staged[handle] = {"path": res["path"], "mime": res.get("mime", "image/png"), "name": res.get("name"),
                               "profile": profile, "at": now}
        return {"handle": handle, "name": res.get("name"), "mime": res.get("mime"), "bytes": res.get("bytes")}

    async def probe(self) -> dict:
        """Read-only self-test used by /api/bridge/selftest (no prompt is posted)."""
        out = {"connected": self.connected, "capabilities_count": len(self.status()["capabilities"])}
        if not self.connected:
            return out
        for profile in config.AGENT_PROFILES:
            try:
                res = await self.call("session.list", {"profile": profile, "limit": 20}, timeout=15)
                rows = res.get("sessions", []) if isinstance(res, dict) else []
                out[profile] = {"live_sessions": len(rows),
                                "sources": sorted({str(r.get("source")) for r in rows if isinstance(r, dict)})}
            except GatewayError as exc:
                out[profile] = {"error": exc.to_dict()}
        return out


_STEER_MESSAGES = {
    "session_idle": "The agent is idle now, so this message will just run in its turn.",
    "steer_unavailable": "The agent cannot take a steer right now (it is between steps or finishing). It stays in the queue.",
    "admission_started": "The agent already started this message.",
    "unsupported_control": "This conversation cannot be steered (the agent type has no steer support). It stays in the queue.",
    "execution_not_ready": "The agent is still starting its turn and cannot take a steer yet.",
    "not_found": "That message is no longer queued.",
    "stale_generation": "The agent had just finished that turn.",
}


def _steer_refusal_reason(exc: GatewayError) -> str:
    blob = " ".join([str(exc.message), json.dumps(exc.data, default=str) if exc.data else ""])
    for key in _STEER_MESSAGES:
        if key in blob:
            return key
    return ""


def steer_refusal_message(exc: GatewayError) -> str:
    return _STEER_MESSAGES.get(_steer_refusal_reason(exc)) or f"Send now failed: {str(exc.message)[:160]}"


def _safe_error(exc: Exception) -> str:
    """Describe a connection error without a ticket or a URL."""
    status = getattr(exc, "status", None)
    if isinstance(exc, aiohttp.WSServerHandshakeError) or isinstance(status, int):
        return f"gateway refused the connection (HTTP {status})"
    msg = f"{type(exc).__name__}: {exc}"
    msg = re.sub(r"hermes-gateway-ticket\.\S+", "[ticket]", msg)
    msg = re.sub(r"(?i)\b(?:wss?|https?)://\S+", "[url]", msg)
    msg = re.sub(r"(?i)token=[^&\s'\"]+", "token=[REDACTED]", msg)
    return msg[:200]


def _clean_pending(items) -> list:
    out = []
    for p in items if isinstance(items, list) else []:
        if not isinstance(p, dict):
            continue
        from .media_notes import split_media, unwrap_user
        raw, wrapper, _title = unwrap_user(str(p.get("text") or ""))
        if wrapper == "notice":
            continue  # gateway notifications are not the owner's messages
        text, media = split_media(raw)
        out.append({"admission_id": p.get("admission_id"), "text": text[:2000], "media_count": len(media),
                    "status": p.get("status"), "input_id": p.get("input_id"),
                    "controls": [c for c in p["controls"] if isinstance(c, str)] if isinstance(p.get("controls"), list) else None,
                    "mine": str(p.get("input_id") or p.get("request_id") or "").startswith("ham-")})
    return out


def _whole(text: str, limit: int = 12_000) -> str:
    """What is approved must be seen: a text that has to be cut says so."""
    return text if len(text) <= limit else f"{text[:limit]}\n\n[NOT SHOWN: {len(text) - limit} more characters]"


def _clean_prompt(kind: str, payload: dict) -> dict:
    return {"kind": "approval" if kind.startswith("approval") else "clarify",
            "prompt_id": payload.get("prompt_id"), "execution_generation": payload.get("execution_generation"),
            "command": _whole(str(payload.get("command") or "")), "deadline_at": payload.get("deadline_at"),
            "description": str(payload.get("description") or payload.get("question") or "")[:2000],
            "choices": payload.get("choices") if isinstance(payload.get("choices"), list) else None}


def _clean_prompts(items) -> list:
    out = []
    for p in items if isinstance(items, list) else []:
        if isinstance(p, dict) and p.get("prompt_id"):
            out.append(_clean_prompt(str(p.get("kind") or p.get("type") or "approval"), p))
    return out


def _slim_payload(etype: str, payload: dict) -> dict:
    """Forward only display fields (never anything credential-shaped)."""
    if etype in ("message.delta", "message.interim", "thinking.delta", "reasoning.delta"):
        return {"text": payload.get("text") if isinstance(payload.get("text"), str) else ""}
    if etype in ("tool.start", "tool.progress", "tool.complete"):
        args = payload.get("args")
        if not isinstance(args, str):
            try:
                args = json.dumps(args, ensure_ascii=False)[:4000] if args is not None else None
            except (TypeError, ValueError):
                args = None
        return {"tool_id": payload.get("tool_id") or payload.get("tool_call_id"),
                "name": payload.get("tool_name") or payload.get("name"),
                "context": str(payload.get("context") or "")[:500], "args": (args or "")[:4000],
                "summary": str(payload.get("summary") or payload.get("preview") or payload.get("result") or "")[:4000],
                "status": payload.get("status"), "error": bool(payload.get("error"))}
    if etype == "message.complete":
        return {"text": payload.get("text") if isinstance(payload.get("text"), str) else "",
                "status": payload.get("status"), "outcome": payload.get("outcome"),
                "warning": payload.get("warning")}
    if etype == "session.info":
        return {"running": payload.get("running"), "pending": _clean_pending(payload.get("pending"))}
    if etype in ("approval.request", "clarify.request"):
        return _clean_prompt(etype, payload)
    if etype.startswith("subagent."):
        tail = payload.get("output_tail") if isinstance(payload.get("output_tail"), list) else []
        return {k: payload.get(k) for k in ("subagent_id", "parent_id", "child_session_id", "delegation_id", "depth",
                                             "model", "tool_count", "tool_name", "status", "duration_seconds",
                                             "task_index", "task_count")} | {
            "goal": str(payload.get("goal") or "")[:2000], "summary": str(payload.get("summary") or "")[:4000],
            "text": str(payload.get("text") or payload.get("tool_preview") or "")[:1000],
            "output_tail": [{"tool": str(t.get("tool") or "")[:80], "preview": str(t.get("preview") or "")[:300],
                             "is_error": bool(t.get("is_error"))} for t in tail[-5:] if isinstance(t, dict)]}
    if etype == "session.replay_gap":
        return {}
    return {k: v for k, v in payload.items() if isinstance(v, (str, int, float, bool)) and len(str(v)) < 2000}
