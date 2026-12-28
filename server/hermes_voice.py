"""Makes the voice chosen in Settings the voice of Hermes itself, so voice notes in Signal, Slack, Telegram... use it too.

Each agent's Hermes config gets one extra text-to-speech provider, `ham` (tools/ham-tts), and `tts.provider` points to it.
Nothing is touched until a voice is changed here or "Use it everywhere now" is pressed. The config is copied to backups/
first, the providers that were there stay, and what was active is remembered, so `restore` can go back to it.

What the provider should speak with is in data/hermes_voice.json:
    {"general": true, "agents": {"<profile>": {"engine", "fish", "model", "piper", "before": {"provider", "use_gateway"}}}}
`general`: the default voice was changed here, so agents that appear later get it as well.

    python -m server.hermes_voice [apply [agent...] | restore]      (./ham voice ...)
"""
from __future__ import annotations

import asyncio
import json
import logging
import shlex
import sys

from . import config, live, settings
from .fsutil import atomic_write, backup
from .gateway_bridge import GatewayBridge, GatewayError
from .manage import load_config

log = logging.getLogger("ham.hermes_voice")
PROVIDER = "ham"
NO_VOICE = "Voice notes in chat apps keep Hermes’ own voice until there is a Fish Audio key or a local voice."
NOT_TAKEN = "Saved here, but Hermes did not take it for voice notes. Is its gateway running?"
_lock = asyncio.Lock()


def path():
    return config.DATA_DIR / "hermes_voice.json"


def read() -> dict:
    try:
        d = json.loads(path().read_text("utf-8"))
        if isinstance(d, dict) and isinstance(d.get("agents"), dict):
            return {"general": d.get("general") is True, "agents": d["agents"]}
    except (OSError, ValueError):
        pass
    return {"general": False, "agents": {}}


def _write(state: dict) -> None:
    path().parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    atomic_write(path(), json.dumps(state, indent=1), mode=0o600)


def command(profile: str) -> str:
    argv = [config.APP_DIR / "tools" / "ham-tts", "--data", config.DATA_DIR.absolute(),
            "--hermes", config.HERMES_HOME.absolute(), "--profile", profile]
    fixed = " ".join(shlex.quote(str(a)) for a in argv).replace("{", "{{").replace("}", "}}")
    return fixed + " {input_path} {output_path}"


def _tts(profile: str) -> dict:
    tts = load_config(profile).get("tts")
    return tts if isinstance(tts, dict) else {}


def active(profile: str) -> bool:
    """Whether Hermes speaks with the voice from Settings for this agent."""
    tts = _tts(profile)
    providers = tts.get("providers")
    ours = providers.get(PROVIDER) if isinstance(providers, dict) else None
    return tts.get("provider") == PROVIDER and not tts.get("use_gateway") and isinstance(ours, dict) \
        and ours.get("command") == command(profile) and profile in read()["agents"]


def choice(profile: str) -> dict | None:
    """What this agent speaks with, or None when neither engine could make a sound."""
    v = live.voice_for(profile)
    fish = v["engine"] != "piper" and settings.fish_key()[0] is not None
    if not fish and not (v["piper"] and live.find_piper_python()):
        return None
    return {"engine": v["engine"], "fish": v["fish"], "model": settings.load()["voice"]["fish_model"], "piper": v["piper"] or ""}


async def _put(bridge, profile: str, tts: dict) -> None:
    await asyncio.to_thread(backup, config.profile_home(profile) / "config.yaml", f"voice-{profile}-config.yaml")
    await bridge.rest("PUT", "/api/config", profile=profile, timeout=30, body={"config": {"tts": tts}, "profile": profile})


async def _give_back(bridge, profile: str, entry: dict) -> None:
    if _tts(profile).get("provider") != PROVIDER:
        return  # changed in Hermes since: leave it
    before = entry.get("before") or {}
    await _put(bridge, profile, {"provider": before.get("provider") or "edge",
                                 **({"use_gateway": True} if before.get("use_gateway") else {})})


