"""Speaks one text for Hermes: Fish Audio, with local Piper as backup, in the voice chosen in Settings for that agent.

Hermes starts it through tools/ham-tts as the command provider `ham` (set up by server/hermes_voice.py):
    ham-tts --data <app data> --hermes <Hermes home> --profile <agent> <text file> <audio file>
The voice is looked up at that moment, so a new choice counts from the next voice note on. Standard library only.
The Fish Audio key is read from its private file: it is never an argument and never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import wave
from pathlib import Path

FISH_TIMEOUT_S = 60
PIPER_TIMEOUT_S = 100  # Hermes gives up after 120 s without a sign of life


def find_piper_python(hermes_home: Path) -> str | None:
    """Python of the newest Hermes environment that has Piper (the folder name changes with Hermes updates)."""
    found = []
    for py in hermes_home.glob("installs/*/environments/*/venv/bin/python"):
        site = py.parent.parent / "lib"
        if any(site.glob("python*/site-packages/piper*/__init__.py")):
            found.append((site.stat().st_mtime, str(py)))
    return max(found)[1] if found else None


def find_ffmpeg(hermes_home: Path) -> str:
    own = sorted(p for p in hermes_home.glob("tools/ffmpeg-*/**/ffmpeg") if p.is_file() and os.access(p, os.X_OK))
    found = shutil.which("ffmpeg") or (str(own[-1]) if own else None) \
        or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg") if os.access(p, os.X_OK)), None)
    if not found:
        raise RuntimeError("ffmpeg was not found")
    return found


def convert(src: Path, dest: Path, hermes_home: Path) -> None:
    subprocess.run([find_ffmpeg(hermes_home), "-y", "-loglevel", "error", "-i", str(src), str(dest)],
                   check=True, capture_output=True, stdin=subprocess.DEVNULL, timeout=60)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # the key goes to Fish Audio and nowhere else


def fish(text: str, voice: dict, key: str, dest: Path) -> None:
    req = urllib.request.Request(
        os.environ.get("HAM_FISH_URL", "https://api.fish.audio/v1/tts"),
        data=json.dumps({"text": text, "reference_id": voice["fish"], "format": "mp3"}).encode(),
        headers={"Authorization": f"Bearer {key}", "model": voice["model"], "Content-Type": "application/json"})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=FISH_TIMEOUT_S) as r:
        data = r.read()
    if len(data) < 500:
        raise RuntimeError("no sound")
    dest.write_bytes(data)


def piper(text: str, model: str, python: str, dest: Path) -> None:
    ask = json.dumps({"voice": model, "text": " ".join(text.split())}).encode() + b"\n"
    r = subprocess.run([python, "-I", str(Path(__file__).with_name("piper_worker.py"))], input=ask, stdout=subprocess.PIPE,
                       stderr=subprocess.DEVNULL, timeout=PIPER_TIMEOUT_S, check=True)
    line, _, pcm = r.stdout.partition(b"\n")
    head = json.loads(line)
    if not head.get("ok") or not pcm:
        raise RuntimeError(f"local voice failed ({head.get('error')})")
    with wave.open(str(dest), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(head["rate"]))
        w.writeframes(pcm)


def why(exc: Exception) -> str:
    """Short, and without any request data."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    return str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="ham-tts")
    for name in ("--data", "--hermes", "--profile"):
        ap.add_argument(name, required=True)
    ap.add_argument("text")
    ap.add_argument("audio")
    a = ap.parse_args(argv)
    os.environ.update(HAM_DATA_DIR=a.data, HAM_HERMES_HOME=a.hermes)  # before server.config is loaded
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from server import settings

    text, out, home = Path(a.text).read_text("utf-8").strip(), Path(a.audio), Path(a.hermes)
    voice = json.loads((Path(a.data) / "hermes_voice.json").read_text("utf-8"))["agents"][a.profile]
    key = settings.fish_key()[0]
    with tempfile.TemporaryDirectory() as tmp:
        if voice["engine"] != "piper" and voice["fish"] and key:
            try:
                clip = Path(tmp) / "a.mp3"
                fish(text, voice, key, clip)
                if out.suffix.lower() == ".mp3":
                    shutil.copyfile(clip, out)
                else:
                    convert(clip, out, home)
                print("ham-tts: spoken by Fish Audio", file=sys.stderr)
                return 0
            except Exception as exc:  # noqa: BLE001 - whatever it is, the local voice is next
                print(f"ham-tts: Fish Audio failed ({why(exc)}); using the local voice", file=sys.stderr, flush=True)
        python = os.environ.get("HAM_PIPER_PYTHON") or find_piper_python(home)
        if not voice["piper"] or not python:
            print("ham-tts: there is no local voice", file=sys.stderr)
            return 1
        try:
            clip = Path(tmp) / "a.wav"
            piper(text, voice["piper"], python, clip)
            convert(clip, out, home)
        except Exception as exc:  # noqa: BLE001
            print(f"ham-tts: {why(exc)}", file=sys.stderr)
            return 1
    print("ham-tts: spoken by the local voice", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
