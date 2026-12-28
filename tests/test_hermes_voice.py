"""One voice for everything: what is chosen in Settings also becomes the voice of Hermes' own voice notes. Offline: a scripted
gateway that saves configs like Hermes does, a fake Fish Audio, a fake Piper and a fake ffmpeg."""
import asyncio
import http.server
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import yaml
from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import app as appmod, auth, config, hermes_voice, live, manage, settings  # noqa: E402
from server.gateway_bridge import GatewayBridge, GatewayError  # noqa: E402

A, B, C = "a" * 32, "b" * 32, "c" * 32
KEY = "test-key-canary-123"
OLD = {"model": {"default": "m"}, "tts": {"provider": "mine", "speed": 1.1, "providers": {
    "mine": {"type": "command", "command": "/opt/mine {input_path} {output_path}"}}}}


def merge(old, new):
    out = dict(old)
    for k, v in new.items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


class Bridge(GatewayBridge):
    down = False

    def __init__(self):
        super().__init__()
        self.puts = []

    def start(self):
        pass

    async def rest(self, method, path, *, profile=None, body=None, **kw):
        if self.down:
            raise GatewayError(-1, "no gateway")
        self.puts.append((profile, body["config"]))
        p = config.profile_home(profile) / "config.yaml"
        old = yaml.safe_load(p.read_text()) if p.exists() else {}
        p.write_text(yaml.safe_dump(merge(old, body["config"])))
        manage._cfg_cache.clear()
        return {"ok": True}


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name) / "with space"
        for p in (mock.patch.object(config, "HERMES_HOME", self.d / "hermes"), mock.patch.object(config, "DATA_DIR", self.d / "data"),
                  mock.patch.object(config, "BACKUP_DIR", self.d / "backups"), mock.patch.object(config, "look_for_tailscale", lambda: None),
                  mock.patch.object(auth, "signed_in", lambda r: True), mock.patch.object(appmod, "GatewayBridge", Bridge),
                  mock.patch.object(live, "find_piper_python", lambda: None), mock.patch.object(hermes_voice, "_lock", asyncio.Lock())):
            p.start()
            self.addCleanup(p.stop)
        for cache in (config._found, settings._cache, manage._cfg_cache, live._voices):
            cache.clear()
        for name in ("alice", "bob"):
            self.agent(name)
        config.profile_home("default").joinpath("config.yaml").write_text("{}\n")  # a fresh Hermes: no tts section
        app = appmod.make_app(1)
        self.bridge = app["bridge"]
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        app._state["port"] = self.client.port

    def agent(self, name):
        home = config.HERMES_HOME / "profiles" / name
        home.mkdir(parents=True)
        (home / "config.yaml").write_text(yaml.safe_dump(OLD))
        config._found.clear()

    def tts(self, name):
        return (yaml.safe_load((config.profile_home(name) / "config.yaml").read_text()) or {}).get("tts") or {}

    async def post(self, path, body):
        res = await self.client.post(path, json=body, headers={"X-HAM-Request": "1", "Origin": f"http://127.0.0.1:{self.client.port}"})
        self.assertEqual(res.status, 200, await res.text())
        return await res.json()

    async def key(self):
        return await self.post("/api/settings/fish-key", {"key": KEY})


