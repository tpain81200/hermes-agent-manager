"""Web voice notes.

Hermes has no supported way to submit audio into a messaging session (prompt.submit admits image MIME types
only, and auto-TTS keys off the chat adapters' VOICE message type). Hermes Agent Manager therefore uses the same
supported path as Hermes' own Desktop/Webapp voice mode:

  1. STT:  POST /api/audio/transcribe?profile=<p>   (gateway dashboard REST; the profile's own STT config,
           i.e. the same local faster-whisper used for voice notes in chat apps)
  2. turn: prompt.submit {..., text: '"<transcript>"…', voice_turn: true}   into the same session
  3. TTS:  POST /api/audio/speak?profile=<p>: Hermes' own voice (Fish Audio, local Piper when it fails)

The recorded clip and the synthesized reply are kept here (data/voice/), indexed per session so
the history can show players and transcripts. Files are served only through /api/voice/<id>.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import threading
import time
import uuid
from pathlib import Path

from . import config

VOICE_DIR = config.DATA_DIR / "voice"
INDEX = VOICE_DIR / "index.jsonl"
VOICE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
EXT = {"audio/webm": ".webm", "audio/ogg": ".ogg", "audio/mp4": ".m4a", "audio/mpeg": ".mp3", "audio/wav": ".wav",
       "audio/x-wav": ".wav", "audio/aac": ".aac", "audio/flac": ".flac"}
MIME_BY_EXT = {v: k for k, v in EXT.items()} | {".m4a": "audio/mp4", ".opus": "audio/ogg"}
MAX_BYTES = 20 * 1024 * 1024
_lock = threading.Lock()

VOICE_MARKER = "[Voice note sent from the web app]"


def norm_mime(mime: str) -> str:
    return (mime or "").split(";", 1)[0].strip().lower()


def text_key(text: str) -> str:
    return hashlib.sha256(" ".join((text or "").split())[:400].encode()).hexdigest()[:24]


def voice_text(transcript: str) -> str:
    """The user text submitted for a web voice note, shaped like Hermes' own note for received audio
    ('"<transcript>"\\n[User sent audio: …]'), without a path the agent could not read."""
    return f'"{transcript.strip()}"\n{VOICE_MARKER}'


def save(kind: str, profile: str, session_id: str, data: bytes, mime: str, *, text: str, transcript: str = "",
         admission_id: str | None = None, duration: float | None = None) -> dict:
    mime = norm_mime(mime)
    ext = EXT.get(mime)
    if ext is None or not data or len(data) > MAX_BYTES:
        raise ValueError("unsupported or empty audio")
    vid = uuid.uuid4().hex
    VOICE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = VOICE_DIR / f"{vid}{ext}"
    with open(path, "xb") as fh:
        fh.write(data)
    path.chmod(0o600)
    entry = {"id": vid, "kind": kind, "profile": profile, "session_id": session_id, "mime": mime, "ext": ext,
             "bytes": len(data), "at": time.time(), "text_key": text_key(text), "transcript": transcript[:8000],
             "admission_id": admission_id, "duration": duration}
    with _lock:
        with INDEX.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
        INDEX.chmod(0o600)
    return entry


def update(vid: str, **fields) -> None:
    """Append a patch record (the index is append-only; later records win)."""
    with _lock:
        with INDEX.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"id": vid, "patch": fields}) + "\n")


def entries(profile: str, session_id: str | None = None) -> list[dict]:
    try:
        lines = INDEX.read_text("utf-8").splitlines()
    except OSError:
        return []
    by_id: dict[str, dict] = {}
    for line in lines:
        try:
            e = json.loads(line)
        except ValueError:
            continue
        if "patch" in e:
            if e.get("id") in by_id and isinstance(e["patch"], dict):
                by_id[e["id"]].update(e["patch"])
            continue
        by_id[e.get("id")] = e
    out = [e for e in by_id.values() if e.get("profile") == profile and (session_id is None or e.get("session_id") == session_id)]
    return sorted(out, key=lambda e: e.get("at") or 0)


def file_for(vid: str) -> tuple[Path, str] | None:
    if not VOICE_ID_RE.match(vid or ""):
        return None
    for ext, mime in MIME_BY_EXT.items():
        p = VOICE_DIR / f"{vid}{ext}"
        if p.is_file() and not p.is_symlink():
            return p, mime
    return None


def decode_data_url(data_url: str) -> tuple[bytes, str]:
    if not isinstance(data_url, str) or not data_url.startswith("data:") or "," not in data_url:
        raise ValueError("bad data url")
    header, b64 = data_url.split(",", 1)
    return base64.b64decode(b64, validate=True), norm_mime(header[5:].split(";", 1)[0])
