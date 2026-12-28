"""Local text-to-speech helper process for Live mode (Piper).

Started on demand by server/live.py with the Python of Hermes' own environment (the one that has piper installed);
Hermes Agent Manager's venv stays small. It talks only over its stdin/stdout pipes (no port) and exits when stdin closes.

  stdin   one JSON line per request:  {"voice": "/abs/path/voice.onnx", "text": "..."}   (empty text = just load)
  stdout  one JSON line per answer:   {"ok": true, "rate": 22050, "bytes": N}\n  + N bytes of s16le mono PCM
"""
import json
import os
import sys
import warnings

warnings.filterwarnings("ignore")


def main():
    out = os.fdopen(os.dup(1), "wb")
    os.dup2(2, 1)  # anything a library prints must not corrupt the pipe
    try:
        from piper_tts import PiperVoice
    except ImportError:
        from piper import PiperVoice
    voices = {}
    for line in sys.stdin.buffer:
        try:
            req = json.loads(line)
            path = req["voice"]
            if path not in voices:
                voices[path] = PiperVoice.load(path)
            voice, pcm, rate = voices[path], b"", 22050
            if req.get("text"):
                parts = []
                for chunk in voice.synthesize(req["text"]):
                    parts.append(chunk.audio_int16_bytes)
                    rate = chunk.sample_rate
                pcm = b"".join(parts)
            head = {"ok": True, "rate": rate, "bytes": len(pcm)}
        except Exception as exc:  # noqa: BLE001 - reported to the parent, the worker stays up
            pcm, head = b"", {"ok": False, "error": type(exc).__name__, "bytes": 0}
        out.write(json.dumps(head).encode() + b"\n" + pcm)
        out.flush()


if __name__ == "__main__":
    main()
