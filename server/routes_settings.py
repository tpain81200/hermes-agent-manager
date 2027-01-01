"""The Settings page and its helpers (docs/API.md, section 7). Keys go in and never come out."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
from pathlib import Path

import aiohttp
from aiohttp import web

from . import config, hermes_voice, live, platforms, settings, style
from .followup import apns
from .gateway_bridge import GatewayError
from .manage import load_config
from .servers import HEADER

log = logging.getLogger("ham.settings")

STT_MODELS = ("tiny", "base", "small", "medium", "large-v3", "turbo")
PIPER_BASE = os.environ.get("HAM_PIPER_VOICES_URL", "https://huggingface.co/rhasspy/piper-voices/resolve/main")
PIPER_CATALOG = {
    "en_US-amy-medium": "English (US), Amy", "en_US-ryan-high": "English (US), Ryan, high quality",
    "en_US-lessac-medium": "English (US), Lessac", "en_US-joe-medium": "English (US), Joe",
    "en_GB-alan-medium": "English (UK), Alan", "en_GB-jenny_dioco-medium": "English (UK), Jenny",
    "de_DE-thorsten-medium": "German, Thorsten", "fr_FR-siwis-medium": "French, Siwis", "es_ES-davefx-medium": "Spanish, Dave",
    "it_IT-paola-medium": "Italian, Paola", "nl_NL-mls-medium": "Dutch", "pt_BR-faber-medium": "Portuguese (Brazil), Faber",
}
MAX_VOICE_FILE = 200 * 1024 * 1024
MAX_PUSH_KEY = 16 * 1024  # the whole request; a key file has less than 1 KB


def jerr(message, status=400):
    return web.json_response({"ok": False, "error": message}, status=status)


async def _body(request) -> dict:
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = None
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(text=json.dumps({"error": "JSON object expected"}), content_type="application/json")
    return body


def _writable(fn):
    async def wrapper(request):
        if not config.ALLOW_WRITES:
            return jerr("changes are disabled on this deployment", 403)
        try:
            return await fn(request)
        except settings.SettingsError as exc:
            return jerr(str(exc))
        except GatewayError as exc:
            return jerr(f"Hermes did not accept that: {exc.message}", 502)
    return wrapper


def stt_model(profile: str) -> dict:
    stt = load_config(profile).get("stt")
    stt = stt if isinstance(stt, dict) else {}
    local = stt.get("local") if isinstance(stt.get("local"), dict) else {}
    return {"provider": str(stt.get("provider") or "auto"), "model": str(local.get("model") or "base")}


def installed_piper_voices() -> list[str]:
    return sorted({f.stem for d in live.piper_dirs() for f in d.glob("*.onnx") if f.with_name(f.name + ".json").is_file()})


def chat_apps() -> dict[str, str]:
    """Chat apps that Hermes already has conversations or a connection with, for the choice of the main one."""
    from .manage import config_summary
    found = {p for prof in config.PROFILES for p in config_summary(prof)["platforms"]}
    return {p: platforms.label(p) for p in sorted(found) if platforms.is_chat(p)}


def view(store) -> dict:
    s = settings.load()
    agents = {}
    apps = chat_apps()
    for p in config.PROFILES:
        a = s["agents"].get(p, {})
        chats = []
        for r in store.chat_routes(p)[:20]:
            row = store.session(p, r["session_id"]) or {}
            apps.setdefault(r["platform"], platforms.label(r["platform"]))
            chats.append({"key": r["session_key"], "platform": r["platform"],
                          "title": row.get("title") or row.get("display_name") or f"{platforms.label(r['platform'])} chat"})
        agents[p] = {"label": config.PROFILE_LABELS[p], "custom_label": a.get("label", ""), "hidden": bool(a.get("hidden")),
                     "fish_voice": a.get("fish_voice", ""), "piper_voice": a.get("piper_voice", ""), "chat": a.get("chat") or "auto",
                     "everywhere": hermes_voice.active(p), "chats": chats, "stt_model": stt_model(p)["model"], "speaking": style.read(load_config(p))}
    key, source = settings.fish_key()
    installed = installed_piper_voices()
    main = stt_model(next(iter(config.PROFILES)))
    return {
        "name": s["name"], "archive_helpers": s["archive_helpers"], "update_check": s["update_check"], "timezone": s["timezone"], "active_timezone": config.TIMEZONE, "platform": s["platform"],
        "public_hosts": s["public_hosts"], "active_hosts": sorted(config.public_hosts()), "order": list(agents), "agents": agents,
        "voice": {**s["voice"], "fish_key": {"set": key is not None, "source": source},
                  "piper": {"installed": live.find_piper_python() is not None, "voices": installed}},
        "apple_push": apns.status() if apns else {"set": False, "app": ""},
        "stt": {"provider": main["provider"], "model": main["model"], "models": list(STT_MODELS)},
        "options": {"engines": list(settings.ENGINES), "fish_models": list(settings.FISH_MODELS),
                    "piper_voices": [{"id": i, "label": PIPER_CATALOG.get(i, i), "installed": i in installed}
                                     for i in dict.fromkeys([*installed, *PIPER_CATALOG])],
                    "platforms": dict(sorted(apps.items())),
                    "styles": [{"id": k, "label": v[0]} for k, v in style.STYLES.items()] + [{"id": "custom", "label": "Custom"}]},
    }


async def _answer(request, changed=True):
    if changed:
        await request.app["broadcast"](request.app, {"type": "settings"})
    out = await asyncio.to_thread(view, request.app["store"])
    out.setdefault("voice", {})["problem"] = request.app["voice_problem"]["text"]
    return web.json_response(out)


async def _follow(request, profiles, general=False):
    if profiles:
        request.app["voice_problem"]["text"] = await hermes_voice.apply(request.app["bridge"], profiles, general)


async def get_settings(request):
    return await _answer(request, changed=False)


@_writable
async def post_settings(request):
    body = await _body(request)
    old = settings.load()
    new = await asyncio.to_thread(settings.save, body)
    await _follow(request, *hermes_voice.touched(old, new))
    log.info("settings changed: %s", ", ".join(sorted(body)))
    return await _answer(request)


@_writable
async def fish_key(request):
    body = await _body(request)
    key = body.pop("key", None)
    await asyncio.to_thread(settings.set_fish_key, key)
    if key:
        from . import redact
        redact.register_secret(key.strip())  # masked in anything shown or logged, should it ever turn up
    request.app["live_fish"].rest_until = 0.0
    log.info("Fish Audio key %s", "stored" if key else "removed")
    await _follow(request, hermes_voice.followers())
    return await _answer(request)


def _fish_problem(status: int) -> str:
    return {401: "Fish Audio did not accept this key.", 402: "The Fish Audio account has no credit for this model. Try a free model.",
            403: "Fish Audio did not accept this key.", 404: "Fish Audio does not know this voice or model.",
            400: "Fish Audio does not know this voice or model.", 429: "Fish Audio says: too many requests. Try again in a minute.",
            }.get(status, f"Fish Audio answered with an error ({status}).")


async def _fish(request, method, url, **kw):
    fish = request.app["live_fish"]
    if fish.session is None or fish.session.closed:
        fish.session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(keepalive_timeout=90))
    key = settings.fish_key()[0]
    headers = {"Authorization": f"Bearer {key}", **kw.pop("headers", {})}
    return fish.session.request(method, url, headers=headers, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=30), **kw)


async def fish_test(request):
    """One very short clip with the stored key, voice and model: proves all three at once."""
    if settings.fish_key()[0] is None:
        return web.json_response({"ok": False, "error": "No Fish Audio key is stored yet."})
    profile = next(iter(config.AGENT_PROFILES), "default")
    voice = await asyncio.to_thread(live.voice_for, profile)
    t0 = time.monotonic()
    try:
        async with await _fish(request, "POST", live.FISH_URL, headers={"model": settings.load()["voice"]["fish_model"]},
                               json={"text": "Ready.", "reference_id": voice["fish"], "format": "pcm",
                                     "sample_rate": live.FISH_RATE, "latency": "balanced"}) as resp:
            if resp.status != 200:
                return web.json_response({"ok": False, "error": _fish_problem(resp.status)})
            size = 0
            async for chunk in resp.content.iter_any():
                size += len(chunk)
    except (aiohttp.ClientError, asyncio.TimeoutError):
        return web.json_response({"ok": False, "error": "Could not reach Fish Audio. Check the internet connection."})
    if not size:
        return web.json_response({"ok": False, "error": "Fish Audio sent no sound."})
    request.app["live_fish"].rest_until = 0.0
    return web.json_response({"ok": True, "ms": int((time.monotonic() - t0) * 1000)})


async def fish_voices(request):
    if settings.fish_key()[0] is None:
        return jerr("Store a Fish Audio key first.", 409)
    mine = request.query.get("mine") == "1"
    params = {"page_size": "30", **({"self": "true"} if mine else {"sort_by": "score"})}
    q = request.query.get("q", "").strip()[:80]
    if q:
        params["title"] = q
    try:
        async with await _fish(request, "GET", f"{live.FISH_API}/model", params=params) as resp:
            if resp.status != 200:
                return jerr(_fish_problem(resp.status), 502)
            data = await resp.json(content_type=None)
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
        return jerr("Could not reach Fish Audio.", 502)
    items = data.get("items") if isinstance(data, dict) else None
    return web.json_response({"voices": [
        {"id": v["_id"], "title": str(v.get("title") or "Untitled")[:120], "mine": mine,
         "languages": [str(x)[:8] for x in (v.get("languages") or [])][:6] if isinstance(v.get("languages"), list) else []}
        for v in items or [] if isinstance(v, dict) and settings.FISH_VOICE_RE.match(str(v.get("_id")))]})


async def _download(session, url: str, dest: Path) -> None:
    fd, tmp = tempfile.mkstemp(dir=dest.parent, suffix=".part")
    try:
        with os.fdopen(fd, "wb") as f:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=900, sock_read=60)) as resp:
                if resp.status != 200:
                    raise settings.SettingsError(f"The voice could not be downloaded ({resp.status}).")
                size = 0
                async for chunk in resp.content.iter_chunked(1 << 18):
                    size += len(chunk)
                    if size > MAX_VOICE_FILE:
                        raise settings.SettingsError("The voice file is too large.")
                    f.write(chunk)
        os.replace(tmp, dest)
    finally:
        Path(tmp).unlink(missing_ok=True)


@_writable
async def piper_voice(request):
    name = (await _body(request)).get("id")
    if name not in PIPER_CATALOG and not settings.PIPER_VOICE_RE.match(str(name)):
        return jerr("unknown voice")
    if await asyncio.to_thread(live.find_piper_voice, name) is None:
        lang, speaker, quality = re.match(r"^([a-z]+_[A-Z]+)-(.+)-([a-z_]+)$", name).groups()
        url = f"{PIPER_BASE}/{lang.split('_')[0]}/{lang}/{speaker}/{quality}/{name}.onnx"
        folder = config.DATA_DIR / "piper-voices"
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = request.app["voice_download"]
        if lock.locked():
            return jerr("Another voice is still downloading.", 409)
        async with lock:
            try:
                async with aiohttp.ClientSession() as session:
                    await _download(session, url, folder / f"{name}.onnx")
                    await _download(session, url + ".json", folder / f"{name}.onnx.json")  # last: it marks the voice complete
            except (aiohttp.ClientError, asyncio.TimeoutError):
                return jerr("The voice could not be downloaded. Check the internet connection.", 502)
        log.info("local voice downloaded: %s", name)
    return await _answer(request)


@_writable
async def voice_everywhere(request):
    """For a voice chosen before the app could give it to Hermes: use it there now, without choosing it again."""
    await _follow(request, config.PROFILES, True)
    return await _answer(request)


@_writable
async def stt(request):
    """The speech-to-text model lives in Hermes' own config, so voice notes in chat apps use it too."""
    body = await _body(request)
    model, profile = body.get("model"), body.get("profile")
    if model not in STT_MODELS:
        return jerr("unknown speech-to-text model")
    if profile is not None and profile not in config.PROFILES:
        return jerr("unknown profile")
    for p in [profile] if profile else config.PROFILES:
        await request.app["bridge"].rest("PUT", "/api/config", profile=p, timeout=30, body={
            "config": {"stt": {"enabled": True, "provider": "local", "local": {"model": model}}}, "profile": p})
    log.info("speech-to-text model set to %s for %s", model, profile or "all agents")
    return await _answer(request)


