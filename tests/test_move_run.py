"""The move from the app: the run around server/platform_move.py, with an invented home and a pretend gateway.
Run: .venv/bin/python -m unittest tests/test_move_run.py"""
import json
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import test_app_platform as base  # noqa: E402
from server import app as appmod, app_platform as ap, auth, config, move_run as mr, platform_move as pm  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402


class Gateway:
    """`hermes gateway ...` on the invented home: running = a gateway.pid of a living process."""

    def __init__(self, home):
        self.home, self.calls, self.installed, self.comes_back = home, [], True, True
        self.up()

    def up(self, connected=True):
        (self.home / "gateway.pid").write_text(json.dumps({"pid": os.getpid()}))
        on = {"juliet:ham": {"state": "connected"}} if connected else {}
        (self.home / "gateway_state.json").write_text(json.dumps({"gateway_state": "running", "active_agents": 0, "platforms": on}))

    def __call__(self, profile, *args):
        if args[0] != "gateway":
            return base.fake_hermes(profile, *args)
        self.calls.append(args[1])
        if args[1] == "service-status":
            return json.dumps({"installed": self.installed})
        if args[1] == "stop":
            (self.home / "gateway.pid").unlink()
        if args[1] == "start":
            self.up(self.comes_back or not (config.profile_home("juliet") / "plugins/ham").exists())
        return ""


