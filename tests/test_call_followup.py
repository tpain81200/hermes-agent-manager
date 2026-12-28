"""After a call (server/followup.py), Web Push (server/push.py), speaking styles (server/style.py) and plain previews.
Offline: a scripted gateway and a fake push service."""
import asyncio
import json
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import followup, live, push, routes_settings, security, style  # noqa: E402
from server.gateway_bridge import GatewayBridge, GatewayError  # noqa: E402


class Bridge(GatewayBridge):
    def __init__(self):
        super().__init__()
        self.connected, self.calls, self.running, self.rests = True, [], False, []

    async def call(self, method, params, timeout=30):
        self.calls.append((method, params))
        if method == "session.resume":
            return {"session_id": "root", "subscription_id": "sub", "execution_generation": 1, "running": self.running}
        if method == "session.list":
            return {"sessions": [{"session_id": "root", "running": self.running}]}
        return {"status": "queued"} if method == "session.steer" else {"admission_id": "a", "status": "accepted"}

    async def rest(self, method, path, **kw):
        self.rests.append((method, path, kw))
        return {"ok": True}

    async def event(self, etype, **payload):
        self.running = {"message.start": True, "message.complete": False}.get(etype, self.running)
        await self._on_event({"session_id": "root", "type": etype, "payload": payload, "execution_generation": 1})

    def methods(self):
        return [m for m, _ in self.calls]


class CallTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        for name, value in (("SETTLE_S", 0.02), ("CHECK_S", 0.05), ("START_S", 0.3)):
            p = mock.patch.object(followup, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.pushed, self.sent = [], []

        async def send_all(notice):
            self.pushed.append(notice)
        p = mock.patch.object(followup.push, "send_all", send_all)
        p.start()
        self.addCleanup(p.stop)
        app = web.Application(middlewares=[security.guard])
        self.bridge = app["bridge"] = Bridge()

        async def broadcast(app, msg):
            self.sent.append(msg)
        app["broadcast"] = broadcast
        followup.register(app)
        self.center = app["followup"]
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        app._state["port"] = self.client.port
        self.headers = {"Origin": f"http://127.0.0.1:{self.client.port}", "X-HAM-Request": "1"}

    async def hangup(self, **body):
        r = await self.client.post("/api/live/hangup", json={"profile": "default", "session_id": "sess", **body}, headers=self.headers)
        return r.status, await r.json()

    async def until(self, ok):
        for _ in range(200):
            if ok():
                return
            await asyncio.sleep(0.01)
        self.fail("timed out")

    async def test_work_goes_on_and_the_end_is_told_once(self):
        self.bridge.running = True
        self.assertEqual(await self.hangup(), (200, {"ok": True, "waiting": True}))
        await asyncio.sleep(0.15)
        self.assertEqual(self.sent, [], "still working")
        self.assertNotIn("session.interrupt", self.bridge.methods())
        await self.bridge.event("message.complete", text="The **backup** is `done`.", status="complete")
        await self.until(lambda: self.sent)
        await asyncio.sleep(0.1)
        notice = self.sent[0]["notice"]
        self.assertEqual((len(self.sent), notice["kind"], notice["text"]), (1, "done", "The backup is done."))
        self.assertTrue(notice["title"].endswith("is done"))
        self.assertEqual(self.pushed, [notice])
        r = await (await self.client.get("/api/live/notices")).json()
        self.assertEqual((len(r["notices"]), r["waiting"]), (1, []))
        r = await (await self.client.get(f"/api/live/notices?after={notice['at']}")).json()
        self.assertEqual(r["notices"], [])
        self.assertEqual(self.bridge.watches, {}, "stops listening")

    async def test_nothing_running_nothing_told(self):
        self.assertEqual(await self.hangup(), (200, {"ok": True, "waiting": False}))
        self.assertEqual(self.bridge.watches, {})

    async def test_last_words_are_delivered(self):
        status, out = await self.hangup(text="And check the logs too")
        self.assertEqual((status, out["waiting"]), (200, True))
        method, params = next(c for c in self.bridge.calls if c[0] == "prompt.submit")
        self.assertEqual((params["text"], params["voice_turn"]), ("And check the logs too", True))
        await self.bridge.event("message.start")
        await self.bridge.event("message.complete", text="Logs are fine.", status="complete")
        await self.until(lambda: self.sent)
        self.assertEqual(self.sent[0]["notice"]["text"], "Logs are fine.")

    async def test_a_step_in_between_is_not_the_end(self):
        self.bridge.running = True
        await self.hangup()
        await self.bridge.event("message.complete", text="First I look.", status="complete")
        self.bridge.running = True  # Hermes goes straight on
        await asyncio.sleep(0.2)
        self.assertEqual(self.sent, [])
        await self.bridge.event("message.start")
        await self.bridge.event("message.complete", text="Finished.", status="complete")
        await self.until(lambda: self.sent)
        self.assertEqual(self.sent[0]["notice"]["text"], "Finished.")

    async def test_a_question_and_a_problem_are_told(self):
        self.bridge.running = True
        await self.hangup()
        await self.bridge.event("approval.request", prompt_id="p", command="restart", description="Restart it?")
        await self.until(lambda: self.sent)
        await asyncio.sleep(0.15)
        self.assertEqual([n["notice"]["kind"] for n in self.sent], ["waiting"])
        self.assertNotIn("approval.respond", self.bridge.methods())
        await self.bridge.event("approval.settled", prompt_id="p")
        await self.bridge.event("message.complete", text="", status="error")
        await self.until(lambda: len(self.sent) == 2)
        self.assertEqual(self.sent[1]["notice"]["kind"], "problem")

    async def test_a_lost_end_is_noticed(self):
        self.bridge.running = True
        await self.hangup()
        w = next(iter(self.bridge.watches.values()))
        self.bridge.running = w.running = False  # finished while the connection to Hermes was down
        await self.until(lambda: self.sent)

    async def test_refusals(self):
        self.assertEqual((await self.hangup(profile="nobody"))[0], 400)
        r = await self.client.post("/api/live/hangup", json={"profile": "default", "session_id": "sess"}, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status, 403)

        async def down(method, params, timeout=30):
            raise GatewayError(-1, "Hermes is not connected")
        self.bridge.call = down
        self.assertEqual((await self.hangup(text="hello"))[0], 502)


class PushTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = mock.patch.object(push.config, "DATA_DIR", Path(tmp.name))
        p.start()
        self.addCleanup(p.stop)
        self.key, self.secret = ec.generate_private_key(ec.SECP256R1()), b"s" * 16
        self.pub = self.key.public_key().public_bytes(*push._X962)

    def sub(self, endpoint="https://fcm.googleapis.com/fcm/send/abc"):
        return {"endpoint": endpoint, "keys": {"p256dh": push.b64(self.pub), "auth": push.b64(self.secret)}}

    def open(self, blob):
        """What a browser does with the message (RFC 8291)."""
        salt, (_, n) = blob[:16], struct.unpack(">IB", blob[16:21])
        theirs = blob[21:21 + n]
        shared = self.key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), theirs))
        ikm = push._hkdf(self.secret, shared, b"WebPush: info\0" + self.pub + theirs, 32)
        plain = AESGCM(push._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)).decrypt(
            push._hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12), blob[21 + n:], None)
        return plain.rstrip(b"\2")

    def test_only_the_browser_can_read_it(self):
        blob = push.encrypt(b"hello", self.pub, self.secret)
        self.assertNotIn(b"hello", blob)
        self.assertEqual(self.open(blob), b"hello")

    def test_signature(self):
        token, key = push.authorization("https://fcm.googleapis.com/x")[len("vapid t="):].split(", k=")
        head, claims, sig = token.split(".")
        raw = push.unb64(sig)
        pub = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), push.unb64(key))
        pub.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                   f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
        self.assertEqual(json.loads(push.unb64(claims))["aud"], "https://fcm.googleapis.com")
        self.assertEqual(key, push.public_key(), "the key is kept")
        self.assertEqual((push.config.DATA_DIR / "secrets/vapid.pem").stat().st_mode & 0o777, 0o600)

    def test_only_known_push_services(self):
        for bad in ("http://fcm.googleapis.com/x", "https://127.0.0.1/x", "https://evil.example/x", "https://fcm.googleapis.com.evil.example/x",
                    "https://fcm.googleapis.com@evil.example/x", "https://fcm.googleapis.com:22/x"):
            self.assertFalse(push.subscribe(self.sub(bad), "l"), bad)
        for nonsense in (None, {}, {"endpoint": 3}, {"endpoint": "https://fcm.googleapis.com/x", "keys": {"p256dh": "AA", "auth": "AA"}}):
            self.assertFalse(push.subscribe(nonsense, "l"))
        self.assertEqual(push.load(), [])

    async def test_sending_forgets_gone_and_signed_out_browsers(self):
        got = []

        async def service(request):
            got.append((request.match_info["who"], await request.read(), dict(request.headers)))
            return web.Response(status=410 if request.match_info["who"] == "gone" else 201)
        app = web.Application()
        app.router.add_post("/{who}", service)
        async with TestServer(app) as server:
            keys = self.sub()["keys"]
            push._save([{"endpoint": str(server.make_url(f"/{w}")), **keys, "login": w} for w in ("here", "gone", "out")])
            with mock.patch.object(push.auth, "login_alive", lambda lid: lid != "out"):
                self.assertEqual(await push.send_all({"title": "Done"}), 1)
        self.assertEqual(sorted(w for w, _, _ in got), ["gone", "here"])
        self.assertEqual(json.loads(self.open(next(b for w, b, _ in got if w == "here"))), {"title": "Done"})
        self.assertEqual([r["login"] for r in push.load()], ["here"])


