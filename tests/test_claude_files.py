"""Pass 12: cron runs belong to the Cron section (run history per job), not to the Chats list."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import config, cron  # noqa: E402

JOB = {"id": "0123456789ab", "name": "Monday weekly check", "profile": "second"}
OTHER = {"id": "abcdefabcdef", "name": "Monday", "profile": "second"}
T = 1796048560.0  # finish time of a run


def ex(start, end, status="completed", **kw):
    iso = lambda t: __import__("datetime").datetime.fromtimestamp(t).astimezone().isoformat()  # noqa: E731
    return {"status": status, "claimed_at": iso(start - 1), "started_at": iso(start), "finished_at": iso(end) if end else None,
            "delivery_outcome": kw.get("delivery", "delivered"), "error": kw.get("error")}


def sess(sid, title, start, end, reason="cron_complete"):
    return {"id": sid, "title": title, "started_at": start, "ended_at": end, "end_reason": reason, "message_count": 36,
            "estimated_cost_usd": 1.23, "source": "cron"}


class MatchTests(unittest.TestCase):
    def test_title_rules(self):
        self.assertTrue(cron.session_matches_job("Monday weekly check · Nov 30 08:22", JOB))
        self.assertTrue(cron.session_matches_job("Monday weekly check · Nov 30 08:22 #2", JOB))
        self.assertTrue(cron.session_matches_job("cron 0123456789ab", JOB))
        self.assertTrue(cron.session_matches_job("cron 0123456789ab a1b2c3", JOB))
        self.assertFalse(cron.session_matches_job("Monday weekly checkup · Nov 30 08:22", JOB))
        self.assertFalse(cron.session_matches_job("Something else", JOB))
        long = {"id": "x1", "name": "A " + "very " * 20 + "long job name"}
        self.assertTrue(cron.session_matches_job(cron.title_base(long) + " · Dec 01 09:00", long))

    def test_job_for_session_prefers_the_longest_name(self):
        self.assertEqual(cron.job_for_session("second", "Monday weekly check · Nov 30 08:22", [OTHER, JOB])["id"], JOB["id"])
        self.assertEqual(cron.job_for_session("second", "Monday · Nov 30 08:22", [OTHER, JOB])["id"], OTHER["id"])
        self.assertIsNone(cron.job_for_session("juliet", "Monday weekly check · Nov 30 08:22", [JOB]))


class MergeTests(unittest.TestCase):
    def test_real_shape_one_run(self):
        runs = cron.merge_runs(JOB, [ex(T - 1335, T)], [{"file": "2026-11-30_08-22-40.md", "mtime": T, "preview": "The Second weekly check…", "status": None}],
                               [sess("local-07a8", "Monday weekly check · Nov 30 08:22", T - 1335.1, T - 2)])
        self.assertEqual(len(runs), 1)
        r = runs[0]
        self.assertEqual((r["status"], r["delivery"], r["session_id"], r["output_file"]), ("completed", "delivered", "local-07a8", "2026-11-30_08-22-40.md"))
        self.assertAlmostEqual(r["duration_s"], 1335, delta=1)
        self.assertTrue(r["preview"].startswith("The Second"))

    def test_unpaired_pieces_and_order(self):
        runs = cron.merge_runs(JOB,
                               [ex(T - 100, T, status="failed", error="boom"), ex(T + 86000, None, status="running")],
                               [{"file": "old.md", "mtime": T - 7 * 86400, "preview": "last week", "status": "ok"}],
                               [sess("s-old2", "Monday weekly check · Nov 16 08:20", T - 14 * 86400 - 60, T - 14 * 86400),
                                sess("s-other", "Some other job · Nov 30 08:22", T - 100, T)],
                               jobs=[JOB, {"id": "o1", "name": "Some other job", "profile": "second"}])
        self.assertEqual([r["status"] for r in runs], ["running", "failed", "ok", "complete"])
        self.assertEqual(runs[1]["error"], "boom")
        self.assertNotIn("session_id", runs[1])          # same moment, but it is another job's run
        self.assertEqual(runs[3]["session_id"], "s-old2")  # a session with no execution row still lists
        self.assertIsNone(runs[0]["duration_s"])

    def test_renamed_run_pairs_by_start_time(self):
        runs = cron.merge_runs(JOB, [ex(T - 1335, T)], [], [sess("renamed", "My notes on the weekly check", T - 1330, T - 2)])
        self.assertEqual(runs[0]["session_id"], "renamed")
        far = cron.merge_runs(JOB, [ex(T - 1335, T)], [], [sess("unrelated", "Chat about pizza", T - 900, T - 2)])
        self.assertNotIn("session_id", far[0])

    def test_machine_sources(self):
        self.assertIn("cron", cron.MACHINE_SOURCES)
        self.assertIn("oneshot", cron.MACHINE_SOURCES)
        self.assertNotIn("slack", cron.MACHINE_SOURCES)
        self.assertNotIn("subagent", cron.MACHINE_SOURCES)  # sub-agents follow their parent instead


class OutputPreviewTests(unittest.TestCase):
    def test_response_after_a_long_prompt(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            out = home / "cron" / "output" / JOB["id"]
            out.mkdir(parents=True)
            prompt = "x" * 9000 + "\n## Response (quoted in the prompt, not the real one)\n"
            (out / "2026-11-30_08-22-40.md").write_text(f"# Cron Job: Monday weekly check\n\n**Status:** ok\n\n## Prompt\n\n{prompt}\n## Response\n\nAll 12 checks passed this week.\n")
            with mock.patch.object(config, "profile_home", lambda p: home), mock.patch.object(config, "PROFILES", ["second"]):
                rows = cron.list_outputs("second", JOB["id"])
        self.assertEqual(rows[0]["preview"], "All 12 checks passed this week.")
        self.assertEqual(rows[0]["status"], "ok")


class ApiFlagTests(unittest.IsolatedAsyncioTestCase):
    async def test_sessions_api_flags_machine_runs_and_links_the_job(self):
        from aiohttp.test_utils import TestClient, TestServer
        from server import app as appmod
        rows = [{"id": "local-1", "profile": "default", "source": "cron", "title": "Monday weekly check · Nov 30 08:22", "last_at": T},
                {"id": "sub-1", "profile": "default", "source": "subagent", "parent_session_id": "local-1", "last_at": T},
                {"id": "sig-1", "profile": "default", "source": "slack", "last_at": T}]
        signed_in = mock.patch.object(appmod.auth, "signed_in", lambda request: True)
        signed_in.start()
        self.addCleanup(signed_in.stop)
        app = appmod.make_app(9122)
        with mock.patch.object(appmod.HermesStore, "list_sessions", lambda self, p, **kw: [dict(r) for r in rows if r["profile"] == p]), \
                mock.patch.object(appmod.HermesStore, "chat_session", lambda self, p, chat=None: None), \
                mock.patch.object(cron, "jobs_from_files", lambda: [{**JOB, "profile": "default"}, OTHER]), \
                mock.patch.object(appmod, "_live_running", mock.AsyncMock(return_value={})):
            async with TestClient(TestServer(app)) as c:
                r = await c.get("/api/hermes/sessions?profile=all", headers={"Host": "localhost:9122"})
                data = await r.json()
        by = {s["id"]: s for s in data["sessions"]}
        self.assertTrue(by["local-1"]["machine"])
        self.assertEqual(by["local-1"]["cron_job"], {"id": JOB["id"], "name": JOB["name"], "profile": "default"})
        self.assertFalse(by["sub-1"]["machine"])   # hidden with its parent by the list, not on its own
        self.assertFalse(by["sig-1"]["machine"])


if __name__ == "__main__":
    unittest.main()
