"""Approvals that come up where the owner is not looking (docs/API.md, section 8).

An agent can stop for an approval in a conversation nobody has on the screen: the line between two agents, a side chat, a
chat on another page. Hermes waits a few minutes and then refuses. This module follows every conversation in which an agent
is working and puts such an approval into the list of requests (server/owner_input.py), so that every client shows it wherever
the owner is, with a notification. The card is made from what Hermes itself says is waiting, never from what an agent wrote
elsewhere, and a tap answers exactly that prompt, once. "For this session" and "always" are not offered here.

Scheduled runs are left alone: Hermes refuses there at once, nobody is asked.
"""
from __future__ import annotations

import asyncio
import logging
import time

from . import config, news, platforms, redact
from .gateway_bridge import GatewayError
from .owner_input import InputError

log = logging.getLogger("ham.approvals")

LOOK_S = 3.0
MAX_FOLLOWED = 40
WAIT_S = 300            # how long Hermes waits when it does not say
UNATTENDED = {"cron"}


class Follow:
    """One conversation with work going on. The bridge calls `heard` like a browser that watches it."""

    def __init__(self, desk: "Desk", profile: str, sid: str, chat: bool, where: str):
        self.desk, self.profile, self.sid, self.chat, self.where = desk, profile, sid, chat, where
        self.idle = 0

    async def heard(self, _msg: dict) -> None:
        self.desk.wake.set()


class Desk:
    def __init__(self, app):
        self.app = app
        self.wake = asyncio.Event()
        self.follows: dict[tuple[str, str], Follow] = {}
        self.cards: dict[tuple[str, str, str], object] = {}  # (agent, conversation, prompt) -> the request in the list
        self.listed_at = 0.0

    @property
    def bridge(self):
        return self.app["bridge"]

    # ------------------------------------------------------------------ which conversations

    async def _working(self) -> None:
        now: set[tuple[str, str]] = set()
        silent = set()
        for p in config.PROFILES:
            if not self.bridge.reachable(p):
                silent.add(p)
                continue
            try:
                res = await self.bridge.call("session.list", {"profile": p, "limit": 100, "include_hidden": True}, timeout=10)
            except GatewayError:
                silent.add(p)
                continue
            for s in (res.get("sessions") or []) if isinstance(res, dict) else []:
                sid = isinstance(s, dict) and s.get("running") and (s.get("session_id") or s.get("id"))
                if not sid or s.get("source") in UNATTENDED:
                    continue
                now.add((p, sid))
                if (p, sid) not in self.follows and len(self.follows) < MAX_FOLLOWED:
                    row = await asyncio.to_thread(self.app["store"].session, p, sid) or {"source": s.get("source")}
                    if row.get("source") not in UNATTENDED:
                        self.follows[(p, sid)] = Follow(self, p, sid, news.talks(row), _where(row))
        for key, f in list(self.follows.items()):
            f.idle = 0 if key in now or f.profile in silent else f.idle + 1
            if f.idle >= 2:
                await self._leave(key)

    async def _leave(self, key) -> None:
        f = self.follows.pop(key)
        await self.bridge.unwatch(f.heard, f.profile, f.sid)

    def _on_screen(self, f: Follow) -> bool:
        """A chat that is open somewhere shows its own card."""
        return f.chat and any((f.profile, f.sid) in getattr(c, "watching", ()) for c in self.app["browsers"])

    # ------------------------------------------------------------------ the cards

    async def look(self) -> None:
        if time.monotonic() - self.listed_at >= LOOK_S:
            await self._working()
            self.listed_at = time.monotonic()
        broker, want = self.app["owner_input"], set()
        for key, f in list(self.follows.items()):
            w = self.bridge._find_watch(f.profile, f.sid)
            if w is None or f.heard not in w.browsers:
                w = await self.bridge.watch(f.heard, f.profile, f.sid)
                if w.error:
                    await self._leave(key)  # looked at again as long as it works
                    continue
            if self._on_screen(f):
                continue
            for p in [p for p in w.prompts if p.get("kind") == "approval" and p.get("prompt_id")]:
                card = (*key, p["prompt_id"])
                want.add(card)
                if card not in self.cards:
                    self.cards[card] = await self._put(f, p)
        for card in [c for c in self.cards if c not in want]:
            await broker.withdraw(self.cards.pop(card))

    async def _put(self, f: Follow, p: dict):
        async def answer(yes: bool) -> None:
            try:
                res = await self.bridge.respond(f.profile, f.sid, "approval", p["prompt_id"], "once" if yes else "deny")
            except GatewayError as exc:
                raise InputError(exc.message, 502)
            if isinstance(res, dict) and res.get("status") == "already_resolved":
                raise InputError("this approval is no longer waiting (answered, withdrawn or expired)", 410)

        what = redact.mask_live_secrets("\n\n".join(x for x in (p.get("command"), f.where) if x))
        label = " ".join((p.get("description") or "An action needs your approval").split())
        until = p.get("deadline_at") or p.get("until") or time.time() + WAIT_S
        if len(label) > 200:
            label, what = label[:199] + "…", f"{p['description']}\n\n{what}"
        # The conversations with the owner already have a notice of their own (server/news.py).
        return await self.app["owner_input"].put(f.profile, label, what, until, answer, tell=not f.chat)

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("looking for approvals failed")
            try:
                await asyncio.wait_for(self.wake.wait(), LOOK_S)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()


def _where(row: dict) -> str:
    source = row.get("source")
    if source == "a2a":
        peer = str(row.get("user_id") or "")
        return f"Asked on the line with {config.PROFILE_LABELS.get(peer, peer)}." if peer else "Asked on the line with another agent."
    title = str(row.get("title") or "").strip()[:80]
    kind = "chat" if platforms.is_chat(source) or source in platforms.CONTINUABLE else f"{source or 'other'} conversation"
    return f"Asked in the {kind} “{title}”." if title else f"Asked in a {kind}."


async def announce(app, r) -> None:
    """A notification for a new approval. A tap goes to the agent's chat, which shows all its open requests."""
    chat = await asyncio.to_thread(app["store"].chat_session, r.profile)
    sid = chat["id"] if chat else ""
    await app["news"].approval(r.profile, sid, r.label, r.id)


def register(app) -> None:
    desk = app["approvals"] = Desk(app)
    app["owner_input"].opened = lambda r: announce(app, r)

    async def run(app):
        task = asyncio.create_task(desk.run())
        yield
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
    app.cleanup_ctx.append(run)
