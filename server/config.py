"""Runtime configuration: environment variables, plus what the owner chose in Settings and what is found on this machine.

Nothing secret lives here. Everything has a working default, so a normal install needs no environment variable at all.
PROFILES, AGENT_PROFILES, PROFILE_LABELS and TIMEZONE are worked out on every access (see __getattr__): the Hermes
profiles are discovered, and names, order and hidden agents come from Settings."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

VERSION = "0.4.0"  # also in release.json, and the first heading of CHANGELOG.md
API_VERSION = 1
APP_ID = "hermes-agent-manager"

IS_MAC = sys.platform == "darwin"
HOME = Path(os.environ.get("HOME") or Path.home())
APP_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("HAM_DATA_DIR", str(APP_DIR / "data")))
BACKUP_DIR = Path(os.environ.get("HAM_BACKUP_DIR", str(APP_DIR / "backups")))
WEB_DIR = APP_DIR / "web"

# Only this machine itself by default. `tailscale serve` or a reverse proxy publishes it.
HOST = os.environ.get("HAM_HOST", "127.0.0.1")
PORT = int(os.environ.get("HAM_PORT", "9121"))
# App only: a stand-in for the Signal service on this port of 127.0.0.1 (server/channel.py, docs/APP-ONLY.md). 0: off.
CHANNEL_PORT = int(os.environ.get("HAM_CHANNEL_PORT") or 0)

HERMES_HOME = Path(os.environ.get("HAM_HERMES_HOME", str(HOME / ".hermes")))
CLAUDE_DIR = Path(os.environ.get("HAM_CLAUDE_DIR", str(HOME / ".claude")))
GATEWAY_ENV_FILE = HERMES_HOME / ".env"  # variable names only: kept out of Claude Code's environment

GATEWAY_LABEL = os.environ.get("HAM_GATEWAY_LABEL", "ai.hermes.gateway")  # launchd service (macOS)
GATEWAY_UNIT = os.environ.get("HAM_GATEWAY_UNIT", "hermes-gateway")       # systemd unit (Linux)
CRONTAB_FILE = Path(os.environ.get("HAM_CRONTAB_FILE", "/run/hermes-agent-manager/crontab"))

# Allow mutation features (skills/memory edits, archive/restore). Set to 0 for a read-only deployment.
ALLOW_WRITES = os.environ.get("HAM_ALLOW_WRITES", "1") not in ("0", "false", "no")

# Prefix of the browser preferences (localStorage) an earlier app kept on the same address: taken over once per browser.
IMPORT_STORAGE = re.sub(r"[^A-Za-z0-9_-]", "", os.environ.get("HAM_IMPORT_STORAGE", ""))

PROFILE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


def profile_home(profile: str) -> Path:
    if profile == "default":
        return HERMES_HOME
    return HERMES_HOME / "profiles" / profile


# --------------------------------------------------------------------------------------------- discovery

_found: dict = {}


def discover_profiles() -> list[str]:
    """Every Hermes profile on this machine: `default` (the main home) first, then ~/.hermes/profiles/*."""
    hit = _found.get(HERMES_HOME)
    if hit and time.monotonic() - hit[0] < 5:
        return list(hit[1])
    named = []
    try:
        for d in sorted((HERMES_HOME / "profiles").iterdir()):
            if PROFILE_RE.match(d.name) and d.name != "default" and d.is_dir():
                named.append(d.name)
    except OSError:
        pass
    out = ["default", *named]
    _found[HERMES_HOME] = (time.monotonic(), out)
    return list(out)


def _ordered(profiles: list[str]) -> list[str]:
    from . import settings
    order = settings.load()["order"]
    return sorted(profiles, key=lambda p: order.index(p) if p in order else len(order))


def system_timezone() -> str:
    tz = os.environ.get("TZ", "").lstrip(":")
    if "/" in tz and not tz.startswith("/"):
        return tz
    try:
        real = os.path.realpath("/etc/localtime")
        if "zoneinfo/" in real:
            return real.split("zoneinfo/", 1)[1]
    except OSError:
        pass
    return "UTC"


def _timezone() -> str:
    from . import settings
    chosen = os.environ.get("HAM_TIMEZONE") or settings.load()["timezone"]
    if chosen:
        return chosen
    from .manage import load_config
    return str(load_config("default").get("timezone") or "") or system_timezone()


def _labels() -> dict[str, str]:
    from . import settings
    s = settings.load()
    out = {}
    for p in discover_profiles():
        out[p] = s["agents"].get(p, {}).get("label") or (s["name"] if p == "default" else p.replace("-", " ").replace("_", " ").title())
    return out


def _agents() -> list[str]:
    from . import settings
    agents = settings.load()["agents"]
    return [p for p in _ordered(discover_profiles()) if not agents.get(p, {}).get("hidden")]


_DYNAMIC = {"PROFILES": lambda: _ordered(discover_profiles()), "AGENT_PROFILES": _agents, "PROFILE_LABELS": _labels,
            "TIMEZONE": _timezone}


def __getattr__(name: str):
    if name in _DYNAMIC:
        return _DYNAMIC[name]()
    raise AttributeError(name)


# --------------------------------------------------------------------------------------------- public names

def _clean_host(h) -> str:
    h = str(h or "").strip().lower().removeprefix("https://").removeprefix("http://").split("/")[0].rstrip(".")
    return h if re.fullmatch(r"[a-z0-9.-]{1,253}(:\d{1,5})?", h) else ""


_tailscale: dict = {"name": "", "started": False}


def tailscale_bin() -> str | None:
    return shutil.which("tailscale") or next((p for p in ("/Applications/Tailscale.app/Contents/MacOS/Tailscale",
                                                          "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale")
                                              if os.access(p, os.X_OK)), None)


def _find_tailscale() -> None:
    ts = tailscale_bin()
    if not ts:
        return
    try:
        r = subprocess.run([ts, "status", "--json", "--peers=false"], capture_output=True, text=True, timeout=10)
        _tailscale["name"] = _clean_host((json.loads(r.stdout).get("Self") or {}).get("DNSName"))
    except (OSError, ValueError, AttributeError, subprocess.SubprocessError):
        pass


def look_for_tailscale() -> None:
    """Learn this machine's own ts.net name in the background, so `tailscale serve` works without any setting."""
    if not _tailscale["started"] and os.environ.get("HAM_TAILSCALE", "1") != "0":
        _tailscale["started"] = True
        threading.Thread(target=_find_tailscale, daemon=True).start()


def public_hosts() -> set[str]:
    """Names this server is published under. They are only accepted over https."""
    from . import settings
    names = [*os.environ.get("HAM_PUBLIC_HOST", "").split(","), *settings.load()["public_hosts"], _tailscale["name"]]
    return {h for h in map(_clean_host, names) if h}
