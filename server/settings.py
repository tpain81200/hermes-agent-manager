"""What the owner chooses in the Settings page: names, agents, voices. Kept in data/settings.json (mode 600).

The Fish Audio key is a separate file (data/secrets/fish_api_key, mode 600, folder 700). It is written here and read by
live.py; no route ever returns it."""
from __future__ import annotations

import copy
import json
import os
import re
import threading

from . import config, platforms
from .fsutil import atomic_write

DEFAULT_NAME = "Hermes"
ENGINES = ("auto", "fish", "piper")
FISH_MODELS = ("s2.1-pro-free", "s3-pro-free", "s2.1-pro", "s3-pro")
FISH_VOICE_RE = re.compile(r"^[0-9a-f]{32}$")
PIPER_VOICE_RE = re.compile(r"^[a-z]{2,3}_[A-Z]{2}-[A-Za-z0-9_]{1,40}-(x_low|low|medium|high)$")
TZ_RE = re.compile(r"^[A-Za-z0-9_+-]{1,40}(/[A-Za-z0-9_+-]{1,40}){0,2}$")
DEFAULTS = {"name": DEFAULT_NAME, "timezone": "", "platform": "auto", "public_hosts": [], "order": [], "agents": {},
            "archive_helpers": True, "update_check": True,
            "voice": {"engine": "auto", "fish_model": FISH_MODELS[0], "fish_voice": "", "piper_voice": ""}}
REF_RE = re.compile(r"^(s[0-9a-f]{8})~([a-z0-9][a-z0-9_-]{0,63})$")  # an agent of an added server (server/servers.py)
AGENT_KEYS = ("label", "hidden", "fish_voice", "piper_voice", "chat")
MAX_KEY = 400

_lock = threading.Lock()
_cache: dict = {}


class SettingsError(ValueError):
    pass


def path():
    return config.DATA_DIR / "settings.json"


def key_path():
    return config.DATA_DIR / "secrets" / "fish_api_key"


