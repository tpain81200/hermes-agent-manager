"""Sign-in (cookie, app token, first-run setup), Settings, chat routing and the ticket connection to the Hermes gateway. Offline."""
import json
import os
import socket
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import app as appmod, auth, config, gateway_ticket, manage, security  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402
from server.hermes_store import HermesStore  # noqa: E402

PW = "correct horse battery"


class QuietBridge(GatewayBridge):
    def start(self):
        pass


class LoginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        for p in (mock.patch.object(auth, "PASSWORD_FILE", self.d / "password.json"), mock.patch.object(auth, "LOGINS_FILE", self.d / "logins.json"),
                  mock.patch.object(config, "HERMES_HOME", self.d / "hermes"), mock.patch.object(config, "public_hosts", lambda: {"mac.example.ts.net"}),
                  mock.patch.object(config, "DATA_DIR", self.d), mock.patch.object(auth, "SETUP_FILE", self.d / "setup_code"), mock.patch.object(config, "look_for_tailscale", lambda: None),
                  mock.patch.object(appmod, "GatewayBridge", QuietBridge)):
            p.start()
            self.addCleanup(p.stop)
        self.app = appmod.make_app(1)
        self.client = TestClient(TestServer(self.app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        self.app._state["port"] = self.client.port
        self.h = {"Origin": f"http://127.0.0.1:{self.client.port}", "X-HAM-Request": "1"}

    async def login(self, pw, **headers):
        return await self.client.post("/api/login", json={"password": pw}, headers={**self.h, **headers})

    async def test_everything_is_closed_without_a_login(self):
        for setup in (False, True):
            if setup:
                auth.set_password(PW)
            for r in self.app.router.routes():
                path = r.resource.canonical if r.resource else ""
                if path in auth.PUBLIC_PATHS or path.startswith("/assets") or r.method == "HEAD":
                    continue
                res = await self.client.request(r.method, path, headers=self.h, allow_redirects=False)
                self.assertEqual(res.status, 302 if path == "/" else 401, (r.method, path))
            res = await self.client.get("/ws", headers={**self.h, "Upgrade": "websocket", "Connection": "Upgrade"})
            self.assertEqual(res.status, 401)

    async def test_pages_answer_after_login(self):
        (self.d / "hermes").mkdir()
        with mock.patch.object(auth, "signed_in", lambda request: True), mock.patch.object(auth, "entry", lambda *a: {"until": 9e9}):
            for path in ("/", "/api/bootstrap", "/api/status", "/api/hermes/sessions?profile=all", "/api/manage/profiles",
                         "/api/manage/system", "/api/claude/running"):
                self.assertEqual((await self.client.get(path)).status, 200, path)

    async def test_no_password_means_no_login(self):
        self.assertEqual((await self.login("")).status, 409)
        self.assertFalse((await (await self.client.get("/api/login")).json())["password_set"])

    async def test_login_logout_and_password_change(self):
        auth.set_password(PW)
        self.assertEqual((await self.login("wrong password")).status, 403)
        r = await self.login(PW)
        self.assertEqual(r.status, 200)
        cookie = r.headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertEqual((await self.client.get("/api/prefs")).status, 200)
        ws = await self.client.ws_connect("/ws", headers=self.h)
        self.assertEqual((await ws.receive_json())["type"], "gateway")
        auth.set_password(PW + "!")  # signs everyone out, open sockets included
        self.assertEqual((await self.client.get("/api/prefs")).status, 401)
        msg = await ws.receive(timeout=10)
        self.assertEqual(ws.close_code, 4401, msg)
        await self.login(PW + "!")
        self.assertEqual((await self.client.get("/api/prefs")).status, 200)
        await self.client.post("/api/logout", json={}, headers=self.h)
        self.assertEqual((await self.client.get("/api/prefs")).status, 401)

    async def test_cookie_is_https_only_on_the_tailscale_name(self):
        auth.set_password(PW)
        r = await self.login(PW, Host="mac.example.ts.net", Origin="https://mac.example.ts.net")
        self.assertEqual(r.status, 200)
        self.assertIn("Secure", r.headers["Set-Cookie"])

    async def test_other_sites_and_hosts_cannot_log_in(self):
        auth.set_password(PW)
        self.assertEqual((await self.login(PW, Origin="https://evil.example")).status, 403)
        self.assertEqual((await self.login(PW, Host="evil.example")).status, 421)

    async def test_guessing_is_paused(self):
        auth.set_password(PW)
        for _ in range(auth.FREE_TRIES):
            self.assertEqual((await self.login("nope nope nope")).status, 403)
        self.assertEqual((await self.login(PW)).status, 429)

    def test_files_hold_no_password_or_cookie(self):
        auth.set_password(PW)
        token = auth.new_login()
        self.assertTrue(auth.valid(token))
        for f in (auth.PASSWORD_FILE, auth.LOGINS_FILE):
            self.assertEqual(f.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(PW, f.read_text())
            self.assertNotIn(token, f.read_text())
        with self.assertRaises(ValueError):
            auth.set_password("short")


    async def test_first_password_needs_the_setup_code(self):
        body = {"code": "wrong", "password": PW}
        self.assertEqual((await self.client.post("/api/setup", json=body, headers=self.h)).status, 403)
        code = auth.setup_code()
        self.assertEqual(auth.SETUP_FILE.stat().st_mode & 0o777, 0o600)
        self.assertEqual((await self.client.post("/api/setup", json={"code": code, "password": "short"}, headers=self.h)).status, 400)
        self.assertEqual((await self.client.post("/api/setup", json={"code": code, "password": PW}, headers=self.h)).status, 200)
        self.assertFalse(auth.SETUP_FILE.exists())
        self.assertEqual((await self.client.get("/api/prefs")).status, 200)
        self.assertEqual((await self.client.post("/api/setup", json={"code": code, "password": PW + "x"}, headers=self.h)).status, 409)

    async def app_token(self, pw=PW):
        r = await self.client.post("/api/token", json={"password": pw, "client": "Test phone"})
        return r.status, await r.json()

    async def test_app_token(self):
        self.assertEqual((await self.app_token())[0], 409)
        auth.set_password(PW)
        self.assertEqual((await self.app_token("no no no no"))[0], 403)
        st, d = await self.app_token()
        self.assertEqual((st, d["token_type"]), (200, "Bearer"))
        self.client.session.cookie_jar.clear()
        h = {"Authorization": f"Bearer {d['token']}"}
        self.assertEqual((await self.client.get("/api/prefs")).status, 401)
        self.assertEqual((await self.client.get("/api/prefs", headers=h)).status, 200)
        self.assertEqual((await self.client.post("/api/settings", json={"name": "Robin"}, headers=h)).status, 200)  # no Origin needed
        for kw in ({"headers": h}, {"protocols": ("ham.v1", f"ham.token.{d['token']}")}):
            ws = await self.client.ws_connect("/ws", **kw)
            self.assertEqual((await ws.receive_json())["type"], "gateway")
            await ws.close()
        rows = (await (await self.client.get("/api/devices", headers=h)).json())["devices"]
        self.assertEqual([(r["client"], r["kind"], r["current"], r["id"]) for r in rows], [("Test phone", "token", True, d["id"])])
        self.assertEqual((await self.client.post("/api/logout", json={}, headers=h)).status, 200)
        self.assertEqual((await self.client.get("/api/prefs", headers=h)).status, 401)

    async def test_a_cookie_and_a_token_do_not_stand_in_for_each_other(self):
        auth.set_password(PW)
        await self.login(PW)
        cookie = next(iter(self.client.session.cookie_jar)).value
        # a bearer header switches the Origin check off, so the cookie sent along must not count
        for tok in ("junk", "", cookie):
            r = await self.client.post("/api/settings", json={"name": "x"}, headers={"Authorization": f"Bearer {tok}", "Origin": "https://evil.example"})
            self.assertEqual(r.status, 401, tok)
        st, d = await self.app_token()
        self.client.session.cookie_jar.clear()
        r = await self.client.get("/api/prefs", headers={"Cookie": f"{auth.COOKIE}={d['token']}"})
        self.assertEqual(r.status, 401)

    async def test_change_password_and_revoke(self):
        auth.set_password(PW)
        await self.login(PW)
        _, d = await self.app_token()
        h = {"Authorization": f"Bearer {d['token']}"}
        r = await self.client.post("/api/devices/revoke", json={"id": d["id"]}, headers=self.h)
        self.assertEqual(r.status, 200)
        self.assertEqual((await self.client.get("/api/prefs", headers=h)).status, 401)
        _, d = await self.app_token()
        self.assertEqual((await self.client.post("/api/password", json={"current": "bad bad bad", "new": PW + "2"}, headers=self.h)).status, 403)
        self.assertEqual((await self.client.post("/api/password", json={"current": PW, "new": PW + "2"}, headers=self.h)).status, 200)
        self.assertEqual((await self.client.get("/api/prefs")).status, 200)
        self.assertEqual((await self.client.get("/api/prefs", headers={"Authorization": f"Bearer {d['token']}"})).status, 401)

    async def test_settings_and_the_fish_key(self):
        from aiohttp import web
        for p in ("default", "profiles/helper"):
            (self.d / "hermes" / p).mkdir(parents=True, exist_ok=True)
        config._found.clear()
        auth.set_password(PW)
        await self.login(PW)
        key, seen = "sk-canary-" + "0" * 20, []

        async def tts(request):
            seen.append(request.headers["Authorization"])
            return web.Response(body=b"\0" * 100, status=200 if request.headers["Authorization"].endswith(key) else 401)

        async def models(request):
            return web.json_response({"items": [{"_id": "a" * 32, "title": "Nice", "languages": ["en"]}, {"_id": "../bad", "title": "x"}]})
        fish = web.Application()
        fish.router.add_post("/v1/tts", tts)
        fish.router.add_get("/model", models)
        srv = TestServer(fish)
        await srv.start_server()
        self.addAsyncCleanup(srv.close)
        from server import live
        bodies = []

        async def post(path, body):
            r = await self.client.post(path, json=body, headers=self.h)
            bodies.append(await r.text())
            return r.status, json.loads(bodies[-1])
        with mock.patch.object(live, "FISH_URL", str(srv.make_url("/v1/tts"))), mock.patch.object(live, "FISH_API", str(srv.make_url("")).rstrip("/")):
            self.assertFalse((await post("/api/settings/fish-test", {}))[1]["ok"])
            st, s = await post("/api/settings/fish-key", {"key": key})
            self.assertEqual((st, s["voice"]["fish_key"]), (200, {"set": True, "source": "app"}))
            f = self.d / "secrets" / "fish_api_key"
            self.assertEqual((f.stat().st_mode & 0o777, f.parent.stat().st_mode & 0o777), (0o600, 0o700))
            self.assertTrue((await post("/api/settings/fish-test", {}))[1]["ok"])
            self.assertEqual(seen, [f"Bearer {key}"])
            v = await (await self.client.get("/api/settings/fish-voices?q=n")).json()
            self.assertEqual([x["id"] for x in v["voices"]], ["a" * 32])
        for path in ("/api/settings", "/api/bootstrap", "/api/status", "/api/prefs", "/api/manage/profiles"):
            bodies.append(await (await self.client.get(path)).text())
        self.assertNotIn("canary", "".join(bodies))
        st, s = await post("/api/settings", {"name": "Robin", "voice": {"engine": "piper"}, "agents": {"helper": {"label": "Second", "hidden": True}}})
        self.assertEqual((st, s["name"], s["voice"]["engine"], s["agents"]["helper"]["label"]), (200, "Robin", "piper", "Second"))
        b = await (await self.client.get("/api/bootstrap")).json()
        self.assertEqual((b["name"], [a["id"] for a in b["agents"]], b["agents"][0]["label"]), ("Robin", ["default"], "Robin"))
        for bad in ({"nope": 1}, {"voice": {"engine": "x"}}, {"agents": {"ghost": {"label": "x"}}}, {"public_hosts": ["a b"]}, {"timezone": "Mars/One"},
                    {"voice": {"fish_voice": "zz"}}, {"voice": {"piper_voice": "../../x"}}, {"name": 5}):
            self.assertEqual((await post("/api/settings", bad))[0], 400, bad)
        self.assertEqual((await post("/api/settings/piper-voice", {"id": "../../etc/passwd"}))[0], 400)
        self.assertEqual((await post("/api/settings/fish-key", {"key": ""}))[1]["voice"]["fish_key"]["set"], False)


class BindTests(unittest.TestCase):
    def test_own_address_is_accepted(self):
        with mock.patch.object(config, "HOST", "192.0.2.5"), mock.patch.object(config, "public_hosts", lambda: set()):
            self.assertTrue(security.host_ok("192.0.2.5:9121", 9121))
        with mock.patch.object(config, "HOST", "0.0.0.0"), mock.patch.object(config, "public_hosts", lambda: set()):
            self.assertFalse(security.host_ok("192.0.2.5:9121", 9121))

    def test_no_public_name_configured(self):
        with mock.patch.object(config, "public_hosts", lambda: set()):
            for h in ("", ":443", "mac.example.ts.net"):
                self.assertFalse(security.host_ok(h, 9121), h)


class ChatRoutingTests(unittest.TestCase):
    DM = "agent:main:slack:dm:T1:D1"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        for p in (mock.patch.object(config, "HERMES_HOME", self.d), mock.patch.object(config, "DATA_DIR", self.d / "data")):
            p.start()
            self.addCleanup(p.stop)
        con = sqlite3.connect(self.d / "state.db")
        con.execute("CREATE TABLE gateway_routing (scope TEXT, session_key TEXT, entry_json TEXT, updated_at REAL)")
        con.execute("CREATE TABLE sessions (id TEXT, source TEXT, chat_type TEXT, session_key TEXT, parent_session_id TEXT, title TEXT, started_at REAL, ended_at REAL)")
        rows = [(self.DM, "main", 5), (self.DM + ":17.1", "thread", 9), ("agent:main:slack:group:T1:C1", "channel", 99), ("agent:main:local:dm:x", "cli", 99)]
        con.executemany("INSERT INTO gateway_routing VALUES ('', ?, ?, ?)", [(k, json.dumps({"session_id": s}), t) for k, s, t in rows])
        con.executemany("INSERT INTO sessions VALUES (?, 'slack', 'dm', ?, NULL, ?, ?, NULL)", [(s, k, s, t) for k, s, t in rows])
        con.commit()
        con.close()

    def conf(self, value):
        (self.d / "config.yaml").write_text(f"platforms: {{slack: {{extra: {{dm_top_level_threads_as_sessions: {value}}}}}}}\n")
        manage._cfg_cache.clear()

    def test_one_session_per_dm(self):
        self.conf("false")
        s = HermesStore()
        self.assertEqual(s.chat_session("default")["id"], "main")
        self.assertEqual(s.routed_ids("default"), {"main", "thread"})

    def test_one_session_per_thread(self):
        self.conf("true")
        self.assertEqual(HermesStore().chat_session("default")["id"], "thread")


class TicketTests(unittest.TestCase):
    def test_mint(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as d, mock.patch.object(config, "HERMES_HOME", Path(d)):
            self.assertFalse(gateway_ticket.available())
            with self.assertRaises(gateway_ticket.TicketError):
                gateway_ticket.mint("interactive")
            srv = socket.socket(socket.AF_UNIX)
            srv.bind(f"{d}/gateway.sock")
            srv.listen()
            seen = []

            def serve():
                for _ in range(3):
                    c, _a = srv.accept()
                    req = json.loads(c.makefile().readline())
                    seen.append(req)
                    res = {"api_origin": "http://127.0.0.1:5555", "instance_id": "i", "served_profiles": [d]} if req["verb"] == "identify" else {"ticket": "tick"}
                    c.sendall(json.dumps({"ok": True, "protocol": 1, "id": 1, "result": res}).encode() + b"\n")
                    c.close()
            os.chmod(f"{d}/gateway.sock", 0o777)
            self.assertFalse(gateway_ticket.available(), "a socket others can open is not trusted")
            os.chmod(f"{d}/gateway.sock", 0o600)
            t = threading.Thread(target=serve)
            t.start()
            self.assertEqual(gateway_ticket.mint("native-http"), ("http://127.0.0.1:5555", "tick"))
            with self.assertRaises(gateway_ticket.TicketError):  # an agent this gateway does not serve
                gateway_ticket.mint("interactive", "other")
            t.join()
            srv.close()
            self.assertEqual(seen[1]["params"]["purpose"], "native-http")
            self.assertEqual(seen[1]["params"]["instance_id"], "i")


class GatewayStatusTests(unittest.TestCase):
    def test_state_file(self):
        import psutil
        with tempfile.TemporaryDirectory() as d, mock.patch.object(config, "HERMES_HOME", Path(d)):
            start = psutil.Process().create_time()
            state = {"pid": os.getpid(), "start_time": manage.proc_ticks(os.getpid()) or int(start * 100), "gateway_state": "running",
                     "platforms": {"slack": {"state": "connected", "updated_at": "2026-01-02T03:04:05+00:00"}}}
            (Path(d) / "gateway_state.json").write_text(json.dumps(state))
            gw = manage.gateway_status()
            self.assertTrue(gw["pid_alive"])
            self.assertLess(abs(gw["uptime"] - (time.time() - start)), 5)
            self.assertEqual(gw["chat"], {"default": {"platform": "slack", "state": "connected", "at": "2026-01-02 03:04:05"}})
            (Path(d) / "gateway_state.json").write_text(json.dumps({**state, "start_time": 5}))
            self.assertFalse(manage.gateway_status()["pid_alive"])


if __name__ == "__main__":
    unittest.main()
