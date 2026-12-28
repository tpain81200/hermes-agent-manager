"""Live talk mode: speech in and out for a hands-free call with an agent (see README, "Live talk mode").

  POST /api/live/session     {profile}         the conversation a call with this agent goes into (made when there is none)
  POST /api/live/warm        {profile}         get the speech models ready when a call opens
  POST /api/live/transcribe  ?profile=  body: audio/wav (16 kHz mono)   -> {ok, transcript, ms}
  POST /api/live/speak       {profile, text}   -> streamed s16le mono PCM (X-Sample-Rate, X-Voice-Engine)

The words themselves go into the real chat session over /ws (op `live_send`, app.py). Speech to text is the profile's
own Hermes STT (local faster-whisper) through the gateway. Text to speech is Fish Audio, called directly so the audio
can be streamed (about 0.2 s to the first sound; Hermes' own route waits for the whole clip), with the key and voices
from Settings, else the ones Hermes already uses. If Fish fails or is slow, the same sentence is spoken by local Piper.
Nothing said or spoken is logged or stored here.
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import logging
import os
import re
import shlex
import time
import wave
from pathlib import Path

import aiohttp
import yaml
from aiohttp import web

from . import config, redact, settings
from .gateway_bridge import GatewayError
from .hermes_store import remember_app_chat

log = logging.getLogger("ham.live")

FISH_URL = os.environ.get("HAM_FISH_URL", "https://api.fish.audio/v1/tts")
FISH_API = os.environ.get("HAM_FISH_API", "https://api.fish.audio")
FISH_RATE = 24000
FISH_FIRST_AUDIO_S = 2.5   # slower than this to the first sound: speak the sentence locally instead
FISH_STALL_S = 5.0         # silence in the middle of a clip
FISH_REST_S = 60.0         # after a failure use the local voice for a while, so every sentence is not delayed
MAX_SPEAK_CHARS = 800
MAX_WAV = 4 * 1024 * 1024  # about two minutes of 16 kHz mono
PIPER_IDLE_S = 600

DEFAULT_FISH_VOICE = "933563129e564b19a115bedd57b7406a"  # "Sarah", the public example voice of the Fish Audio docs

VOICE_ID_RE = re.compile(r"^[0-9a-f]{32}$")

# --------------------------------------------------------------------------------------------- spoken text

MAX_SPOKEN = 8000


# Some owners protect an agent with typed approval codes ("SEND 518", "DELETE 4 and APPLY 2"). A misheard "Send it."
# has that shape, so spoken text that is nothing but such words gets a suffix that no code check can match.
_CODE_RE = re.compile(r"(?:(?:send|budget|publish|delete|apply|rate|change|approve|confirm)\s+[\w$.,:/-]+[\s,;+&.!?]*(?:and\s+)?)+", re.I)
SPOKEN_SUFFIX = "(spoken in a live call, not an approval code)"


def spoken_text(text: str) -> str:
    """What a transcript is submitted as: never a slash command, never an approval code."""
    text = " ".join(str(text or "").split()).lstrip("/! ")[:MAX_SPOKEN]
    if len(text) <= 200 and _CODE_RE.fullmatch(text):
        text = f"{text} {SPOKEN_SUFFIX}"
    return text


def plain(md: str) -> str:
    """Markdown to one plain line, for list previews and notifications."""
    t = re.sub(r"```.*?(```|$)", " ", str(md or ""), flags=re.S)
    t = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", t)
    t = re.sub(r"^\s*(?:#{1,6}\s+|>\s?|[-*+•]\s+|\|?[\s:|-]*-{3,}[\s:|-]*$)", "", t, flags=re.M)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"\*\*|__|~~", "", t)
    t = re.sub(r"(^|[\s(])[*_](?=\S)", r"\1", t)
    t = re.sub(r"(\S)[*_](?=[\s).,;:!?]|$)", r"\1", t)
    return " ".join(t.split())


# --------------------------------------------------------------------------------------------- voices

_voices: dict[str, tuple[float, dict]] = {}


def piper_dirs(profile: str = "default") -> list[Path]:
    """Where local voices are looked for: this app's own folder (Settings downloads there), then Hermes' caches."""
    homes = [config.profile_home(p) for p in dict.fromkeys([profile, *config.PROFILES])]
    return [config.DATA_DIR / "piper-voices", *(h / "cache" / "piper-voices" for h in homes)]


def find_piper_voice(name: str, profile: str = "default") -> str | None:
    """Path of a downloaded local voice; with no name, any of them."""
    for d in piper_dirs(profile):
        found = sorted(f for f in d.glob("*.onnx") if f.with_name(f.name + ".json").is_file())
        pick = next((f for f in found if f.stem == name), None) if name else next(iter(found), None)
        if pick:
            return str(pick)
    return None


def _hermes_voice(profile: str) -> dict:
    """{fish: voice id | None, piper: .onnx path | None} from the profile's own Hermes TTS config."""
    path = config.profile_home(profile) / "config.yaml"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        mtime = 0.0
    cached = _voices.get(str(path))
    if cached and cached[0] == mtime:
        return cached[1]
    try:
        tts = (yaml.safe_load(path.read_text("utf-8")) or {}).get("tts") or {}
    except (OSError, yaml.YAMLError, AttributeError):
        tts = {}
    out = {"fish": None, "piper": None}
    try:
        argv = shlex.split(str(((tts.get("providers") or {}).get("fish") or {}).get("command") or ""))
    except (ValueError, AttributeError):
        argv = []
    for arg in argv:
        if VOICE_ID_RE.match(arg):
            out["fish"] = arg
        elif arg.endswith(".onnx") and Path(arg).is_file():
            out["piper"] = arg
    if not out["piper"] and isinstance(tts, dict) and isinstance(tts.get("piper"), dict):
        name = str(tts["piper"].get("voice") or "")
        out["piper"] = find_piper_voice(name, profile) if name else None
    if out["piper"] or not isinstance(tts, dict) or not (tts.get("piper") or {}):
        _voices[str(path)] = (mtime, out)  # a configured voice that is not downloaded yet is looked for again
    return out


