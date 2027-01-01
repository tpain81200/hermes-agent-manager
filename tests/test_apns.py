"""Apple push (server/apns.py). Offline: a stand-in for Apple's service."""
import asyncio
import base64
import contextlib
import io
import json
import logging
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import httpx
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import apns, auth, config, followup, news, routes_settings, security  # noqa: E402

APP, A, B, C = "com.example.app", "a" * 64, "b" * 64, "c" * 64
NEWS = {"kind": "reply", "profile": "default", "session_id": "s/1", "title": "Atlas", "text": "Done.", "page": "chats/default/s%2F1", "tag": "default:s/1"}


class Apple(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.object(config, "DATA_DIR", self.dir))
        self.alive = {"one", "two", "three"}
        self.enterContext(mock.patch.object(auth, "login_alive", lambda lid: lid in self.alive))
        self.enterContext(mock.patch.object(apns, "RETRY_S", 0))
        apns._jwt.clear()
        self.private = ec.generate_private_key(ec.SECP256R1())
        pem = self.private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
        self.file = self.dir / "given.json"
        self.file.write_text(json.dumps({"key_id": "ABCDE12345", "team_id": "TEAM123456", "app": APP, "key": pem}))
        self.asked, self.answers = [], {}

    def install(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(apns.main([str(self.file)]), 0)

    def add(self, token, login, **more):
        return apns.add({"token": token, "app": APP, "news": True, "calls": True, **more}, login)

    async def send(self, n=NEWS, what="news"):
        def apple(request):
            self.asked.append(request)
            status, reason = self.answers.get(request.url.path.rsplit("/", 1)[1], (200, None))
            return httpx.Response(status, json={"reason": reason} if reason else None)
        return await apns.send_all(n, what, httpx.MockTransport(apple))

    async def test_what_apple_gets(self):
        self.install()
        self.add(A, "one")
        self.add(B, "two", sandbox=True)  # this key cannot reach it
        self.assertEqual(await self.send(), 1)
        r = next(r for r in self.asked if r.url.path == f"/3/device/{A}")
        self.assertEqual(r.url.host, "api.push.apple.com")
        self.assertEqual((r.headers["apns-topic"], r.headers["apns-push-type"]), (APP, "alert"))
        self.assertLessEqual(len(r.headers["apns-collapse-id"]), 64)
        m = json.loads(r.content)
        self.assertEqual((m["aps"]["alert"], m["page"]), ({"title": "Atlas", "body": "Done."}, NEWS["page"]))
        head, claims, sig = r.headers["authorization"].removeprefix("bearer ").split(".")
        raw = [base64.urlsafe_b64decode(x + "=" * (-len(x) % 4)) for x in (head, claims, sig)]
        self.assertEqual(json.loads(raw[0]), {"alg": "ES256", "kid": "ABCDE12345"})
        self.assertEqual(json.loads(raw[1])["iss"], "TEAM123456")
        der = encode_dss_signature(int.from_bytes(raw[2][:32], "big"), int.from_bytes(raw[2][32:], "big"))
        self.private.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))

    async def test_a_call_notice_opens_its_conversation(self):
        self.install()
        self.add(A, "one")
        await self.send({"kind": "done", "profile": "default", "session_id": "s/1", "title": "t", "text": "x"}, "calls")
        self.assertEqual(json.loads(self.asked[0].content)["page"], NEWS["page"])

    async def test_only_who_wants_it_and_is_signed_in(self):
        self.install()
        self.add(A, "one", news=False)
        self.add(B, "two")
        self.add(C, "three")
        self.alive.remove("three")
        self.assertEqual(await self.send(), 1)
        self.assertEqual([r["token"] for r in apns.load()], [A, B])
        self.add("d" * 64, "two")
        self.assertEqual([r["token"] for r in apns.load()], [A, "d" * 64])  # one device per sign-in

    async def test_gone_devices_are_forgotten_and_others_kept(self):
        self.install()
        self.add(A, "one")
        self.add(B, "two")
        self.answers = {A: (410, "Unregistered"), B: (503, "ServiceUnavailable")}
        self.assertEqual(await self.send(), 0)
        self.assertEqual([r["token"] for r in apns.load()], [B])
        self.assertEqual(sum(r.url.path.endswith(B) for r in self.asked), 2)  # tried once more

    async def test_two_phones_at_once_are_both_kept(self):
        for _ in range(30):
            apns._save([])
            await asyncio.gather(asyncio.to_thread(self.add, A, "one"), asyncio.to_thread(self.add, B, "two"))
            self.assertEqual({r["token"] for r in apns.load()}, {A, B})

    async def test_signing_in_again_during_a_send_is_kept(self):
        self.install()
        self.add(A, "one")
        self.add(B, "two")
        self.alive.remove("two")

        def apple(request):
            self.add(B, "three")
            return httpx.Response(200)
        await apns.send_all(NEWS, "news", httpx.MockTransport(apple))
        self.assertEqual([(r["token"], r["login"]) for r in apns.load()], [(A, "one"), (B, "three")])

    async def test_long_texts_fit_and_tokens_stay_out_of_the_log(self):
        self.install()
        self.add(A, "one")
        await self.send({**NEWS, "title": "\U0001f600" * 4000, "text": "\U0001f600" * 4000})
        self.assertFalse(logging.getLogger("httpx").isEnabledFor(logging.INFO))  # its lines name the device
        self.assertLessEqual(len(self.asked[0].content), 4096)

    async def test_without_a_key_or_for_another_app_nothing_is_sent(self):
        self.add(A, "one")
        self.assertEqual(await self.send(), 0)
        self.install()
        self.add(A, "one", app="com.example.other")
        self.assertEqual(await self.send(), 0)
        self.assertEqual(self.asked, [])

    async def test_the_key_file(self):
        self.install()
        self.assertEqual(stat.S_IMODE((self.dir / "secrets" / "apns.json").stat().st_mode), 0o600)
        self.file.write_text(json.dumps({"key_id": "ABCDE12345", "team_id": "TEAM123456", "app": APP, "key": "no"}))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(apns.main([str(self.file)]), 1)
        self.assertIsNotNone(apns.key())  # the one before stays
        with contextlib.redirect_stdout(io.StringIO()):
            apns.main(["off"])
        self.assertIsNone(apns.key())

    async def test_routes(self):
        app = web.Application(middlewares=[security.guard])
        followup.register(app)
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        app._state["port"] = client.port
        h = {"Authorization": "Bearer tok"}
        body = {"token": A, "app": APP, "sandbox": False, "news": True, "calls": False}
        r = await client.post("/api/push/apple", json=body, headers=h)
        self.assertEqual((r.status, await r.json()), (200, {"ok": True, "on": False}))
        self.install()
        self.assertTrue((await (await client.post("/api/push/apple", json=body, headers=h)).json())["on"])
        self.assertEqual([(x["token"], x["login"]) for x in apns.load()], [(A, auth.login_id("tok"))])
        self.assertEqual((await client.post("/api/push/apple", json={**body, "token": "../x"}, headers=h)).status, 400)
        self.assertEqual((await client.post("/api/push/apple", json=body, headers={
            "Origin": f"http://127.0.0.1:{client.port}", "X-HAM-Request": "1"})).status, 400)
        await client.post("/api/push/apple/remove", json={}, headers=h)
        self.assertEqual(apns.load(), [])

    async def test_settings(self):
        """The key goes in through Settings, counts at once, and never comes out."""
        app = web.Application(middlewares=[security.guard, auth.gate], client_max_size=32 << 20)
        app["store"], told = None, []

        async def broadcast(app, msg, **k):
            told.append(msg)
        app["broadcast"] = broadcast
        routes_settings.register(app)
        self.enterContext(mock.patch.object(routes_settings, "view", lambda store: {"apple_push": apns.status()}))
        self.enterContext(mock.patch.object(auth, "signed_in", lambda r: r.headers.get("Cookie") == "in=1"))
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        app._state["port"] = client.port
        good = {"Origin": f"http://127.0.0.1:{client.port}", "X-HAM-Request": "1", "Cookie": "in=1"}
        url, given = "/api/settings/apple-push", self.file.read_text()
        pem = json.loads(given)["key"]
        stored = self.dir / "secrets" / "apns.json"
        none, ready = {"set": False, "app": ""}, {"set": True, "app": APP}

        async def post(body, headers=good, path=url):
            r = await client.post(path, json=body, headers=headers)
            text = await r.text()
            self.assertNotIn(pem.splitlines()[1], text)
            self.assertNotIn("PRIVATE KEY", text)
            return r.status, json.loads(text)

        for path in (url, url + "/remove"):  # only the signed-in owner, only from the app's own page
            for drop, status in (("Cookie", 401), ("Origin", 403), ("X-HAM-Request", 403)):
                self.assertEqual((await post({"file": given}, {k: v for k, v in good.items() if k != drop}, path))[0], status)
            self.assertEqual((await post({"file": given}, {**good, "Origin": "https://evil.example"}, path))[0], 403)
            self.assertEqual((await post({"file": given}, {**good, "X-HAM-Server": "1"}, path))[0], 403)
            with mock.patch.object(config, "ALLOW_WRITES", False):
                self.assertEqual((await post({"file": given}, path=path))[0], 403)
        self.assertFalse(stored.exists())

        with self.assertLogs(level="INFO") as logs:
            status, out = await post({"file": given})
            self.assertEqual((status, out["apple_push"]), (200, ready))
            self.assertEqual(json.loads(stored.read_text()), {**json.loads(given), "sandbox": False})
            self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)
            self.assertIn({"type": "settings"}, told)
            self.add(A, "one")
            self.assertEqual(await self.send(), 1)  # no restart needed

            def other(key, password=serialization.NoEncryption()):
                return key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, password).decode()
            ids = {"key_id": "ABCDE12345", "team_id": "TEAM123456", "app": APP}
            locked = other(self.private, serialization.BestAvailableEncryption(b"x"))
            for bad in ({}, {"file": ""}, {"file": 5}, {"file": "hello"}, {"file": "[" * 9000}, {"file": "{}"}, {"file": pem}, {"file": pem, **ids, "team_id": "x"},
                        {"file": pem, **ids, "app": "no way"}, {"file": pem, **ids, "app": 5}, {"file": locked, **ids},
                        {"file": other(ec.generate_private_key(ec.SECP384R1())), **ids}, {"file": pem[:60], **ids}):
                status, out = await post(bad)
                self.assertEqual((status, list(out)), (400, ["ok", "error"]), bad)
            self.assertEqual((await post({"file": "x" * 20000}))[0], 413)
            async def long():  # without a length
                for _ in range(5):
                    yield b"x" * 9000
            self.assertEqual((await client.post(url, data=long(), headers=good)).status, 413)
            self.assertEqual(apns.status(), ready)  # the one before stays

            status, out = await post({}, path=url + "/remove")
            self.assertEqual((status, out["apple_push"], stored.exists()), (200, none, False))
            self.assertEqual(await self.send(), 0)

            self.assertEqual((await post({"file": "\ufeff" + pem.replace("\n", "\r\n"), **ids, "key_id": " abcde12345 "}))[0], 200)  # Apple's own file
            self.assertEqual({k: v for k, v in apns.key().items() if k != "key"}, {**ids, "sandbox": False})
            self.assertEqual(await self.send(), 1)
        self.assertNotIn(pem.splitlines()[1], "\n".join(logs.output))

    async def test_news_and_call_notices_are_sent(self):
        got = []

        async def send_all(n, what):
            got.append((n["title"], what))

        async def broadcast(*a, **k):
            pass
        app = {"broadcast": broadcast}
        with mock.patch.object(apns, "send_all", send_all), mock.patch.object(followup.push, "send_all", mock.AsyncMock()):
            desk, center = news.Desk(app), followup.Center(app)
            await desk.publish(dict(NEWS))
            await center.pass_on({"title": "T", "at": time.time()})
            await asyncio.gather(*desk.tasks, *center.tasks)
        self.assertEqual(got, [("Atlas", "news"), ("T", "calls")])


if __name__ == "__main__":
    unittest.main()
