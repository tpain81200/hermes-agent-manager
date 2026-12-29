"""Up to when the owner has read each agent's main conversation, the same on every device: data/read.json {agent: time}.

The time is that of the newest message that was on a screen. A conversation counts as unread when the agent has said
something after it."""
from __future__ import annotations

import json
import threading
import time

from . import config
from .fsutil import atomic_write

_lock = threading.Lock()


def _path():
    return config.DATA_DIR / "read.json"


def load() -> dict[str, float]:
    try:
        data = json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: float(v) for k, v in data.items() if isinstance(v, (int, float))} if isinstance(data, dict) else {}


def mark(profile: str, at: float | None = None) -> tuple[float, bool]:
    """Read up to `at` (now, when it is not given). Never goes back, never into the future. -> (time, did it change)"""
    now = time.time()
    at = now if at is None else min(float(at), now)
    with _lock:
        all_ = load()
        if profile in all_ and all_[profile] >= at:
            return all_[profile], False
        config.DATA_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(_path(), json.dumps({**all_, profile: at}), mode=0o600)
        return at, True


def read_at(profile: str, newest: float | None) -> float:
    """An agent seen for the first time starts as read."""
    known = load().get(profile)
    return mark(profile, newest or 0)[0] if known is None else known