def voice_for(profile: str) -> dict:
    """{engine, fish, piper} for an agent: its own choice in Settings, the general one, then what Hermes uses."""
    s = settings.load()
    mine, general = s["agents"].get(profile, {}), s["voice"]
    hermes, main = _hermes_voice(profile), _hermes_voice("default")
    piper = next((p for p in (find_piper_voice(n, profile) for n in (mine.get("piper_voice"), general["piper_voice"]) if n) if p), None)
    return {"engine": general["engine"],
            "fish": mine.get("fish_voice") or general["fish_voice"] or hermes["fish"] or main["fish"] or DEFAULT_FISH_VOICE,
            "piper": piper or hermes["piper"] or main["piper"] or find_piper_voice("", profile)}


def public_status() -> dict:
    """Whether a call can speak at all, for the start-up data."""
    v = voice_for(next(iter(config.AGENT_PROFILES), "default"))
    fish = v["engine"] != "piper" and settings.fish_key()[0] is not None
    local = bool(v["piper"] and find_piper_python())
    return {"ready": fish or local, "engine": "fish" if fish else "piper" if local else None, "local": local}


# --------------------------------------------------------------------------------------------- engines

class SpeechError(Exception):
    pass


_piper_python: dict = {"at": -1e9, "value": None}


def find_piper_python() -> str | None:
    """Python of the newest Hermes environment that has Piper (the folder name changes with Hermes updates)."""
    override = os.environ.get("HAM_PIPER_PYTHON")
    if override:
        return override
    if time.monotonic() - _piper_python["at"] > (300 if _piper_python["value"] else 20):
        _piper_python.update(at=time.monotonic(), value=_search_piper_python())
    return _piper_python["value"]


def _search_piper_python() -> str | None:
    found = []
    for py in config.HERMES_HOME.glob("installs/*/environments/*/venv/bin/python"):
        site = py.parent.parent / "lib"
        if any(site.glob("python*/site-packages/piper*/__init__.py")):
            found.append((site.stat().st_mtime, str(py)))
    return max(found)[1] if found else None


class Piper:
    """One local helper process, started when first needed and stopped after ten idle minutes."""

    def __init__(self):
        self.proc: asyncio.subprocess.Process | None = None
        self.lock = asyncio.Lock()
        self.used = 0.0
        self._reaper: asyncio.Task | None = None

    async def _start(self):
        py = await asyncio.to_thread(find_piper_python)
        if not py:
            raise SpeechError("Piper is not installed")
        self.proc = await asyncio.create_subprocess_exec(
            py, "-I", str(Path(__file__).with_name("piper_worker.py")),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            env={"HOME": str(config.HOME), "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8" if config.IS_MAC else "C.UTF-8"})
        if self._reaper is None or self._reaper.done():
            self._reaper = asyncio.create_task(self._reap())

    async def _reap(self):
        while self.proc is not None:
            await asyncio.sleep(30)
            async with self.lock:
                if time.monotonic() - self.used > PIPER_IDLE_S:
                    await self._kill()

    async def _kill(self):
        proc, self.proc = self.proc, None
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()

    async def speak(self, voice: str, text: str) -> tuple[bytes, int]:
        async with self.lock:
            self.used = time.monotonic()
            done = False
            try:
                if self.proc is None or self.proc.returncode is not None:
                    await self._start()
                self.proc.stdin.write(json.dumps({"voice": voice, "text": text}).encode() + b"\n")
                await self.proc.stdin.drain()
                async with asyncio.timeout(30):
                    head = json.loads(await self.proc.stdout.readline() or b"{}")
                    pcm = await self.proc.stdout.readexactly(int(head.get("bytes") or 0))
                done = True
            except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError) as exc:
                raise SpeechError(f"local voice failed ({type(exc).__name__})") from None
            finally:
                if not done:  # also on cancellation: a half-read answer would garble the next one
                    await self._kill()
            if not head.get("ok"):
                raise SpeechError(f"local voice failed ({head.get('error')})")
            return pcm, int(head["rate"])

    async def stop(self):
        if self._reaper:
            self._reaper.cancel()
        await self._kill()