class Settings(Base):
    async def test_nothing_is_touched_until_the_voice_changes(self):
        s = await self.key()
        s = await self.post("/api/settings", {"name": "Robin", "voice": {"engine": "auto"}, "agents": {"alice": {"label": "Al"}}})
        self.assertEqual(self.bridge.puts, [])
        self.assertFalse(config.BACKUP_DIR.exists())
        self.assertEqual({a["everywhere"] for a in s["agents"].values()}, {False})

    async def test_the_default_voice_goes_to_every_agent_and_keeps_the_rest(self):
        await self.key()
        s = await self.post("/api/settings", {"voice": {"fish_voice": A}})
        self.assertEqual({a["everywhere"] for a in s["agents"].values()}, {True})
        self.assertEqual(s["voice"]["problem"], "")
        for p in ("default", "alice", "bob"):
            tts = self.tts(p)
            self.assertEqual(tts["provider"], "ham")
            self.assertEqual(hermes_voice.read()["agents"][p]["fish"], A)
            text = (config.profile_home(p) / "config.yaml").read_text() + hermes_voice.path().read_text()
            self.assertNotIn(KEY, text)
        self.assertEqual(self.tts("alice")["providers"]["mine"], OLD["tts"]["providers"]["mine"])
        self.assertEqual(self.tts("alice")["speed"], 1.1)
        saved = [yaml.safe_load(f.read_text()) for f in config.BACKUP_DIR.rglob("*alice*")]
        self.assertEqual(saved, [OLD])
        # a second choice reaches Hermes without another change of its config
        n = len(self.bridge.puts)
        await self.post("/api/settings", {"voice": {"fish_voice": B, "fish_model": "s3-pro-free"}})
        self.assertEqual((len(self.bridge.puts), hermes_voice.read()["agents"]["bob"]["fish"]), (n, B))
        self.assertEqual(hermes_voice.read()["agents"]["bob"]["model"], "s3-pro-free")

    async def test_an_agent_can_have_its_own_voice(self):
        await self.key()
        s = await self.post("/api/settings", {"agents": {"alice": {"fish_voice": C}}})
        self.assertEqual([p for p, _ in self.bridge.puts], ["alice"])  # the others were not changed
        self.assertEqual({k: a["everywhere"] for k, a in s["agents"].items()}, {"default": False, "alice": True, "bob": False})
        await self.post("/api/settings", {"voice": {"fish_voice": A}})
        agents = hermes_voice.read()["agents"]
        self.assertEqual((agents["alice"]["fish"], agents["bob"]["fish"]), (C, A))
        self.assertEqual((live.voice_for("alice")["fish"], live.voice_for("bob")["fish"]), (C, A))  # Live calls agree
        await self.post("/api/settings", {"agents": {"alice": {"fish_voice": ""}}})
        self.assertEqual(hermes_voice.read()["agents"]["alice"]["fish"], A)

    async def test_a_voice_chosen_earlier_can_be_used_everywhere(self):
        await self.key()
        settings.save({"voice": {"fish_voice": A}, "agents": {"bob": {"fish_voice": B}}})
        s = await self.post("/api/settings/voice-everywhere", {})
        self.assertEqual({a["everywhere"] for a in s["agents"].values()}, {True})
        self.assertEqual([hermes_voice.read()["agents"][p]["fish"] for p in ("alice", "bob")], [A, B])

    async def test_without_any_voice_hermes_keeps_its_own(self):
        s = await self.post("/api/settings", {"voice": {"fish_voice": A}})
        self.assertEqual((self.bridge.puts, s["voice"]["problem"]), ([], hermes_voice.NO_VOICE))
        s = await self.key()  # now it can speak
        self.assertEqual((self.tts("alice")["provider"], s["voice"]["problem"]), ("ham", ""))
        s = await self.post("/api/settings/fish-key", {"key": ""})  # and now it cannot: back to what there was
        self.assertEqual((self.tts("alice")["provider"], self.tts("default")["provider"]), ("mine", "edge"))
        self.assertEqual(s["voice"]["problem"], hermes_voice.NO_VOICE)

    async def test_gateway_down(self):
        await self.key()
        self.bridge.down = True
        s = await self.post("/api/settings", {"voice": {"fish_voice": A}})
        self.assertEqual((s["voice"]["fish_voice"], s["voice"]["problem"]), (A, hermes_voice.NOT_TAKEN))
        self.assertEqual(s["agents"]["alice"]["everywhere"], False)
        self.bridge.down = False
        s = await self.post("/api/settings/voice-everywhere", {})
        self.assertEqual((s["agents"]["alice"]["everywhere"], s["voice"]["problem"]), (True, ""))

    async def test_managed_speech_is_switched_off_and_back_on(self):
        await self.key()
        p = config.profile_home("bob") / "config.yaml"
        p.write_text(yaml.safe_dump({"tts": {"provider": "openai", "use_gateway": True}}))
        await self.post("/api/settings", {"agents": {"bob": {"fish_voice": B}}})
        self.assertEqual((self.tts("bob")["provider"], self.tts("bob")["use_gateway"]), ("ham", False))
        await hermes_voice.restore(self.bridge)
        self.assertEqual((self.tts("bob")["provider"], self.tts("bob")["use_gateway"]), ("openai", True))

    async def test_restore_and_later_agents(self):
        await self.key()
        await self.post("/api/settings", {"voice": {"fish_voice": A}})
        self.agent("carol")
        (config.profile_home("bob") / "config.yaml").write_text(yaml.safe_dump(OLD))  # changed in Hermes by its owner
        await hermes_voice.adopt_new_agents(self.bridge)
        self.assertEqual((self.tts("carol")["provider"], self.tts("bob")["provider"]), ("ham", "mine"))
        await hermes_voice.restore(self.bridge)
        self.assertEqual([self.tts(p)["provider"] for p in ("default", "alice", "bob", "carol")], ["edge", "mine", "mine", "mine"])
        self.assertEqual(hermes_voice.read(), {"general": False, "agents": {}})


