"""Settings, "Archive sub-agent chats after a day": once a day Hermes' own bulk archive hides every agent's finished helper
sessions that are older than a day. Archived, never deleted; running ones and every other kind of session are left alone.
A chat the owner brings back is pinned in Hermes, which the bulk archive always spares."""
from __future__ import annotations

import asyncio
import json
import logging
import time

from aiohttp import web

from . import app_platform, config, settings
from .fsutil import atomic_write

log = logging.getLogger("ham.tidy")

EVERY_S = 86400
LOOK_S = 600        # how often it looks whether a day has passed (and the first look after a start)
ARCHIVE = ("sessions", "archive", "--source", "subagent", "--older-than", "1d", "--yes")


def state_path():
    return config.DATA_DIR / "archive_sweep.json"


def due(now: float) -> bool:
    if not (config.ALLOW_WRITES and settings.load()["archive_helpers"]):
        return False
    try:
        return now - float(json.loads(state_path().read_text("utf-8"))["at"]) >= EVERY_S
    except (OSError, ValueError, KeyError, TypeError):
        return True


def sweep(now: float | None = None) -> bool:
    """One run over all agents, if one is due."""
    now = time.time() if now is None else now
    if not due(now):
        return False
    state_path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(state_path(), json.dumps({"at": now}), mode=0o600)
    for profile in config.discover_profiles():
        try:
            app_platform._hermes(profile, *ARCHIVE)
        except app_platform.PlatformError as exc:
            log.warning("could not archive the old sub-agent chats of %s: %s", profile, exc)
    return True


def restore_keeps(profile: str, sid: str) -> None:
    app_platform._hermes(profile, "sessions", "pin", sid)


def register(app: web.Application) -> None:
    async def loop():
        while True:
            await asyncio.sleep(LOOK_S)
            try:
                if await asyncio.to_thread(sweep):
                    await app["broadcast"](app, {"type": "settings"})
            except Exception:  # noqa: BLE001
                log.exception("archiving old sub-agent chats failed")

    async def run(app):
        task = asyncio.create_task(loop())
        yield
        task.cancel()

    app.cleanup_ctx.append(run)
