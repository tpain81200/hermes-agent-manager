"""What happens while nobody looks: agents answer, need an answer, or finish a scheduled job (docs/API.md, section 6).

    GET /api/news ?after=<seconds>      -> {news: [...], now}
    /ws          {"type": "news", "notice": {...}}      the same, at once

Each entry has the shape of a call notice plus `page` (where a tap goes) and `tag` (a newer entry replaces an older one):
    {id, at, kind, profile, session_id, label, title, text, page, tag}      kind: reply | waiting | job | job_failed
Nothing is stored on disk. The clients decide what to show (their own switches). The conversation is only followed while
its agent is working, because that is the only time it can ask for something.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from urllib.parse import quote

from aiohttp import web

from . import config, cron, live, pictures, platforms, redact
from .followup import Followup, apns, push
from .gateway_bridge import GatewayError

log = logging.getLogger("ham.news")

LOOK_S = 5.0
KEEP, KEEP_S = 200, 86400
OFTEN_S = 1800  # a job that runs more often than this only tells when it fails
REPORT_S = 900
KINDS = ("reply", "waiting", "job", "job_failed")


def chat_page(profile: str, sid: str) -> str:
    return f"chats/{profile}/{quote(sid, safe='')}"


def _short(text: str) -> str:
    text = " ".join(redact.mask_live_secrets(live.plain(text)).split())
    return text[:177] + "…" if len(text) > 178 else text


def talks(row: dict) -> bool:
    """A conversation with the owner: not a scheduled run, a helper, another agent, or a group."""
    source = row.get("source")
    return row.get("chat_type") in (None, "", "dm") if platforms.is_chat(source) else source in platforms.CONTINUABLE


class Looker(Followup):
    """Follows one conversation while its agent works, only to say that it needs an answer."""

    def __init__(self, desk: "Desk", profile: str, sid: str):
        super().__init__(desk, profile, sid)
        self.started = True


class Desk:
    """Also stands in for the Center of server/followup.py: it hands the Looker its bridge and takes what it tells."""

    def __init__(self, app):
        self.app = app
        self.active: dict[tuple[str, str], Looker] = {}
        self.news: list[dict] = []
        self.tasks: set[asyncio.Task] = set()
        self.last: dict[tuple[str, str], int] | None = None  # newest message id seen per conversation
        self.jobs: dict[tuple[str, str], object] | None = None
        self.reports: dict[tuple[str, str], float] = {}  # (profile, job name) of a report seen in a conversation, and when

    @property
    def bridge(self):
        return self.app["bridge"]

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def tell(self, f: Looker, kind: str, text: str) -> None:
        if kind == "waiting":  # that it is done is seen in the conversation itself
            label = config.PROFILE_LABELS.get(f.profile, f.profile)
            await self.add("waiting", f.profile, f"{label} needs your answer", text, sid=f.sid)

    async def add(self, kind: str, profile: str, title: str, text: str, *, sid: str = "", job: str = "") -> None:
        page = chat_page(profile, sid) if sid else f"cron/job/{profile}/{quote(job, safe='')}"
        entry = await self.publish({"kind": kind, "profile": profile, "session_id": sid, "label": config.PROFILE_LABELS.get(profile, profile),
                            "title": title, "text": _short(text), "picture": pictures.version(profile), "page": page, "tag": f"{profile}:{sid or job}"})
        if kind == "waiting":
            self._push(entry)

    async def approval(self, profile: str, sid: str, text: str, rid: str) -> None:
        """An approval that is in the list of requests, not in the conversation `sid`; with a tag of its own, so no reply replaces it."""
        label = config.PROFILE_LABELS.get(profile, profile)
        self._push(await self.publish({"kind": "waiting", "profile": profile, "session_id": sid, "label": label, "title": f"{label} needs your approval",
                                       "text": _short(text), "picture": pictures.version(profile),
                                       "page": chat_page(profile, sid) if sid else f"chats/{profile}", "tag": f"approval:{rid}"}))

    def _push(self, entry: dict) -> None:
        """Somebody waits for the owner: also to browsers that are closed."""
        if push:
            self._spawn(push.send_all({k: entry[k] for k in ("id", "at", "kind", "profile", "session_id", "label", "title", "text", "picture")}))

    async def publish(self, entry: dict, own: bool = False) -> dict:
        """Our own news, or (own=True, not told to other servers) news of an added one: the time is always this server's."""
        entry = {**entry, "id": uuid.uuid4().hex, "at": time.time()}
        self.news = [n for n in self.news if n["at"] > time.time() - KEEP_S][-(KEEP - 1):] + [entry]
        await self.app["broadcast"](self.app, {"type": "news", "notice": entry}, own=own)
        if apns:
            self._spawn(apns.send_all(entry, "news"))
        return entry

    # ------------------------------------------------------------------ looking

    async def look(self) -> None:
        rows = await asyncio.to_thread(self._answers)
        for row in rows:
            calls = self.app["followup"]  # a call that was hung up tells this itself
            if (row["profile"], row["sid"]) not in calls.active and not calls.told(row["profile"], row["sid"]):
                await self.add("reply", row["profile"], config.PROFILE_LABELS.get(row["profile"], row["profile"]), row["text"], sid=row["sid"])
        for kind, p, job, title, text in await asyncio.to_thread(self._finished_jobs):
            await self.add(kind, p, title, text, job=job)
        await self._follow_working()

    def _answers(self) -> list[dict]:
        store, first, out = self.app["store"], self.last is None, []
        seen = self.last or {}
        now: dict[tuple[str, str], int] = {}
        for p in config.AGENT_PROFILES:
            for s in store.list_sessions(p, limit=8):
                if not talks(s):
                    continue
                key = (p, s["id"])
                old = seen.get(key)
                if old is None:
                    newest = store.messages(p, s["id"], limit=1)
                    # A conversation that began since the last look is new from its first message on.
                    old = (newest[-1]["id"] if newest else 0) if first or (s.get("started_at") or 0) < time.time() - 60 else 0
                rows = store.messages(p, s["id"], after_id=old, limit=100) if old else store.messages(p, s["id"], limit=100)
                now[key] = rows[-1]["id"] if rows else old
                self.reports.update({(p, r["report"]): time.time() for r in rows if r.get("report")})
                final = next((r for r in reversed(rows) if r.get("kind") == "assistant" and (r.get("text") or "").strip()
                              and not r.get("tool_calls")), None)
                if final and not first:
                    out.append({"profile": p, "sid": s["id"], "text": final["text"]})
        self.last = {**seen, **now}
        return out

    def _finished_jobs(self) -> list[tuple]:
        first, seen, out = self.jobs is None, self.jobs or {}, []
        now = {}
        for j in cron.jobs_from_files():
            key, ran = (j["profile"], str(j.get("id"))), j.get("last_run_at")
            if j.get("last_status") == "delivery_queued" and not first:
                now[key] = seen.get(key, ran)  # its report is just being sent: look again
                continue
            now[key] = ran
            if first or not ran or ran == seen.get(key, ran) or j["profile"] not in config.AGENT_PROFILES:
                continue
            name, bad = str(j.get("name") or j.get("id")), j.get("last_status") not in (None, "ok", "success")
            before, at = cron._epoch(seen.get(key)), cron._epoch(ran)
            often = before and at and at - before < OFTEN_S
            if bad:
                out.append(("job_failed", *key, f"Job failed: {name}", str(j.get("last_error") or "")))
            elif time.time() - self.reports.get((j["profile"], name), 0) < REPORT_S:
                pass  # its report is in the conversation and was told with its text
            elif not often and not j.get("last_run_silent"):
                out.append(("job", *key, f"Job finished: {name}", config.PROFILE_LABELS.get(j["profile"], j["profile"])))
        self.jobs = now
        return out

    async def _follow_working(self) -> None:
        for p in config.AGENT_PROFILES:
            if not self.bridge.reachable(p):
                continue
            try:
                res = await self.bridge.call("session.list", {"profile": p, "limit": 20}, timeout=10)
            except GatewayError:
                continue
            for s in (res.get("sessions") or []) if isinstance(res, dict) else []:
                sid = isinstance(s, dict) and s.get("running") and (s.get("session_id") or s.get("id"))
                if not sid or (p, sid) in self.active or len(self.active) >= 20:
                    continue
                row = await asyncio.to_thread(self.app["store"].session, p, sid)
                if row and talks(row):
                    f = self.active[(p, sid)] = Looker(self, p, sid)
                    self._spawn(f.run())

    async def run(self) -> None:
        while True:
            try:
                await self.look()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("looking for news failed")
            await asyncio.sleep(LOOK_S)


async def news(request):
    try:
        after = float(request.query.get("after") or 0)
    except ValueError:
        return web.json_response({"error": "invalid time"}, status=400)
    return web.json_response({"news": [n for n in request.app["news"].news if n["at"] > after], "now": time.time()})


def register(app: web.Application) -> None:
    desk = app["news"] = Desk(app)
    app.router.add_get("/api/news", news)

    async def start(app):
        desk._spawn(desk.run())

    async def cleanup(app):
        for t in list(desk.tasks):
            t.cancel()
        await asyncio.gather(*desk.tasks, return_exceptions=True)
    app.on_startup.append(start)
    app.on_cleanup.append(cleanup)