@_writable
async def speaking(request):
    """How one agent talks aloud. Kept in Hermes' own config, where it only touches spoken turns (server/style.py)."""
    body = await _body(request)
    profile = body.get("profile")
    if profile not in config.PROFILES:
        return jerr("unknown profile")
    try:
        text = style.text_for(body.get("style"), body.get("custom"))
    except ValueError as exc:
        return jerr(str(exc))
    await request.app["bridge"].rest("PUT", "/api/config", profile=profile, timeout=30,
                                     body={"config": {"voice": {"instructions": text}}, "profile": profile})
    log.info("speaking style of %s: %s", profile, body.get("style"))
    return await _answer(request)


@_writable
async def apple_push(request):
    """The key for notifications on iPhones (server/apns.py): {"file": its text, and for Apple's own .p8 "key_id", "team_id", "app"}."""
    if HEADER in request.headers:  # another server passes requests on for agents only
        return jerr("only for the owner", 403)
    try:
        if (request.content_length or 0) > MAX_PUSH_KEY:
            raise web.HTTPRequestEntityTooLarge(max_size=MAX_PUSH_KEY, actual_size=request.content_length)
        body = await _body(request.clone(client_max_size=MAX_PUSH_KEY))
    except web.HTTPRequestEntityTooLarge:
        return jerr("This file is too large for a key file.", 413)
    given = [body.get(k, "") for k in ("file", "key_id", "team_id", "app")]
    if not all(isinstance(v, str) for v in given) or not given[0].strip():
        return jerr("Choose the key file first.")
    if not apns:
        return jerr("A Python package for Apple push is missing on the server: run ./install.sh there.", 409)
    try:
        await asyncio.to_thread(lambda: apns.store(apns.read_file(*given)))
    except ValueError as exc:
        return jerr(f"{str(exc)[0].upper()}{str(exc)[1:]}.")
    log.info("Apple push key stored")
    return await _answer(request)


@_writable
async def apple_push_remove(request):
    if HEADER in request.headers:
        return jerr("only for the owner", 403)
    await _body(request)
    if apns:
        await asyncio.to_thread(apns.remove_key)
    log.info("Apple push key removed")
    return await _answer(request)


def register(app: web.Application) -> None:
    app["voice_download"] = asyncio.Lock()
    app["voice_problem"] = {"text": ""}
    r = app.router
    r.add_get("/api/settings", get_settings)
    r.add_post("/api/settings", post_settings)
    r.add_post("/api/settings/fish-key", fish_key)
    r.add_post("/api/settings/fish-test", fish_test)
    r.add_get("/api/settings/fish-voices", fish_voices)
    r.add_post("/api/settings/piper-voice", piper_voice)
    r.add_post("/api/settings/voice-everywhere", voice_everywhere)
    r.add_post("/api/settings/stt", stt)
    r.add_post("/api/settings/speaking", speaking)
    r.add_post("/api/settings/apple-push", apple_push)
    r.add_post("/api/settings/apple-push/remove", apple_push_remove)