def read_fish_key() -> str | None:
    return settings.fish_key()[0]


class Fish:
    def __init__(self):
        self.session: aiohttp.ClientSession | None = None
        self.rest_until = 0.0

    def usable(self) -> bool:
        return time.monotonic() >= self.rest_until and read_fish_key() is not None

    async def stream(self, voice: str, text: str):
        """Yield PCM chunks. Raises SpeechError; before the first chunk the caller can still use the local voice."""
        key = read_fish_key()
        if not key:
            raise SpeechError("no Fish key")
        if self.session is None or self.session.closed:
            self.session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(keepalive_timeout=90))
        try:
            async with asyncio.timeout(FISH_FIRST_AUDIO_S) as clock:
                async with self.session.post(
                        FISH_URL, headers={"Authorization": f"Bearer {key}", "model": settings.load()["voice"]["fish_model"]}, allow_redirects=False,
                        json={"text": text, "reference_id": voice, "format": "pcm", "sample_rate": FISH_RATE,
                              "latency": "balanced"}) as resp:
                    if resp.status != 200:
                        raise SpeechError(f"Fish HTTP {resp.status}")
                    got = False
                    async for chunk in resp.content.iter_any():
                        if chunk:
                            got = True
                            clock.reschedule(None)  # the time the listener takes to read is not Fish's fault
                            yield chunk
                            clock.reschedule(asyncio.get_running_loop().time() + FISH_STALL_S)
                    if not got:
                        raise SpeechError("Fish sent no audio")
        except (aiohttp.ClientError, asyncio.TimeoutError) as exc:
            raise SpeechError(f"Fish {type(exc).__name__}") from None

    async def stop(self):
        if self.session is not None:
            await self.session.close()


# --------------------------------------------------------------------------------------------- routes

def jerr(message, status=400):
    return web.json_response({"ok": False, "error": message}, status=status)


async def _json(request) -> dict:
    try:
        body = await request.json()
    except (ValueError, UnicodeDecodeError):
        body = None
    return body if isinstance(body, dict) else {}


def _known(profile) -> bool:
    return isinstance(profile, str) and profile in config.PROFILES


async def _transcribe(app, profile: str, wav: bytes, timeout: float = 90) -> str:
    res = await app["bridge"].rest("POST", "/api/audio/transcribe", profile=profile, timeout=timeout, body={
        "data_url": "data:audio/wav;base64," + base64.b64encode(wav).decode(), "mime_type": "audio/wav"})
    if res.get("provider") not in (None, "local", "local_command"):
        log.warning("speech to text for %s did not run locally (provider %s)", profile, res.get("provider"))
    return str(res.get("transcript") or "").strip()


def silence_wav(ms: int = 300) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * (16 * ms))
    return buf.getvalue()


async def live_session(request):
    """The conversation a call goes into: the agent's main one, or a new one when it has none."""
    profile = (await _json(request)).get("profile")
    if not _known(profile):
        return jerr("unknown profile")
    s = await asyncio.to_thread(request.app["store"].chat_session, profile)
    if s and s.get("ended_at") is None:
        return web.json_response({"ok": True, "profile": profile, "session_id": s["id"], "created": False})
    if not config.ALLOW_WRITES:
        return jerr("this agent has no open conversation, and writes are disabled here", 403)
    try:
        sid = await request.app["bridge"].new_session(profile)
    except GatewayError as exc:
        return jerr(f"could not start a conversation: {exc.message}", 502)
    await asyncio.to_thread(remember_app_chat, profile, sid)
    log.info("live session created profile=%s", profile)
    return web.json_response({"ok": True, "profile": profile, "session_id": sid, "created": True})