class Run(base.Base):
    def setUp(self):
        super().setUp()
        self.gw = Gateway(self.home)
        for p in (mock.patch.object(ap, "_hermes", self.gw), mock.patch.object(config, "ALLOW_WRITES", True),
                  mock.patch.object(mr, "START_S", 1.0), mock.patch.object(mr, "STOP_S", 1.0)):
            p.start()
            self.addCleanup(p.stop)
        self.seed()

    def seed(self):
        key = base.OLD
        for path in (self.home / "state.db", config.profile_home("juliet") / "state.db"):
            con = base.sqlite3.connect(path)
            for sql in (base.ROUTING, *base.TABLES):
                con.execute(sql)
            if path.parent == self.home:
                con.execute("INSERT INTO gateway_routing VALUES ('s', ?, ?, 1)",
                            (key, json.dumps({"session_id": "one", "session_key": key, "platform": "signal"})))
            else:
                con.execute("INSERT INTO sessions (id, source, session_key, chat_type) VALUES ('one', 'signal', ?, 'dm')", (key,))
                con.execute("INSERT INTO messages (session_id, role, content) VALUES ('one', 'user', 'hello')")
            con.commit()
            con.close()
        (config.profile_home("juliet") / ".env").write_text("OTHER=1\nSIGNAL_ACCOUNT=+15550001111\nSIGNAL_HTTP_URL=http://127.0.0.1:1\n")
        jobs = config.profile_home("juliet") / "cron/jobs.json"
        jobs.parent.mkdir(exist_ok=True)
        jobs.write_text(json.dumps({"jobs": [{"id": "j1", "name": "Morning", "deliver": "signal", "prompt": "Send it on Signal"}]}))

    def files(self):
        """What a move may change, as values."""
        out = {}
        for home in (self.home, config.profile_home("juliet")):
            for rel in (".env", "config.yaml", "cron/jobs.json"):
                out[f"{home.name}/{rel}"] = (home / rel).read_text() if (home / rel).exists() else None
            con = base.sqlite3.connect(home / "state.db")
            out[f"{home.name}/db"] = list(con.iterdump())
            con.close()
            out[f"{home.name}/plugin"] = (home / "plugins/ham").exists()
        return out

    def job(self, action="move", **extra):
        return mr.run({"id": "x", "action": action, "source": "signal", "agents": ["juliet"], "state": "running", **extra})

    def test_the_plan_names_what_moves_and_the_jobs_that_still_say_the_old_app(self):
        row = mr.plan("signal", ["juliet"])[0]
        self.assertEqual((row["blocker"], row["conversations"], row["messages"], row["jobs"], row["mentions"], row["env_lines"]),
                         (None, 1, 1, ["Morning"], ["Morning"], 2))
        self.assertIn("romeo has no conversation", mr.plan("signal", ["romeo"])[0]["blocker"])

    def test_move_then_undo(self):
        job = self.job()
        self.assertEqual((job["state"], job.get("error")), ("done", None))
        self.assertEqual([c for c in self.gw.calls if c != "service-status"], ["stop", "start"])
        self.assertIn(pm.MARK + "SIGNAL_ACCOUNT", self.env())
        self.assertEqual(self.job("undo")["state"], "done")
        self.assertNotIn(pm.MARK, self.env())
        self.assertEqual(pm.records(), {})

    def test_a_failure_half_way_puts_everything_back(self):
        before = self.files()

        def half(*a, **k):
            raise pm.MoveError("disk full")
        with mock.patch.object(pm, "_point_app", half), self.assertLogs("ham.move", "ERROR"):
            job = self.job()  # everything else of the move is done by then
        self.assertEqual((job["state"], job["error"]), ("rolled_back", "disk full"))
        self.assertEqual(self.files(), before)
        self.assertEqual(pm.records(), {})
        self.assertTrue(pm.gateway_running())

    def test_hermes_coming_back_without_the_app_puts_everything_back(self):
        before, self.gw.comes_back = self.files(), False
        with self.assertLogs("ham.move", "ERROR"):
            job = self.job()
        self.assertEqual(job["state"], "rolled_back")
        self.assertEqual(self.files(), before)
        self.assertTrue(pm.gateway_running())

    def test_never_while_an_agent_is_working(self):
        state = json.loads((self.home / "gateway_state.json").read_text())
        (self.home / "gateway_state.json").write_text(json.dumps({**state, "active_agents": 1}))
        with self.assertLogs("ham.move", "ERROR"):
            job = self.job()
        self.assertEqual((job["state"], job["error"], job["step"]), ("failed", mr.BUSY, "Nothing was changed."))
        self.assertNotIn("stop", self.gw.calls)

    def test_work_of_any_agent_counts(self):
        con = base.sqlite3.connect(config.profile_home("juliet") / "state.db")
        con.execute("INSERT INTO session_admissions VALUES ('a', 'p', 'one', 'queued')")
        con.commit()
        con.close()
        self.assertEqual(mr.busy(), mr.BUSY)

    def test_a_gateway_the_app_cannot_restart_is_left_alone(self):
        self.gw.installed = False
        self.assertIn("cannot stop and start", mr.unsupported())
        with self.assertLogs("ham.move", "ERROR"):
            self.assertEqual(self.job()["state"], "failed")
        self.assertNotIn("stop", self.gw.calls)

    async def test_the_page_needs_the_owner_and_a_request_of_the_app_itself(self):
        class Quiet(GatewayBridge):
            def start(self):
                pass
        started = []
        with mock.patch.object(appmod, "GatewayBridge", Quiet), mock.patch.object(config, "look_for_tailscale", lambda: None), \
                mock.patch.object(mr, "launch", lambda *a: started.append(a)):
            app = appmod.make_app(1)
            async with TestClient(TestServer(app)) as client:
                app._state["port"] = client.port
                body = {"source": "signal", "agents": ["juliet"], "confirm": True}
                ours = {"Origin": f"http://127.0.0.1:{client.port}", "X-HAM-Request": "1"}
                self.assertEqual((await client.post("/api/platform-move/start", json=body, headers=ours)).status, 401)
                with mock.patch.object(auth, "signed_in", lambda r: True):
                    self.assertEqual((await client.post("/api/platform-move/start", json=body)).status, 403)
                    self.assertEqual((await client.post("/api/platform-move/start", json={**body, "confirm": False}, headers=ours)).status, 400)
                    other = {**body, "source": "ham"}
                    self.assertEqual((await client.post("/api/platform-move/plan", json=other, headers=ours)).status, 400)
                    self.assertEqual(started, [])
                    seen = await (await client.get("/api/platform-move")).json()
                    self.assertTrue(seen["supported"])
                    self.assertEqual([a["id"] for a in seen["agents"][1]["apps"]], ["signal"])
                    self.assertEqual((await client.post("/api/platform-move/start", json=body, headers=ours)).status, 202)
                    self.assertEqual(started, [("move", "signal", ["juliet"])])

    def test_the_run_is_a_process_of_its_own(self):
        env = {"HAM_HERMES_HOME": str(self.home), "HAM_DATA_DIR": str(config.DATA_DIR), "HAM_BACKUP_DIR": str(config.BACKUP_DIR),
               "HAM_HERMES_BIN": "/bin/false"}
        with mock.patch.dict(os.environ, env):
            job = mr.launch("move", "signal", ["juliet"])
            self.assertNotEqual(os.getsid(job["pid"]), os.getsid(0))
            os.waitpid(job["pid"], 0)
        done = mr.read_job()
        self.assertEqual((done["state"], done["step"]), ("failed", "Nothing was changed."))  # /bin/false is no Hermes

    def test_an_ended_run_is_seen_and_can_be_put_back_while_hermes_is_stopped(self):
        before = self.files()
        copies = mr.snapshot(["juliet"])
        pm.move("juliet", "signal")
        gone = subprocess.Popen([sys.executable, "-c", ""])
        gone.wait()
        mr._write_job({"id": "x", "action": "move", "source": "signal", "agents": ["juliet"], "state": "running",
                       "snapshot": str(copies), "pid": gone.pid, "at": time.time()})
        self.assertEqual(mr.read_job()["state"], "interrupted")
        with self.assertLogs("ham.move", "ERROR"):
            self.assertEqual(self.job("recover", snapshot=str(copies))["state"], "failed")  # Hermes is running
        (self.home / "gateway.pid").unlink()
        self.assertEqual(self.job("recover", snapshot=str(copies))["state"], "rolled_back")
        self.assertEqual(self.files(), before)



if __name__ == "__main__":
    unittest.main()