def load() -> dict:
    """The full settings with defaults filled in. Treat the result as read-only."""
    p = path()
    try:
        st = p.stat()
        sig = (str(p), st.st_mtime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = (str(p), None)
    if _cache.get("sig") == sig:
        return _cache["value"]
    out = copy.deepcopy(DEFAULTS)
    try:
        raw = json.loads(p.read_text("utf-8")) if sig[1] is not None else {}
        if isinstance(raw, dict):
            _merge(out, raw, strict=False)
    except (OSError, ValueError):
        pass
    _cache.update(sig=sig, value=out)
    return out


def _text(v, limit, what) -> str:
    if not isinstance(v, str):
        raise SettingsError(f"{what} must be text")
    v = " ".join("".join(c for c in v if c.isprintable()).split())
    if len(v) > limit:
        raise SettingsError(f"{what} is too long ({limit} characters at most)")
    return v


def _pick(v, allowed, what):
    if v not in allowed:
        raise SettingsError(f"unknown {what}")
    return v


def _match(v, rx, what) -> str:
    if v in ("", None):
        return ""
    if not isinstance(v, str) or not rx.match(v):
        raise SettingsError(f"that is not a valid {what}")
    return v


def _voice(out: dict, new) -> None:
    if not isinstance(new, dict) or set(new) - set(DEFAULTS["voice"]):
        raise SettingsError("unknown voice setting")
    if "engine" in new:
        out["engine"] = _pick(new["engine"], ENGINES, "voice engine")
    if "fish_model" in new:
        out["fish_model"] = _match(new["fish_model"], re.compile(r"^[a-z0-9][a-z0-9._-]{1,40}$"), "Fish Audio model") or FISH_MODELS[0]
    if "fish_voice" in new:
        out["fish_voice"] = _match(new["fish_voice"], FISH_VOICE_RE, "Fish Audio voice id (32 letters and digits)")
    if "piper_voice" in new:
        out["piper_voice"] = _match(new["piper_voice"], PIPER_VOICE_RE, "local voice name")


def _agent(out: dict, new) -> None:
    if not isinstance(new, dict) or set(new) - set(AGENT_KEYS):
        raise SettingsError("unknown agent setting")
    if "label" in new:
        out["label"] = _text(new["label"], 40, "the name")
    if "hidden" in new:
        out["hidden"] = new["hidden"] is True
    if "fish_voice" in new:
        out["fish_voice"] = _match(new["fish_voice"], FISH_VOICE_RE, "Fish Audio voice id (32 letters and digits)")
    if "piper_voice" in new:
        out["piper_voice"] = _match(new["piper_voice"], PIPER_VOICE_RE, "local voice name")
    if "chat" in new:
        out["chat"] = _match(new["chat"], re.compile(r"^(auto|agent:[^\x00-\x1f]{1,300})$"), "conversation") or "auto"


def _merge(cur: dict, patch: dict, strict: bool = True) -> None:
    """Validate *patch* into *cur*. strict: refuse on the first bad value; else skip it (an old or edited file)."""
    def name(v):
        cur["name"] = _text(v, 40, "the assistant name") or DEFAULT_NAME

    def timezone(v):
        v = _match(v, TZ_RE, "time zone")
        if v:
            from zoneinfo import ZoneInfo
            try:
                ZoneInfo(v)
            except Exception:  # noqa: BLE001
                raise SettingsError("that time zone is not known here (example: Europe/Berlin)") from None
        cur["timezone"] = v

    def platform(v):
        cur["platform"] = v if v == "auto" or platforms.is_chat(v) else _pick(v, (), "chat app")

    def public_hosts(v):
        if not isinstance(v, list) or len(v) > 20:
            raise SettingsError("addresses must be a list")
        clean = [config._clean_host(h) for h in v]
        if not all(clean):
            raise SettingsError("that is not a valid address (example: agents.example.com)")
        cur["public_hosts"] = list(dict.fromkeys(clean))

    def order(v):
        if not isinstance(v, list) or not all(isinstance(p, str) and (config.PROFILE_RE.match(p) or REF_RE.match(p)) for p in v) or len(v) > 200:
            raise SettingsError("invalid order")
        cur["order"] = v

    def voice(v):
        _voice(cur["voice"], v)

    def agents(v):
        if not isinstance(v, dict) or len(v) > 200:
            raise SettingsError("invalid agents")
        for p, new in v.items():
            if REF_RE.match(str(p)):  # only how it is shown here; the rest belongs to its own server
                if not isinstance(new, dict) or set(new) - {"label", "hidden"}:
                    raise SettingsError("unknown agent setting")
            elif not config.PROFILE_RE.match(str(p)) or (strict and p not in config.discover_profiles()):
                raise SettingsError("unknown agent")
            a = dict(cur["agents"].get(p, {}))
            _agent(a, new)
            cur["agents"][p] = a

    def archive_helpers(v):
        if not isinstance(v, bool):
            raise SettingsError("that must be on or off")
        cur["archive_helpers"] = v

    def update_check(v):
        if not isinstance(v, bool):
            raise SettingsError("that must be on or off")
        cur["update_check"] = v

    known = {f.__name__: f for f in (name, timezone, platform, public_hosts, order, voice, agents, archive_helpers, update_check)}
    for k, v in patch.items():
        if k not in known:
            if strict:
                raise SettingsError(f"unknown setting: {str(k)[:40]}")
            continue
        try:
            known[k](v)
        except SettingsError:
            if strict:
                raise


def save(patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise SettingsError("JSON object expected")
    with _lock:
        cur = copy.deepcopy(load())
        _merge(cur, patch)
        path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        atomic_write(path(), json.dumps(cur, indent=1), mode=0o600)
        _cache.clear()
    return load()


def forget_server(sid: str) -> None:
    with _lock:
        cur = copy.deepcopy(load())
        cur["agents"] = {k: v for k, v in cur["agents"].items() if not k.startswith(f"{sid}~")}
        cur["order"] = [k for k in cur["order"] if not k.startswith(f"{sid}~")]
        if cur != load():
            atomic_write(path(), json.dumps(cur, indent=1), mode=0o600)
            _cache.clear()


# --------------------------------------------------------------------------------------------- Fish Audio key

def set_fish_key(key: str) -> None:
    if not isinstance(key, str):
        raise SettingsError("paste the key as text")
    key = key.strip()
    p = key_path()
    if not key:
        p.unlink(missing_ok=True)
        return
    if len(key) > MAX_KEY or not re.fullmatch(r"[\x21-\x7e]{8,}", key):
        raise SettingsError("that does not look like an API key")
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(p.parent, 0o700)
    atomic_write(p, key + "\n", mode=0o600)


def _env_line(p, name: str) -> str | None:
    try:
        for line in p.read_text("utf-8").splitlines():
            k, _, v = line.strip().partition("=")
            if k.removeprefix("export ").strip() == name and v.strip():
                return v.strip().strip("'\"") or None
    except (OSError, UnicodeDecodeError):
        pass
    return None


def fish_key() -> tuple[str | None, str | None]:
    """(key, where it came from): the one pasted in Settings, else the one Hermes itself already uses."""
    for p, source in ((key_path(), "app"), (config.HERMES_HOME / "secrets" / "fish_api_key", "hermes")):
        try:
            key = p.read_text("utf-8").strip()
            if key:
                return key, source
        except (OSError, UnicodeDecodeError):
            pass
    key = _env_line(config.HERMES_HOME / ".env", "FISH_API_KEY")
    return (key, "hermes") if key else (None, None)