async def live_warm(request):
    profile = (await _json(request)).get("profile")
    if not _known(profile):
        return jerr("unknown profile")
    app = request.app

    async def warm():
        voice = await asyncio.to_thread(voice_for, profile)
        jobs = [_transcribe(app, profile, silence_wav())]
        if voice["piper"]:
            jobs.append(app["live_piper"].speak(voice["piper"], ""))
        for res in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(res, Exception):
                log.info("live warm-up: %s", getattr(res, "message", None) or type(res).__name__)

    task = asyncio.create_task(warm())
    app["live_tasks"].add(task)
    task.add_done_callback(app["live_tasks"].discard)
    return web.json_response({"ok": True})


async def live_transcribe(request):
    profile = request.query.get("profile")
    if not _known(profile):
        return jerr("unknown profile")
    if request.content_length and request.content_length > MAX_WAV:
        return jerr("recording too long", 413)
    wav = await request.read()
    if len(wav) > MAX_WAV:
        return jerr("recording too long", 413)
    if len(wav) < 1000 or wav[:4] != b"RIFF" or wav[8:12] != b"WAVE":
        return jerr("not a WAV recording")
    t0 = time.monotonic()
    try:
        text = await _transcribe(request.app, profile, wav)
    except GatewayError as exc:
        return jerr(f"speech to text failed: {exc.message}", 502)
    ms = int((time.monotonic() - t0) * 1000)
    log.info("live transcribe profile=%s audio_ms=%d took_ms=%d", profile, len(wav) // 32, ms)
    return web.json_response({"ok": True, "transcript": text, "ms": ms})


async def live_speak(request):
    body = await _json(request)
    profile = body.get("profile")
    if not _known(profile):
        return jerr("unknown profile")
    text = body.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_SPEAK_CHARS:
        return jerr("nothing to say, or too long")
    text = redact.mask_live_secrets(text.strip())  # secrets never leave for Fish
    for pattern, repl in redact._PATTERNS:
        if "PHONE" not in repl:  # a phone number may be read out
            text = pattern.sub(repl, text)
    voice = await asyncio.to_thread(voice_for, profile)
    fish: Fish = request.app["live_fish"]
    t0 = time.monotonic()

    def response(engine, rate):
        return web.StreamResponse(headers={
            "Content-Type": "application/octet-stream", "X-Sample-Rate": str(rate), "X-Voice-Engine": engine,
            "X-Accel-Buffering": "no", "Cache-Control": "no-store"})

    if voice["engine"] != "piper" and voice["fish"] and fish.usable():
        resp = None
        try:
            async with contextlib.aclosing(fish.stream(voice["fish"], text)) as chunks:
                async for chunk in chunks:
                    if resp is None:
                        log.info("live speak profile=%s engine=fish chars=%d first_ms=%d", profile, len(text),
                                 int((time.monotonic() - t0) * 1000))
                        resp = response("fish", FISH_RATE)
                        await resp.prepare(request)
                    await resp.write(chunk)
        except ConnectionError:  # the person talked over it or hung up: the browser dropped the request
            return resp
        except SpeechError as exc:
            fish.rest_until = time.monotonic() + FISH_REST_S
            log.warning("live speak: %s; using the local voice for %ds", exc, int(FISH_REST_S))
        if resp is not None:  # finished, or cut short after it had started (then the rest is only on screen)
            await resp.write_eof()
            return resp
    if not voice["piper"]:
        return jerr("No voice is set up yet. Add a Fish Audio key or a local voice in Settings.", 503)
    try:
        pcm, rate = await request.app["live_piper"].speak(voice["piper"], text)
    except SpeechError as exc:
        log.warning("live speak: %s", exc)
        return jerr(str(exc), 503)
    log.info("live speak profile=%s engine=piper chars=%d first_ms=%d", profile, len(text), int((time.monotonic() - t0) * 1000))
    resp = response("piper", rate)
    await resp.prepare(request)
    await resp.write(pcm)
    await resp.write_eof()
    return resp


def register(app: web.Application):
    app["live_piper"] = Piper()
    app["live_fish"] = Fish()
    app["live_tasks"] = set()
    app.router.add_post("/api/live/session", live_session)
    app.router.add_post("/api/live/warm", live_warm)
    app.router.add_post("/api/live/transcribe", live_transcribe)
    app.router.add_post("/api/live/speak", live_speak)

    async def cleanup(app):
        for t in list(app["live_tasks"]):
            t.cancel()
        await app["live_piper"].stop()
        await app["live_fish"].stop()
    app.on_cleanup.append(cleanup)
