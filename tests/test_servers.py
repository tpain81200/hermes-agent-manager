"""Several servers as one (server/servers.py): two throwaway servers with the same agents, the second one behind a page that
asks for a code. Offline; the agents are scripted (tests/demo_server.py)."""
import asyncio
import base64
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from server import config, live, news, pictures, servers  # noqa: E402

PW = "demo-password-123"
CODE = "246810"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
PAGE = """<!doctype html><title>Code</title><form method="post" action="/__gate/login"><h1>Sign in</h1>%s<label for="c">Code</label>
<input type="hidden" name="k" value="h1"><input id="c" name="totp" maxlength="6"><button>Go</button></form>"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Demo:
    """One real server process on invented data."""

    def __init__(self, port=None):
        self.port = port or free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        self.http = None

    async def start(self):
        self.proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "demo_server.py"), str(self.port)], stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, text=True, cwd=ROOT)
        line = await asyncio.wait_for(asyncio.to_thread(self.proc.stdout.readline), 30)
        code = line.split()[-1]
        self.http = aiohttp.ClientSession(self.url, cookie_jar=aiohttp.CookieJar(unsafe=True),
                                          headers={"Origin": self.url, "X-HAM-Request": "1"})
        async with self.http.post("/api/setup", json={"code": code, "password": PW}) as r:
            assert r.status == 200, await r.text()
        return self

    async def get(self, path, status=200, **kw):
        async with self.http.get(path, **kw) as r:
            body = await r.json()
            assert r.status == status, (path, r.status, body)
            return body

    async def post(self, path, body, status=200):
        async with self.http.post(path, json=body) as r:
            out = await r.json()
            assert r.status == status, (path, r.status, out)
            return out

    def kill(self):
        self.proc.kill()
        self.proc.wait()
        self.proc.stdout.close()

    async def stop(self):
        if self.http:
            await self.http.close()
        self.kill()


class Gate:
    """A reverse proxy that wants a code first, and remembers every header it saw."""

    def __init__(self, target: Demo):
        self.target, self.seen, self.key = target, [], "g" * 30
        self.only_code = False  # the server counts the code as the whole sign-in and leaves /healthz open

    async def start(self):
        app = web.Application(client_max_size=50 * 1024 * 1024)
        app.router.add_route("*", "/{path:.*}", self.handle)
        self.http = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar(), auto_decompress=False)
        self.server = TestServer(app)
        await self.server.start_server()
        self.url = f"http://127.0.0.1:{self.server.port}"
        return self

    async def stop(self):
        await self.http.close()
        await self.server.close()

    async def handle(self, request):
        self.seen.append((request.path, dict(request.headers)))
        if request.path == "/__gate/login":
            if request.method == "POST":
                form = await request.post()
                if form.get("totp") == CODE and form.get("k") == "h1":
                    return web.Response(status=303, headers={"Location": "/", "Set-Cookie": f"gate={self.key}; Path=/; Max-Age=3600; HttpOnly"})
                return web.Response(text=PAGE % '<p class="err">Wrong code.</p>', content_type="text/html", status=401)
            return web.Response(text=PAGE % "", content_type="text/html")
        if self.only_code and request.path == "/healthz":
            return web.json_response({"ok": True, "app": config.APP_ID, "api": 1})
        if request.cookies.get("gate") != self.key:
            return web.Response(status=302, headers={"Location": "/__gate/login"})
        if self.only_code and request.path == "/api/login":
            return web.json_response({"signed_in": True, "password_set": True, "setup_needed": False})
        if self.only_code and request.path == "/api/token":
            async with self.http.post(self.target.url + "/api/token", json={"password": PW, "client": "x"}) as r:
                return web.json_response(await r.json())
        headers = {k: v for k, v in request.headers.items() if k.lower() not in ("host", "connection", "upgrade", "content-length", "transfer-encoding")
                   and not k.lower().startswith("sec-websocket")}
        if request.headers.get("Upgrade", "").lower() == "websocket":
            near = web.WebSocketResponse()
            async with self.http.ws_connect(self.target.url + request.path_qs, headers=headers) as far:
                await near.prepare(request)

                async def pump(a, b):
                    async for m in a:
                        if m.type == aiohttp.WSMsgType.TEXT:
                            await b.send_str(m.data)
                    await b.close()
                await asyncio.gather(pump(near, far), pump(far, near), return_exceptions=True)
            return near
        async with self.http.request(request.method, self.target.url + request.path_qs, headers=headers, data=await request.read(), allow_redirects=False) as r:
            out = web.Response(status=r.status, body=await r.read())
            for k in ("Content-Type", "X-Sample-Rate", "X-Voice-Engine"):
                if k in r.headers:
                    out.headers[k] = r.headers[k]
            return out


class Socket:
    def __init__(self, ws):
        self.ws, self.got = ws, []

    async def until(self, want, timeout=25):
        for m in self.got:
            if want(m):
                return m
        async with asyncio.timeout(timeout):
            while True:
                m = json.loads((await self.ws.receive_str()))
                self.got.append(m)
                if want(m):
                    return m


class TwoServers(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.a, self.b = Demo(), Demo()
        self.addAsyncCleanup(self.a.stop)
        self.addAsyncCleanup(self.b.stop)
        await asyncio.gather(self.a.start(), self.b.start())
        self.gate = await Gate(self.b).start()
        self.addAsyncCleanup(self.gate.stop)

    async def add(self, name="Cabin"):
        s = await self.a.post("/api/servers/check", {"url": self.gate.url})
        self.assertEqual((s["step"], s["title"], s["label"], s["digits"]), ("code", "Sign in", "Code", 6))
        s = await self.a.post("/api/servers/code", {"attempt": s["attempt"], "code": "111111"})
        self.assertEqual((s["step"], s["error"]), ("code", "Wrong code."))
        s = await self.a.post("/api/servers/code", {"attempt": s["attempt"], "code": CODE})
        self.assertEqual(s["step"], "password")
        await self.a.post("/api/servers/add", {"attempt": s["attempt"], "password": "wrong", "name": name}, status=403)
        s = await self.a.post("/api/servers/add", {"attempt": s["attempt"], "password": PW, "name": name})
        self.id = s["id"]
        self.atlas, self.nova = f"{self.id}~atlas", f"{self.id}~nova"
        await self.state("online")

    async def state(self, want):
        for _ in range(150):
            got = (await self.a.get("/api/servers"))["servers"][0]["state"]
            if got == want:
                return
            await asyncio.sleep(0.1)
        self.fail(f"{got}, not {want}")

    async def open(self):
        ws = await self.a.http.ws_connect("/ws")
        self.addAsyncCleanup(ws.close)
        return Socket(ws)

    async def test_everything_as_if_on_one_server(self):
        a, b = self.a, self.b
        await self.add()

        # agents: all there, the double names told apart
        boot = await a.get("/api/bootstrap")
        labels = {x["id"]: x["label"] for x in boot["agents"]}
        self.assertEqual(labels, {"default": "Hermes", "atlas": "Atlas", "nova": "Nova", f"{self.id}~default": "Hermes (Cabin)",
                                  self.atlas: "Atlas (Cabin)", self.nova: "Nova (Cabin)"})
        self.assertEqual({x["id"]: x["agents"] for x in boot["servers"]}, {self.id: 3})

        # lists
        s = await a.get("/api/hermes/sessions?profile=all")
        self.assertEqual({x["profile"] for x in s["sessions"]}, set(labels))
        self.assertEqual(s["pinned"][self.atlas], "atlas_1")
        self.assertEqual({x["profile"] for x in (await a.get("/api/cron/jobs"))["jobs"]}, {"atlas", "nova", self.atlas, self.nova})
        self.assertIn(self.atlas, (await a.get("/api/status"))["gateway"]["chat"])
        self.assertIn(self.atlas, [x["id"] for x in (await a.get("/api/manage/profiles"))["profiles"]])
        rows = (await a.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"}))["rows"]
        self.assertTrue(rows)
        await a.get("/api/caps/overview", params={"profile": self.atlas})

        # a conversation: the words go to the other server and nowhere else
        ws = await self.open()
        await ws.ws.send_json({"op": "watch", "nonce": "w", "profile": self.atlas, "session_id": "atlas_1", "after_id": rows[-1]["id"]})
        await ws.until(lambda m: m["type"] == "watch" and m["profile"] == self.atlas and m["attached"])
        await ws.ws.send_json({"op": "send", "nonce": "s1", "profile": self.atlas, "session_id": "atlas_1", "text": "Please approve the watering"})
        self.assertTrue((await ws.until(lambda m: m.get("nonce") == "s1"))["ok"])
        ask = await ws.until(lambda m: m["type"] == "event" and m["event"]["type"] == "approval.request")
        self.assertEqual(ask["profile"], self.atlas)

        # an approval: told as news, answered with a tap, on the right server
        n = (await ws.until(lambda m: m["type"] == "news" and m["notice"]["kind"] == "waiting"))["notice"]
        self.assertEqual((n["profile"], n["title"], n["page"]), (self.atlas, "Atlas (Cabin) needs your answer", f"chats/{self.atlas}/atlas_1"))
        await ws.ws.send_json({"op": "respond", "nonce": "r1", "profile": self.atlas, "session_id": "atlas_1", "kind": "approval",
                               "prompt_id": ask["event"]["payload"]["prompt_id"], "answer": "once"})
        self.assertTrue((await ws.until(lambda m: m.get("nonce") == "r1"))["ok"])
        await ws.until(lambda m: m["type"] == "rows" and m["profile"] == self.atlas and any(r["kind"] == "assistant" for r in m["rows"]))
        n = (await ws.until(lambda m: m["type"] == "news" and m["notice"]["kind"] == "reply"))["notice"]
        self.assertEqual((n["profile"], n["label"], n["session_id"]), (self.atlas, "Atlas (Cabin)", "atlas_1"))
        self.assertIn("Basil and mint", n["text"])
        self.assertEqual([x["kind"] for x in (await a.get("/api/news"))["news"]], ["waiting", "reply"])

        def said(rows):
            return any("approve the watering" in (r.get("text") or "") for r in rows["rows"])
        self.assertTrue(said(await b.get("/api/hermes/messages?profile=atlas&id=atlas_1")))
        self.assertFalse(said(await a.get("/api/hermes/messages?profile=atlas&id=atlas_1")))

        # a call: session, speech to text, and the voice of the other server as sound
        self.assertEqual((await a.post("/api/live/session", {"profile": self.nova}))["profile"], self.nova)
        async with a.http.post("/api/live/transcribe", params={"profile": self.nova}, data=live.silence_wav(1500), headers={"Content-Type": "audio/wav"}) as r:
            self.assertTrue((await r.json())["transcript"], r.status)
        await b.post("/api/settings/fish-key", {"key": "test-key-canary"})
        async with a.http.post("/api/live/speak", json={"profile": self.nova, "text": "Hello"}) as r:
            self.assertEqual((r.status, r.headers["X-Voice-Engine"], r.headers["X-Sample-Rate"]), (200, "fish", "24000"))
            self.assertGreater(len(await r.read()), 50_000)

        # settings: voices belong to the other server, how the agent is shown here does not
        s = await a.post("/api/settings", {"agents": {self.nova: {"label": "Nova by the lake", "fish_voice": "c" * 32}, "nova": {"label": "Nova"}}})
        self.assertEqual((s["agents"][self.nova]["label"], s["agents"][self.nova]["fish_voice"]), ("Nova by the lake", "c" * 32))
        self.assertEqual(s["agents"]["nova"]["fish_voice"], "")
        theirs = (await b.get("/api/settings"))["agents"]["nova"]
        self.assertEqual((theirs["fish_voice"], theirs["custom_label"]), ("c" * 32, ""))
        s = await a.post("/api/settings/speaking", {"profile": self.nova, "style": "brief", "custom": ""})
        self.assertIn(self.nova, s["agents"])
        await a.post("/api/settings", {"order": [self.nova, "atlas"], "agents": {self.atlas: {"hidden": True}}})
        ids = [x["id"] for x in (await a.get("/api/bootstrap"))["agents"]]
        self.assertEqual((ids[:2], self.atlas in ids), ([self.nova, "atlas"], False))
        self.assertIn("atlas", [x["id"] for x in (await b.get("/api/bootstrap"))["agents"]])
        await a.post("/api/prefs", {"key": f"hermes:{self.nova}:nova_1", "kind": "pins", "value": True})

        # pictures
        out = await a.post("/api/agents/picture", {"profile": self.nova, "data_b64": base64.b64encode(PNG).decode()})
        self.assertTrue(out["picture"])
        async with a.http.get("/api/agents/picture", params={"profile": self.nova}) as r:
            self.assertEqual((r.status, r.content_type, await r.read()), (200, "image/png", PNG))
        await a.get("/api/agents/picture?profile=nova", status=404)
        await b.post("/api/agents/picture/remove", {"profile": "nova"})

        # private requests are answered on the server that asked, and still work here
        await a.post("/api/owner-input/respond", {"id": "x" * 24, "profile": self.nova, "action": "cancel"}, status=404)
        await a.post("/api/owner-input/respond", {"id": "x" * 24, "profile": "nova", "action": "cancel"}, status=404)
        await a.post("/api/chat/document", {"profile": "nova", "filename": "a.txt", "data_b64": base64.b64encode(b"hello").decode()})
        await a.post("/api/chat/document", {"profile": self.nova, "filename": "a.txt", "data_b64": base64.b64encode(b"hello").decode()})

    async def test_sign_ins_stay_where_they_belong(self):
        a = self.a
        for url in ("http://example.com", "ftp://example.com", "https://user:pw@example.com", "https://exa mple.com", ""):
            await a.post("/api/servers/check", {"url": url}, status=400)
        s = await a.post("/api/servers/check", {"url": a.url})
        out = await a.post("/api/servers/add", {"attempt": s["attempt"], "password": PW}, status=409)
        self.assertIn("this server itself", out["error"])
        await self.add()
        s = await a.post("/api/servers/check", {"url": self.b.url})  # the same server under another address
        await a.post("/api/servers/add", {"attempt": s["attempt"], "password": PW}, status=409)

        # nothing a client can ask for contains the sign-in; the other server never sees ours
        secret = next(Path(tempfile.gettempdir()).glob(f"ham-demo-*/data/secrets/server_{self.id}.json"))
        kept = json.loads(secret.read_text())
        self.assertEqual((secret.stat().st_mode & 0o777, secret.parent.stat().st_mode & 0o777), (0o600, 0o700))
        for path in ("/api/servers", "/api/bootstrap", "/api/settings", "/api/status", "/api/devices"):
            text = json.dumps(await a.get(path))
            self.assertNotIn(kept["token"], text)
            self.assertNotIn(self.gate.key, text)
        self.assertNotIn(kept["token"], (secret.parent.parent / "servers.json").read_text())
        await a.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"})
        ours = next(iter(a.http.cookie_jar)).value
        for path, headers in self.gate.seen:
            self.assertNotIn(ours, json.dumps(headers), path)
        self.assertNotIn("/api/password", [p for p, _ in self.gate.seen])

        # the checks of this server come first, whichever server a request is for
        body = {"profile": self.atlas, "id": "atlas_2", "title": "x", "confirm": True}
        async with aiohttp.ClientSession(a.url) as stranger:
            async with stranger.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"}) as r:
                self.assertEqual(r.status, 401)
        for h in ({"Origin": "https://evil.example"}, {"X-HAM-Request": "0"}):
            async with a.http.post("/api/hermes/session/rename", json=body, headers=h) as r:
                self.assertEqual(r.status, 403)

        # sign-in, password and server routes are never passed on, and one server does not use another as a relay
        await a.get("/api/devices", params={"profile": self.atlas}, status=400)
        async with a.http.get("/api/bootstrap", headers={servers.HEADER: "1"}) as r:
            self.assertEqual({x["id"] for x in (await r.json())["agents"]}, {"default", "atlas", "nova"})
        async with a.http.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"}, headers={servers.HEADER: "1"}) as r:
            self.assertEqual(r.status, 400)
        async with a.http.post("/api/servers/remove", json={"id": self.id}, headers={servers.HEADER: "1"}) as r:
            self.assertEqual(r.status, 403)

        # removed: gone here, and signed out there
        self.assertIn("Server Hermes", [d["client"] for d in (await self.b.get("/api/devices"))["devices"]])
        await a.post("/api/servers/remove", {"id": self.id})
        self.assertFalse(secret.exists())
        self.assertNotIn("Server Hermes", [d["client"] for d in (await self.b.get("/api/devices"))["devices"]])
        self.assertEqual(len((await a.get("/api/bootstrap"))["agents"]), 3)

    async def test_a_server_that_wants_only_a_code(self):
        self.gate.only_code = True
        s = await self.a.post("/api/servers/check", {"url": self.gate.url})
        self.assertEqual(s["step"], "code")
        s = await self.a.post("/api/servers/code", {"attempt": s["attempt"], "code": CODE})
        self.assertEqual(s["step"], "ready")
        out = await self.a.post("/api/servers/add", {"attempt": s["attempt"], "name": "Boat"})
        await self.state("online")
        await self.a.get("/api/hermes/messages", params={"profile": f"{out['id']}~atlas", "id": "atlas_1"})
        self.gate.key = "n" * 30  # the page forgets us: say so, and one code is enough again
        await self.a.get("/api/hermes/messages", params={"profile": f"{out['id']}~atlas", "id": "atlas_1"}, status=502)
        await self.state("sign_in")
        s = await self.a.post("/api/servers/check", {"id": out["id"]})
        s = await self.a.post("/api/servers/code", {"attempt": s["attempt"], "code": CODE})
        await self.a.post("/api/servers/add", {"attempt": s["attempt"]})
        await self.state("online")

    async def test_an_offline_server_does_not_break_the_rest(self):
        await self.add()
        ws = await self.open()
        await ws.ws.send_json({"op": "watch", "profile": self.atlas, "session_id": "atlas_1", "after_id": 1})
        await ws.until(lambda m: m["type"] == "watch" and m["attached"])
        await self.a.get("/api/hermes/sessions?profile=all")
        self.b.kill()
        await ws.until(lambda m: m["type"] == "watch" and m["profile"] == self.atlas and not m["attached"])
        await self.state("offline")
        boot = await self.a.get("/api/bootstrap")
        self.assertEqual({x["id"]: x.get("up") for x in boot["agents"]}[self.atlas], False)
        self.assertEqual((await self.a.get("/api/status"))["gateway"]["chat"][self.atlas], {"platform": "Cabin", "state": "offline", "at": ""})
        self.assertIn("atlas", {x["profile"] for x in (await self.a.get("/api/hermes/sessions?profile=all"))["sessions"]})
        await self.a.get("/api/settings")
        out = await self.a.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"}, status=502)
        self.assertIn("Cabin", out["error"])
        await ws.ws.send_json({"op": "watch", "profile": "atlas", "session_id": "atlas_1", "after_id": 1})
        await ws.until(lambda m: m["type"] == "watch" and m["profile"] == "atlas" and m["attached"])
        await ws.ws.send_json({"op": "send", "nonce": "x", "profile": "atlas", "session_id": "atlas_1", "text": "Hello"})
        self.assertTrue((await ws.until(lambda m: m.get("nonce") == "x"))["ok"])

        # it comes back, but no longer knows the sign-in: say so, and take a new one without a new code
        self.b.port = int(self.b.url.rsplit(":", 1)[1])
        await self.b.http.close()
        await self.b.start()
        await self.a.post("/api/servers/retry", {})
        await self.state("sign_in")
        self.assertIn("Sign in again", (await self.a.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"}, status=502))["error"])
        s = await self.a.post("/api/servers/check", {"id": self.id})
        self.assertEqual(s["step"], "password")
        await self.a.post("/api/servers/add", {"attempt": s["attempt"], "password": PW})
        await self.state("online")
        await self.a.get("/api/hermes/messages", params={"profile": self.atlas, "id": "atlas_1"})


class Pieces(unittest.IsolatedAsyncioTestCase):
    async def test_redirects_and_web_pages_are_not_followed_or_delivered(self):
        seen = []

        async def other(request):
            seen.append(dict(request.headers))
            return web.json_response({})
        trap = web.Application()
        trap.router.add_route("*", "/{p:.*}", other)
        trap = TestServer(trap)
        await trap.start_server()
        self.addAsyncCleanup(trap.close)

        async def odd(request):
            if request.path == "/to":
                raise web.HTTPFound(f"http://127.0.0.1:{trap.port}/x")
            return web.Response(text="<script>1</script>", content_type="text/html")
        srv = web.Application()
        srv.router.add_route("*", "/{p:.*}", odd)
        srv = TestServer(srv)
        await srv.start_server()
        self.addAsyncCleanup(srv.close)
        r = servers.Remote("s00000001", f"http://127.0.0.1:{srv.port}", "X", "hamt_secret", {"gate": ["v", 9e9]})
        self.addAsyncCleanup(r.close)
        for path in ("/to", "/page"):
            with self.assertRaises(servers.NeedsCode):
                await r.get(path)
        self.assertEqual(seen, [])
        for path in ("//evil.example/x", "https://evil.example/x", "x"):
            with self.assertRaises(servers.ServerError):
                r.address(path)
        self.assertEqual(r.address("/a\\..//evil.example").host, "127.0.0.1")
        for t in ("text/html", "image/svg+xml", "application/javascript", "application/xhtml+xml"):
            self.assertIsNone(servers.SAFE_TYPES.match(t))

    def test_a_server_cannot_speak_for_another(self):
        r = servers.Remote("s00000001", "https://x")
        out = servers.prefix({"profile": "s00000002~jarvis", "rows": [{"profile": "a", "voice": {"id": "f" * 32}}]}, r)
        self.assertEqual(out, {"profile": "s00000001~s00000002~jarvis", "rows": [{"profile": "s00000001~a", "voice": {"id": "s00000001~" + "f" * 32}}]})
        self.assertIsNone(servers.split_ref(out["profile"]))

    def test_addresses(self):
        ok = {"agents.example.com": "https://agents.example.com", "https://a.example:443/x?y": "https://a.example", "http://127.0.0.1:9121/": "http://127.0.0.1:9121",
              "https://A.example:8443": "https://a.example:8443", "http://[::1]:9121": "http://[::1]:9121"}
        for typed, want in ok.items():
            self.assertEqual(servers.parse_address(typed), want)

    def test_forms_that_ask_for_more_than_a_code_are_refused(self):
        self.assertEqual(servers.read_form("https://a/x", PAGE % "")["action"], "https://a/__gate/login")
        for bad in ('<form method="post"><input name="user"><input name="pw" type="password"></form>',
                    '<form method="post" action="https://evil.example/"><input name="code"></form>', '<form><input name="code"></form>'):
            self.assertIsNone(servers.read_form("https://a/x", bad))

    def test_pictures_are_checked(self):
        self.assertEqual(pictures.check(PNG), "png")
        big = PNG[:16] + (5000).to_bytes(4, "big") + PNG[20:]
        for bad in (b"", b"GIF89a" + b"\0" * 40, b"<svg xmlns='http://www.w3.org/2000/svg'/>", big, b"\xff\xd8\xff\xe0", PNG + b"\0" * pictures.MAX_BYTES):
            with self.assertRaises(pictures.PictureError):
                pictures.check(bad)
        jpg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08\x00\x20\x00\x10\x03" + b"\0" * 12
        self.assertEqual(pictures._jpeg_size(jpg), (16, 32))

    def test_jobs_are_told_once_and_not_too_often(self):
        app = {"store": None}
        desk = news.Desk(app)
        job = {"id": "j", "name": "Backup", "profile": "default", "last_run_at": "2026-01-01T07:00:00+00:00", "last_status": "ok"}
        with mock.patch.object(news.cron, "jobs_from_files", lambda: [dict(job)]), \
                mock.patch.object(config, "AGENT_PROFILES", ["default"], create=True), mock.patch.object(config, "PROFILE_LABELS", {"default": "Hermes"}, create=True):
            self.assertEqual(desk._finished_jobs(), [])  # what ran before the start is old
            job["last_run_at"] = "2026-01-02T07:00:00+00:00"
            self.assertEqual([x[:4] for x in desk._finished_jobs()], [("job", "default", "j", "Job finished: Backup")])
            self.assertEqual(desk._finished_jobs(), [])
            job["last_run_at"] = "2026-01-02T07:05:00+00:00"
            self.assertEqual(desk._finished_jobs(), [])  # every five minutes: only when it fails
            job.update(last_run_at="2026-01-02T07:10:00+00:00", last_status="error", last_error="disk full")
            self.assertEqual(desk._finished_jobs(), [("job_failed", "default", "j", "Job failed: Backup", "disk full")])
            job.update(last_run_at="2026-01-03T07:10:00+00:00", last_status="ok", last_run_silent=True)
            self.assertEqual(desk._finished_jobs(), [])


if __name__ == "__main__":
    unittest.main()