async def _follow(bridge, profile: str, new: dict, state: dict) -> None:
    tts, old = _tts(profile), state["agents"].get(profile)
    if tts.get("provider") == PROVIDER:
        before = (old or {}).get("before") or {}
    else:
        before = {"provider": tts.get("provider"), "use_gateway": bool(tts.get("use_gateway"))}
    state["agents"][profile] = {**new, "before": before}
    _write(state)  # before Hermes is told, so the provider always finds its voice
    if active(profile):
        return
    try:
        await _put(bridge, profile, {
            "provider": PROVIDER, **({"use_gateway": False} if tts.get("use_gateway") else {}),
            "providers": {PROVIDER: {"type": "command", "command": command(profile), "output_format": "mp3",
                                     "voice_compatible": True, "timeout": 120}}})
    except (GatewayError, OSError):
        if old is None:
            del state["agents"][profile]
        else:
            state["agents"][profile] = {**new, "before": old.get("before")}
        raise
    log.info("the Hermes voice of %s now follows Settings", profile)


async def apply(bridge, profiles, general: bool = False) -> str:
    """Give these agents their voice from Settings in Hermes too. Returns what went wrong, in words, or ""."""
    async with _lock:
        state, problem = read(), ""
        state["general"] = state["general"] or general
        for p in profiles:
            if not config.profile_home(p).is_dir():
                continue
            new = await asyncio.to_thread(choice, p)
            try:
                if new is not None:
                    await _follow(bridge, p, new, state)
                    continue
                problem = problem or NO_VOICE
                if p in state["agents"]:  # Hermes gets back the voice it had
                    await _give_back(bridge, p, state["agents"][p])
                    del state["agents"][p]
            except (GatewayError, OSError) as exc:
                log.warning("the Hermes voice of %s was not changed: %s", p, type(exc).__name__)
                problem = NOT_TAKEN
        _write(state)
        return problem


async def restore(bridge) -> None:
    """Every agent back to the text-to-speech provider it had before."""
    async with _lock:
        state = read()
        for p, entry in list(state["agents"].items()):
            if config.profile_home(p).is_dir():
                await _give_back(bridge, p, entry)
            del state["agents"][p]
            _write(state)
        _write({"general": False, "agents": {}})


def touched(old: dict, new: dict) -> tuple[list[str], bool]:
    """(agents whose voice differs between two settings, whether it was the default voice that changed)."""
    if old["voice"] != new["voice"]:
        return config.PROFILES, True

    def own(s, p):
        return [s["agents"].get(p, {}).get(k) or "" for k in ("fish_voice", "piper_voice")]
    return [p for p in config.PROFILES if own(old, p) != own(new, p)], False


def followers() -> list[str]:
    """Agents that follow Settings, or should: for a new or removed Fish Audio key."""
    state = read()
    return config.PROFILES if state["general"] else [p for p in config.PROFILES if p in state["agents"]]


async def adopt_new_agents(bridge) -> None:
    """When the app starts: agents made since the default voice was chosen get it too. Known ones are left alone."""
    state = read()
    new = [p for p in config.AGENT_PROFILES if p not in state["agents"]] if state["general"] else []
    if new:
        await apply(bridge, new)


async def _main(argv: list[str]) -> int:
    if argv and argv[0] not in ("apply", "restore"):
        print("Usage: ./ham voice [apply [agent...] | restore]", file=sys.stderr)
        return 2
    unknown = [p for p in argv[1:] if p not in config.PROFILES]
    if unknown:
        print("Unknown agent: " + ", ".join(unknown), file=sys.stderr)
        return 2
    bridge, problem = GatewayBridge(), ""
    try:
        if argv[:1] == ["restore"]:
            await restore(bridge)
        elif argv:
            problem = await apply(bridge, argv[1:] or config.PROFILES, general=not argv[1:])
    except GatewayError as exc:
        problem = f"Hermes did not accept that: {exc.message}"
    finally:
        await bridge.http().close()
    for p in config.PROFILES:
        print(f"{p}: " + ("the voice from Settings" if active(p) else f"set in Hermes ({_tts(p).get('provider') or 'edge'})"))
    if problem:
        print(problem, file=sys.stderr)
    return 1 if problem else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(_main(sys.argv[1:])))
