"""Which Claude Code sessions are HELPER agents (started by a program) rather than the owner's own chats.

Automatic rule: the transcript's `entrypoint` field.
  * "sdk-cli": headless / programmatic launch (`claude -p`, the Agent SDK, Hermes' claude plugin,
    cron and other automation)  -> helper
  * "cli" (interactive terminal, remote control), anything else, or no field -> the owner's own
Nothing with entrypoint "cli" is ever made a helper by this rule; only an explicit override can.

Who launched a helper is inferred from its project folder / cwd and first prompt (see `launcher`).

Overrides live in data/helper_overrides.json (atomic writes):
  {"helper": ["<uuid>", ...],          # always a helper ("Mark as helper")
   "mine": ["<uuid>", ...],            # always the owner's ("Mark as mine"; also every session Hermes Agent Manager
                                       #  itself creates for the owner)
   "helper_projects": ["<project>"]}   # every session in these project folders is a helper
An override equal to what the automatic rule says is removed instead of stored.
"""
from __future__ import annotations

import json
import re
import threading

from . import config
from .claude_sessions import PROJECT_RE, SESSION_ID_RE, project_to_path

REGISTRY = config.DATA_DIR / "helper_overrides.json"
_lock = threading.Lock()

HELPER_ENTRYPOINTS = {"sdk-cli"}

LAUNCHERS = {
    "hermes": "Hermes internal",
    "unattended": "Unattended automation",
    "agent": "an agent",
}


def _clean(data) -> dict:
    if not isinstance(data, dict):
        data = {}
    out = {}
    for key, rx in (("helper", SESSION_ID_RE), ("mine", SESSION_ID_RE), ("helper_projects", PROJECT_RE)):
        vals = data.get(key) or []
        out[key] = sorted({v for v in vals if isinstance(v, str) and rx.fullmatch(v) and v not in (".", "..")}) \
            if isinstance(vals, list) else []
    return out


def load() -> dict:
    try:
        return _clean(json.loads(REGISTRY.read_text("utf-8")))
    except (OSError, ValueError):
        return _clean({})


def auto_helper(entrypoint: str | None) -> bool:
    return entrypoint in HELPER_ENTRYPOINTS


def launcher(project: str | None, cwd: str | None, first_prompt: str | None) -> str:
    """Launcher key (see LAUNCHERS) from the project folder / cwd and the first prompt."""
    path = (cwd or (project_to_path(project) if project else "") or "").rstrip("/")
    hh = str(config.HERMES_HOME).rstrip("/")
    m = re.match(re.escape(hh) + r"/profiles/([^/]+)(/|$)", path)
    if m:
        return f"profile:{m.group(1)}" if m.group(1) in config.PROFILES else "hermes"
    if path == hh or path.startswith(hh + "/"):
        return "hermes"
    pr = (first_prompt or "").lstrip()
    if pr.startswith("[Unattended run]"):
        return "unattended"
    return "agent"


def classify(reg: dict, *, sid: str, project: str | None, cwd: str | None, first_prompt: str | None,
             entrypoint: str | None) -> dict:
    """{helper, source: auto|marked, launcher, launcher_label, entrypoint}."""
    auto = auto_helper(entrypoint)
    if sid in reg.get("mine", []):
        helper, source = False, ("marked" if auto else "auto")
    elif sid in reg.get("helper", []) or (project and project in reg.get("helper_projects", [])):
        helper, source = True, ("marked" if not auto else "auto")
    else:
        helper, source = auto, "auto"
    key = launcher(project, cwd, first_prompt)
    return {"helper": helper, "helper_source": source, "auto_helper": auto, "entrypoint": entrypoint,
            "launcher": key, "launcher_label": config.PROFILE_LABELS.get(key.removeprefix("profile:"), key) if key.startswith("profile:") else LAUNCHERS[key]}


def set_override(sid: str, helper: bool, auto: bool) -> dict:
    """Make `sid` a helper (True) or the owner's (False). Matching the automatic rule clears the override."""
    from .fsutil import atomic_write
    if not SESSION_ID_RE.fullmatch(sid or ""):
        raise ValueError("invalid session")
    with _lock:
        reg = load()
        hs, mine = set(reg["helper"]), set(reg["mine"])
        hs.discard(sid)
        mine.discard(sid)
        if helper != auto:
            (hs if helper else mine).add(sid)
        reg = {"helper": sorted(hs), "mine": sorted(mine), "helper_projects": reg["helper_projects"]}
        REGISTRY.parent.mkdir(parents=True, exist_ok=True)
        atomic_write(REGISTRY, json.dumps(reg, indent=1) + "\n", mode=0o644)
    return reg


def mark_mine(sid: str) -> dict:
    """A session Hermes Agent Manager created for the owner: theirs, whatever its entrypoint says."""
    return set_override(sid, False, True)