class StyleTests(unittest.IsolatedAsyncioTestCase):
    def test_read(self):
        self.assertEqual(style.read({}), {"style": "standard", "custom": ""})
        self.assertEqual(style.read({"voice": {"instructions": style.STYLES["warm"][1]}})["style"], "warm")
        self.assertEqual(style.read({"voice": {"instructions": "Talk like a pilot"}}), {"style": "custom", "custom": "Talk like a pilot"})

    def test_text(self):
        self.assertEqual(style.text_for("custom", " Talk\nlike  a pilot "), "Talk like a pilot")
        for bad in (("custom", ""), ("custom", "x" * 601), ("shouting", "")):
            with self.assertRaises(ValueError):
                style.text_for(*bad)

    async def test_saved_in_hermes_only(self):
        app = web.Application()
        app["bridge"], app["store"] = Bridge(), None

        async def quiet(*_):
            pass
        app["broadcast"] = quiet
        routes_settings.register(app)
        with mock.patch.object(routes_settings, "view", lambda store: {}):
            async with TestClient(TestServer(app)) as c:
                r = await c.post("/api/settings/speaking", json={"profile": "default", "style": "brief"})
                self.assertEqual(r.status, 200)
                self.assertEqual((await c.post("/api/settings/speaking", json={"profile": "default", "style": "x"})).status, 400)
                self.assertEqual((await c.post("/api/settings/speaking", json={"profile": "x", "style": "warm"})).status, 400)
        (method, path, kw), = app["bridge"].rests
        self.assertEqual((method, path, kw["profile"]), ("PUT", "/api/config", "default"))
        self.assertEqual(kw["body"]["config"], {"voice": {"instructions": style.STYLES["brief"][1]}})

    async def test_never_part_of_the_message(self):
        """What is submitted, and so stored, is only what was said."""
        b = Bridge()
        await b.watch(quiet_browser, "default", "sess")
        await b.live_send("default", "sess", "What is up?")
        params = b.calls[-1][1]
        self.assertEqual(params["text"], "What is up?")
        self.assertEqual(set(params), {"profile", "session_id", "text", "submission_id", "voice_turn"})


async def quiet_browser(msg):
    pass


class PlainTests(unittest.TestCase):
    def test_previews_have_no_markdown(self):
        for md, want in (("**Two** things:\n\n- the _weekly_ report\n- `backup`", "Two things: the weekly report backup"),
                         ("## Title\n[a page](https://x.y) and snake_case 2 * 3", "Title a page and snake_case 2 * 3"),
                         ("Run\n```sh\nrm x\n```\nnow", "Run now"), ("", "")):
            self.assertEqual(live.plain(md), want)


if __name__ == "__main__":
    unittest.main()
