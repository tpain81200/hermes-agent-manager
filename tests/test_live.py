"""Live talk mode, server side (server/live.py, the `live_send` op). Offline: a scripted gateway, a fake Fish server
and a fake Piper worker; nothing reaches an agent, Slack or the internet.

Covers: request checks (Origin, header, profile, size), transcription, Fish streaming, the local fallback (HTTP error,
too slow, no key) and its rest period, nothing said or spoken in the log, spoken words can never be
a slash command, live_send goes into the running work or starts a spoken turn, and is refused while a card is open.
"""
import asyncio
import logging
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import live, security  # noqa: E402
from server.gateway_bridge import GatewayBridge, GatewayError, Watch  # noqa: E402

WORKER = '''import json, sys
for line in sys.stdin:
    r = json.loads(line)
    if r["text"] == "crash": sys.exit(3)
    pcm = b"\\1\\0" * (10 if r["text"] else 0)
    sys.stdout.buffer.write(json.dumps({"ok": True, "rate": 22050, "bytes": len(pcm)}).encode() + b"\\n" + pcm); sys.stdout.flush()
'''
VOICE = {"engine": "auto", "fish": "a" * 32, "piper": "/voice.onnx"}


class Bridge(GatewayBridge):
    def __init__(self, transcript="hello there", running=False, prompts=None, replies=None):
        super().__init__()
        self.transcript, self.calls, self.rests = transcript, [], []
        self.replies = replies or {"prompt.submit": {"admission_id": "adm", "status": "accepted"}, "session.steer": {"status": "queued"}}
        w = Watch("default", "sess")
        w.session_id, w.subscription_id, w.execution_generation, w.running = "root", "sub", 7, running
        w.prompts = prompts or []
        self.watches[("default", "sess")] = w

    async def call(self, method, params, timeout=30):
        self.calls.append((method, params))
        r = self.replies[method]
        if isinstance(r, Exception):
            raise r
        return r

    async def rest(self, method, path, **kw):
        self.rests.append((path, kw))
        if isinstance(self.transcript, Exception):
            raise self.transcript
        return {"ok": True, "transcript": self.transcript, "provider": "local"}


class TestRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        d = Path(self.tmp.name)
        self.key = d / "secrets" / "fish_api_key"
        self.key.parent.mkdir()
        self.key.write_text("test-key\n")
        (d / "worker.py").write_text(WORKER)
        self.fish_mode, self.fish_seen = "ok", []
        fish = web.Application()
        fish.router.add_post("/v1/tts", self.fish)
        self.fish_server = TestServer(fish)
        await self.fish_server.start_server()
        self.addAsyncCleanup(self.fish_server.close)
        real = asyncio.create_subprocess_exec
        for p in (mock.patch.object(live, "FISH_URL", str(self.fish_server.make_url("/v1/tts"))),
                  mock.patch.object(live.config, "DATA_DIR", d), mock.patch.object(live.config, "HERMES_HOME", d / "hermes"),
                  mock.patch.object(live, "FISH_FIRST_AUDIO_S", 0.4), mock.patch.object(live, "FISH_STALL_S", 0.4),
                  mock.patch.object(live, "voice_for", lambda profile: dict(VOICE)),
                  mock.patch.object(live, "find_piper_python", lambda: sys.executable),
                  mock.patch.object(live.asyncio, "create_subprocess_exec",
                                    lambda py, _i, _script, **kw: real(py, "-I", str(d / "worker.py"), **kw))):
            p.start()
            self.addCleanup(p.stop)
        app = web.Application(middlewares=[security.guard], client_max_size=32 * 1024 * 1024)
        self.bridge = app["bridge"] = Bridge()
        live.register(app)
        self.app = app
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        app._state["port"] = self.client.port
        self.headers = {"Origin": f"http://127.0.0.1:{self.client.port}", "X-HAM-Request": "1"}

    async def fish(self, request):
        self.fish_seen.append((dict(request.headers), await request.json()))
        if self.fish_mode == "error":
            return web.Response(status=429)
        if self.fish_mode == "slow":
            await asyncio.sleep(1.5)
        resp = web.StreamResponse()
        await resp.prepare(request)
        await resp.write(b"\2\0" * 100)
        if self.fish_mode == "stall":
            await asyncio.sleep(1.5)
        await asyncio.sleep(0.05)
        await resp.write(b"\3\0" * 100)
        return resp

    async def speak(self, text="Hello.", **kw):
        r = await self.client.post("/api/live/speak", json={"profile": "default", "text": text}, headers=self.headers, **kw)
        return r, await r.read()

    async def test_origin_and_header_are_required(self):
        for path in ("warm", "transcribe?profile=default", "speak"):
            for drop in ("Origin", "X-HAM-Request"):
                h = {k: v for k, v in self.headers.items() if k != drop}
                r = await self.client.post(f"/api/live/{path}", json={"profile": "default", "text": "x"}, headers=h)
                self.assertEqual(r.status, 403, (path, drop))
            r = await self.client.post(f"/api/live/{path}", json={}, headers={**self.headers, "Host": "evil.example"})
            self.assertEqual(r.status, 421)
        self.assertFalse(self.fish_seen or self.bridge.rests)

    async def test_transcribe(self):
        r = await self.client.post("/api/live/transcribe?profile=default", data=live.silence_wav(), headers=self.headers)
        self.assertEqual((await r.json())["transcript"], "hello there")
        path, kw = self.bridge.rests[0]
        self.assertEqual((path, kw["profile"]), ("/api/audio/transcribe", "default"))
        self.assertTrue(kw["body"]["data_url"].startswith("data:audio/wav;base64,"))

    async def test_transcribe_refuses_bad_input(self):
        for q, data, status in (("nobody", live.silence_wav(), 400), ("default", b"x" * 2000, 400), ("default", b"", 400),
                                ("default", b"RIFF" + b"\0" * live.MAX_WAV, 413)):
            r = await self.client.post(f"/api/live/transcribe?profile={q}", data=data, headers=self.headers)
            self.assertEqual(r.status, status)
        self.assertFalse(self.bridge.rests)

    async def test_transcribe_failure_is_reported(self):
        self.bridge.transcript = GatewayError(-1, "gateway down")
        r = await self.client.post("/api/live/transcribe?profile=default", data=live.silence_wav(), headers=self.headers)
        self.assertEqual(r.status, 502)
        self.assertIn("gateway down", (await r.json())["error"])

    async def test_speak_streams_fish(self):
        r, body = await self.speak()
        self.assertEqual((r.status, r.headers["X-Voice-Engine"], r.headers["X-Sample-Rate"]), (200, "fish", "24000"))
        self.assertEqual(len(body), 400)
        headers, sent = self.fish_seen[0]
        self.assertEqual((sent["text"], sent["reference_id"], sent["format"]), ("Hello.", "a" * 32, "pcm"))
        self.assertEqual(headers["Authorization"], "Bearer test-key")

    async def test_fish_failure_uses_local_voice_and_rests(self):
        for mode in ("error", "slow"):
            self.app["live_fish"].rest_until = 0
            self.fish_mode, before = mode, len(self.fish_seen)
            r, body = await self.speak()
            self.assertEqual((r.status, r.headers["X-Voice-Engine"], len(body)), (200, "piper", 20), mode)
            r, _ = await self.speak()
            self.assertEqual(r.headers["X-Voice-Engine"], "piper")
            self.assertEqual(len(self.fish_seen), before + 1, "Fish is left alone for a while after a failure")

    async def test_no_key_uses_local_voice(self):
        self.key.unlink()
        r, _ = await self.speak()
        self.assertEqual(r.headers["X-Voice-Engine"], "piper")
        self.assertFalse(self.fish_seen)

    async def test_fish_stall_ends_the_sentence(self):
        self.fish_mode = "stall"
        r, body = await self.speak()
        self.assertEqual((r.status, len(body)), (200, 200))
        self.assertFalse(self.app["live_fish"].usable())

    async def test_piper_restarts_after_a_crash(self):
        self.app["live_fish"].rest_until = float("inf")
        r, _ = await self.speak("crash")
        self.assertEqual(r.status, 503)
        r, body = await self.speak("fine")
        self.assertEqual((r.status, len(body)), (200, 20))

    async def test_speak_refuses_empty_and_long(self):
        for t in ("", "  ", "x" * (live.MAX_SPEAK_CHARS + 1), None):
            r, _ = await self.speak(t)
            self.assertEqual(r.status, 400)

    async def test_secrets_are_not_sent_and_words_are_not_logged(self):
        with self.assertLogs("ham.live", logging.INFO) as logs:
            await self.speak("The canaryword API_KEY=abc123def is set, call 212-555-0100.")
            self.bridge.transcript = "canaryword"
            await self.client.post("/api/live/transcribe?profile=default", data=live.silence_wav(), headers=self.headers)
        sent = self.fish_seen[0][1]["text"]
        self.assertNotIn("abc123def", sent)
        self.assertIn("212-555-0100", sent)
        self.assertNotIn("canaryword", "\n".join(logs.output))
        self.assertNotIn("test-key", "\n".join(logs.output))

    async def test_warm(self):
        r = await self.client.post("/api/live/warm", json={"profile": "default"}, headers=self.headers)
        self.assertEqual(r.status, 200)
        await asyncio.gather(*self.app["live_tasks"])
        self.assertEqual(len(self.bridge.rests), 1)
        self.assertIsNotNone(self.app["live_piper"].proc)


