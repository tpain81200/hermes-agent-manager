"""Up to when each main conversation was read (server/reads.py, POST /api/chat/read), and helpers whose Hermes went away. Offline."""
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from server import app as appmod, auth, config, hermes_store, reads  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402

GONE = 2 ** 22 + 7  # above Linux' and macOS' highest process id


class QuietBridge(GatewayBridge):
    def start(self):
        pass


class ReadTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        (d / "hermes" / "profiles" / "juliet").mkdir(parents=True)
        for p in (mock.patch.object(config, "HERMES_HOME", d / "hermes"), mock.patch.object(config, "DATA_DIR", d / "data"),
                  mock.patch.object(config, "PROFILES", ["juliet"]), mock.patch.object(config, "AGENT_PROFILES", ["juliet"]),
                  mock.patch.object(config, "look_for_tailscale", lambda: None), mock.patch.object(appmod, "GatewayBridge", QuietBridge),
                  mock.patch.object(auth, "signed_in", lambda request: True), mock.patch.object(auth, "entry", lambda *a: {"until": 9e9})):
            p.start()
            self.addCleanup(p.stop)
        self.t = time.time() - 100
        self.con = con = sqlite3.connect(d / "hermes" / "profiles" / "juliet" / "state.db")
        self.addCleanup(con.close)
        con.executescript("""
            CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, chat_type TEXT, parent_session_id TEXT, title TEXT, message_count INTEGER,
                started_at REAL, ended_at REAL, end_reason TEXT, last_activity_at REAL, hidden INTEGER DEFAULT 0, model_config TEXT);
            CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL, tool_calls TEXT,
                tool_name TEXT, tool_call_id TEXT, display_kind TEXT, display_metadata TEXT, active INTEGER DEFAULT 1);
            CREATE TABLE resumable_subagents (subagent_id TEXT, state TEXT, stop_cause TEXT, owner_pid INTEGER, record_json TEXT, updated_at REAL);
            CREATE TABLE async_delegations (delegation_id TEXT, state TEXT, dispatched_at REAL, completed_at REAL, event_json TEXT, task_json TEXT,
                parent_session_id TEXT, origin_session_id TEXT, owner_pid INTEGER);""")
        con.execute("INSERT INTO sessions VALUES ('main','telegram','dm',NULL,'Chat',1,?,NULL,NULL,?,0,NULL)", (self.t, self.t))
        self.say("assistant", "Hello", self.t)
        self.app = appmod.make_app(1)
        self.c = TestClient(TestServer(self.app))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)
        self.app._state["port"] = self.c.port
        self.h = {"Origin": f"http://127.0.0.1:{self.c.port}", "X-HAM-Request": "1"}
        self.told = []

        async def tell(app, msg, own=False):
            self.told.append(msg)
        p = mock.patch.object(appmod, "_broadcast", tell)
        p.start()
        self.addCleanup(p.stop)

    def say(self, role, text, at):
        self.con.execute("INSERT INTO messages (session_id, role, content, timestamp) VALUES ('main',?,?,?)", (role, text, at))
        self.con.commit()

    async def rows(self):
        return {r["id"]: r for r in (await (await self.c.get("/api/hermes/sessions?profile=all")).json())["sessions"]}

    async def read(self, status=200, **body):
        r = await self.c.post("/api/chat/read", json={"profile": "juliet", "session_id": "main", **body}, headers=self.h)
        self.assertEqual(r.status, status)
        return await r.json()

    async def unread(self):
        r = (await self.rows())["main"]
        return r["last_message"]["role"] == "assistant" and r["last_message"]["ts"] > r["read_at"]

    async def test_read_once_read_everywhere(self):
        self.assertFalse(await self.unread())  # an agent seen for the first time
        self.say("assistant", "News", self.t + 10)
        self.assertTrue(await self.unread())
        await self.read(at=self.t + 10)
        self.assertFalse(await self.unread())
        self.assertEqual(self.told, [{"type": "read", "profile": "juliet", "at": self.t + 10}])
        await self.read(at=self.t + 5)  # another device is behind: nothing goes back
        self.assertEqual((len(self.told), await self.unread()), (1, False))
        self.con.execute("UPDATE sessions SET last_activity_at=? WHERE id='main'", (self.t + 60,))  # activity without a message
        self.con.commit()
        self.assertFalse(await self.unread())
        self.say("assistant", "More", self.t + 70)
        self.assertTrue(await self.unread())
        self.assertFalse((await self.read(session_id="other"))["main"])  # not the main conversation
        self.assertTrue(await self.unread())
        await self.read()
        self.assertFalse(await self.unread())

    async def test_bad_requests_and_a_future_time(self):
        for bad in ({"profile": "nobody"}, {"at": "now"}, {"at": True}, {"at": -1}):
            await self.read(400, **bad)
        self.assertLessEqual((await self.read(at=time.time() + 9999))["read_at"], time.time())
        self.assertEqual(oct((config.DATA_DIR / "read.json").stat().st_mode & 0o777), "0o600")

    async def test_a_broken_file_starts_again(self):
        config.DATA_DIR.mkdir(exist_ok=True)
        (config.DATA_DIR / "read.json").write_text("[oops")
        self.assertEqual(reads.load(), {})
        self.assertFalse(await self.unread())

    async def test_a_helper_whose_hermes_went_away_is_not_running(self):
        for i, pid in enumerate((GONE, __import__("os").getpid())):
            self.con.execute("INSERT INTO sessions VALUES (?,'subagent',NULL,'main','Helper',1,?,NULL,NULL,?,0,?)",
                             (f"kid{i}", self.t, self.t + 1, json.dumps({"_subagent_id": f"sa{i}"})))
            self.con.execute("INSERT INTO resumable_subagents VALUES (?,'running',NULL,?,?,?)", (f"sa{i}", pid, json.dumps({"session_id": f"kid{i}"}), self.t))
            self.con.execute("INSERT INTO async_delegations VALUES (?,'running',?,NULL,NULL,NULL,'main',NULL,?)", (f"d{i}", self.t, pid))
        self.con.commit()
        rows = await self.rows()
        self.assertIsNotNone(rows["kid0"]["ended_at"])
        self.assertIsNone(rows["kid1"]["ended_at"])
        status = {k.get("session_id") or k["delegation_id"]: k["status"] for k in hermes_store.subagents_of("juliet", "main")}
        self.assertEqual((status["kid0"] != "running", status["kid1"], status["d0"], status["d1"]), (True, "running", "failed", "running"))


if __name__ == "__main__":
    unittest.main()