class FakeFish(http.server.BaseHTTPRequestHandler):
    status, seen = 200, []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeFish.seen.append((self.headers["Authorization"], self.headers["model"], body))
        self.send_response(FakeFish.status)
        self.send_header("Location", "/elsewhere")
        self.end_headers()
        self.wfile.write(b"FISH" * 500 if FakeFish.status == 200 else b"refused")

    def log_message(self, *a):
        pass


class Provider(Base):
    """The command itself, started the way Hermes starts it."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        srv = http.server.HTTPServer(("127.0.0.1", 0), FakeFish)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        FakeFish.status, FakeFish.seen = 200, []
        bin_ = self.d / "bin"
        bin_.mkdir()
        # "Piper": checks which voice was asked for; "ffmpeg": copies input to output
        (bin_ / "piper-python").write_text("#!/bin/sh\nread -r line\ncase \"$line\" in *own.onnx*) ;; *) exit 3 ;; esac\n"
                                           "printf '{\"ok\": true, \"rate\": 22050, \"bytes\": 4}\\nPCM!'\n")
        (bin_ / "ffmpeg").write_text("#!/bin/sh\nwhile [ $# -gt 2 ]; do shift; done\ncp \"$1\" \"$2\"\n")
        for f in bin_.iterdir():
            f.chmod(0o755)
        self.env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(self.d), "HAM_FISH_URL": f"http://127.0.0.1:{srv.server_port}/v1/tts",
                    "HAM_PIPER_PYTHON": str(bin_ / "piper-python")}

    def voice(self, **kw):
        hermes_voice._write({"general": True, "agents": {"alice": {
            "engine": "auto", "fish": A, "model": "s2.1-pro-free", "piper": "/v/own.onnx", **kw}}})

    def speak(self, name="out.mp3"):
        text, out = self.d / "it's text.txt", self.d / name
        text.write_text("Hello\nthere.")
        out.unlink(missing_ok=True)
        cmd = hermes_voice.command("alice").replace("{input_path}", shlex.quote(str(text))).replace("{output_path}", shlex.quote(str(out)))
        r = subprocess.run(cmd, shell=True, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertNotIn(KEY, r.stdout + r.stderr + cmd)
        return r, out.read_bytes() if out.exists() else b""

    async def test_fish_then_the_local_voice(self):
        settings.set_fish_key(KEY)
        self.voice()
        r, sound = await asyncio.to_thread(self.speak)
        self.assertEqual((r.returncode, sound[:4]), (0, b"FISH"), r.stderr)
        self.assertEqual(FakeFish.seen, [(f"Bearer {KEY}", "s2.1-pro-free", {"text": "Hello\nthere.", "reference_id": A, "format": "mp3"})])
        for status in (401, 500, 302):  # a redirect would take the key elsewhere
            FakeFish.status = status
            r, sound = await asyncio.to_thread(self.speak)
            self.assertEqual((r.returncode, sound[:4], sound[-4:]), (0, b"RIFF", b"PCM!"), r.stderr)
            self.assertIn(f"HTTP {status}", r.stderr)
        self.assertEqual(len(FakeFish.seen), 4)

    async def test_local_only_never_asks_fish(self):
        settings.set_fish_key(KEY)
        self.voice(engine="piper")
        r, sound = await asyncio.to_thread(self.speak)
        self.assertEqual((r.returncode, sound[:4], FakeFish.seen), (0, b"RIFF", []), r.stderr)

    async def test_no_voice_at_all_is_an_error(self):
        self.voice(piper="")
        r, sound = await asyncio.to_thread(self.speak)
        self.assertEqual((r.returncode, sound), (1, b""))

    def test_paths_with_braces_survive_the_template(self):
        with mock.patch.object(config, "DATA_DIR", Path("/x/{voice}")):
            self.assertIn("{{voice}}", hermes_voice.command("alice"))

    def test_the_launcher_can_be_started(self):
        self.assertTrue(os.access(config.APP_DIR / "tools" / "ham-tts", os.X_OK))


if __name__ == "__main__":
    unittest.main()