class TestSpokenText(unittest.TestCase):
    def test_never_a_slash_command(self):
        self.assertEqual(live.spoken_text(" /new chat please"), "new chat please")
        for code in ("Send it.", "SEND 518", "delete 4 and apply 2", "/approve all"):
            self.assertTrue(live.spoken_text(code).endswith(live.SPOKEN_SUFFIX), code)
        self.assertEqual(live.spoken_text("What changed today?"), "What changed today?")


class TestVoiceFor(unittest.TestCase):
    def test_reads_hermes_own_voice(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(live.config, "HERMES_HOME", Path(d)), \
                mock.patch.object(live.config, "DATA_DIR", Path(d) / "data"), mock.patch.dict(live._voices, clear=True):
            model = Path(d) / "cache/piper-voices/v.onnx"
            model.parent.mkdir(parents=True)
            model.touch()
            (model.parent / "v.onnx.json").touch()
            conf = Path(d) / "config.yaml"
            conf.write_text("tts: {providers: {fish: {command: 'fish-tts {input_path} {output_path} " + "b" * 32 + f" {model}'}}}}}}\n")
            self.assertEqual(live.voice_for("default"), {"engine": "auto", "fish": "b" * 32, "piper": str(model)})
            live._voices.clear()
            conf.write_text("tts: {piper: {voice: v}}\n")
            self.assertEqual(live.voice_for("default"), {"engine": "auto", "fish": live.DEFAULT_FISH_VOICE, "piper": str(model)})


class TestLiveSend(unittest.TestCase):
    def send(self, b, **kw):
        return asyncio.run(b.live_send("default", "sess", "hello", **kw))

    def test_idle_agent_gets_a_spoken_turn_in_the_same_session(self):
        b = Bridge()
        self.assertEqual(self.send(b, interrupted=True)["mode"], "sent")
        (method, params), = b.calls
        self.assertEqual((method, params["session_id"], params["text"]), ("prompt.submit", "root", "hello"))
        self.assertTrue(params["voice_turn"] and params["interrupted"])

    def test_running_agent_hears_it_during_the_work(self):
        b = Bridge(running=True)
        self.assertEqual(self.send(b)["mode"], "steered")
        (method, params), = b.calls
        self.assertEqual((method, params["voice_aside"]), ("session.steer", {"spoken": True, "mode": "chained"}))

    def test_turn_that_just_ended_falls_back_to_a_spoken_turn(self):
        b = Bridge(running=True, replies={"session.steer": GatewayError(1, "stale_generation"), "prompt.submit": {"admission_id": "a"}})
        self.assertEqual(self.send(b)["mode"], "sent")
        self.assertTrue(b.calls[-1][1]["voice_turn"])

    def test_nothing_is_delivered_while_a_card_is_open(self):
        for kind in ("approval", "clarify"):
            b = Bridge(running=True, prompts=[{"kind": kind, "prompt_id": "p"}])
            with self.assertRaises(GatewayError):
                self.send(b)
            self.assertEqual(b.calls, [])

    def test_typed_messages_are_unchanged(self):
        b = Bridge(running=True)
        asyncio.run(b.steer("default", "sess", "typed"))
        self.assertNotIn("voice_aside", b.calls[0][1])
        asyncio.run(b.submit("default", "sess", "typed"))
        self.assertFalse({"voice_turn", "interrupted"} & set(b.calls[1][1]))


if __name__ == "__main__":
    unittest.main()
