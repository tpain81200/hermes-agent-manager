"""App only: the stand-in for the Signal service, scheduled reports as the agent's words, spoken helper results.
Offline, with invented agents.   Run: .venv/bin/python -m unittest tests/test_channel.py"""
import asyncio
import sys
import tempfile
import time
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

from server import channel, config, hermes_store, news, routes_extra, voice  # noqa: E402

OWNER, OTHER, ACCOUNT = "11111111-2222-3333-4444-555555555555", "99999999-2222-3333-4444-555555555555", "+15550100001"


class ChannelTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for p, account in (("juliet", ACCOUNT), ("romeo", "+15550100002")):
            (home / "profiles" / p).mkdir(parents=True)
            (home / "profiles" / p / ".env").write_text(
                f"SIGNAL_HTTP_URL=http://127.0.0.1:8099/\nSIGNAL_ACCOUNT={account}\nSIGNAL_ALLOWED_USERS={OWNER},*\nSIGNAL_HOME_CHANNEL={OWNER}\n")
        self.home = home
        for p in (mock.patch.object(config, "HERMES_HOME", home), mock.patch.object(config, "CHANNEL_PORT", 8099), mock.patch.object(channel, "WAIT_S", 0)):
            p.start()
            self.addCleanup(p.stop)
        self.rows, self.told = [{"text": "**All** done, see [the list](http://x)."}], []

        async def add(kind, profile, title, text, *, sid):
            self.told.append((kind, profile, text, sid))
        self.app = {"channel_tasks": set(), "browsers": set(), "news": SimpleNamespace(add=add),
                    "store": SimpleNamespace(chat_session=lambda p: {"id": "s1"}, messages=lambda p, s, limit: self.rows)}
        self.c = TestClient(TestServer(channel.make_channel(self.app)))
        await self.c.start_server()
        self.addAsyncCleanup(self.c.close)

    async def rpc(self, method, headers=None, **params):
        r = await self.c.post("/api/v1/rpc", json={"jsonrpc": "2.0", "id": "7", "method": method, "params": {"account": ACCOUNT, **params}},
                              headers={"Host": "127.0.0.1:8099", **(headers or {})})
        return r.status, (await r.json() if r.status == 200 else None)

    async def test_only_the_owner_is_reached(self):
        status, a = await self.rpc("send", recipient=[OWNER], message="All done, see the list")
        self.assertEqual((status, a["id"], a["result"]["results"][0]["type"]), (200, "7", "SUCCESS"))
        for bad in ({"recipient": [OTHER]}, {"recipient": [OWNER, OTHER]}, {"recipient": []}, {"recipient": ["*"]}, {"recipient": OWNER},
                    {"groupId": "g1"}, {"groupId": "g1", "recipient": [OWNER]}, {"recipient": [OWNER], "account": "+15550109999"}):
            self.assertIn("error", (await self.rpc("send", message="x", **bad))[1], bad)
        self.assertIn("error", (await self.rpc("updateProfile"))[1])
        self.assertEqual((await self.rpc("sendTyping", recipient=[OWNER]))[1]["result"], {})

    async def test_web_pages_are_refused(self):
        self.assertEqual((await self.rpc("send", {"Origin": "https://evil.example"}, recipient=[OWNER], message="x"))[0], 403)
        self.assertEqual((await self.rpc("send", {"Host": "evil.example:8099"}, recipient=[OWNER], message="x"))[0], 403)

    async def test_nothing_ever_comes_in(self):
        with mock.patch.object(channel, "KEEPALIVE_S", 0.01):
            r = await self.c.get("/api/v1/events", params={"account": ACCOUNT}, headers={"Host": "127.0.0.1:8099"})
            await self.rpc("send", recipient=[OWNER], message="hello")
            got = b"".join([await r.content.readline() for _ in range(8)])
            r.close()
        self.assertTrue(all(line in (b"", b": nothing") for line in got.split(b"\n")), got)

    async def test_tells_only_what_the_conversation_does_not_show(self):
        async def send(text):
            await self.rpc("send", recipient=[OWNER], message=text)
            await asyncio.gather(*self.app["channel_tasks"])
        await send("All done, see the list")            # stored with Markdown, sent without
        await send("May I? Reply /approve or /deny")    # has a card
        self.assertEqual(self.told, [])
        await send("Gateway online")
        self.assertEqual(self.told, [("reply", "juliet", "Gateway online", "s1")])
        self.app["browsers"] = [SimpleNamespace(watching={("juliet", "s1"): 1})]
        await send("Gateway shutting down")
        self.assertEqual(len(self.told), 1)

    async def test_app_only(self):
        self.assertTrue(channel.app_only())
        env = self.home / "profiles" / "romeo" / ".env"
        env.write_text(env.read_text().replace("8099", "8080"))
        self.assertFalse(channel.app_only())
        with mock.patch.object(config, "CHANNEL_PORT", 0):
            self.assertFalse(channel.app_only())


class ReportTests(unittest.TestCase):
    def test_a_report_is_said_by_the_agent(self):
        r = hermes_store.normalize_row({"id": 5, "role": "user", "content": "[Cron delivery: Morning report]\nNothing new, *all* quiet.", "timestamp": 1.0})
        self.assertEqual((r["role"], r["kind"], r["report"], r["text"]), ("assistant", "assistant", "Morning report", "**Morning report**\n\nNothing new, *all* quiet."))
        r = hermes_store.normalize_row({"id": 6, "role": "user", "content": "What is [Cron delivery: x]\nabout?", "timestamp": 1.0})
        self.assertEqual((r["role"], r["kind"]), ("user", "user"))

    def test_a_report_is_told_once_and_not_as_failed(self):
        job = {"id": "j1", "name": "Morning report", "profile": "juliet", "last_run_at": "2026-01-01T08:00:00+00:00", "last_status": "ok"}
        desk = news.Desk({})
        with mock.patch.object(news.cron, "jobs_from_files", lambda: [dict(job)]), mock.patch.object(news.config, "AGENT_PROFILES", ["juliet"], create=True), \
                mock.patch.object(news.config, "PROFILE_LABELS", {}, create=True):
            self.assertEqual(desk._finished_jobs(), [])
            job.update(last_run_at="2026-01-02T08:00:00+00:00", last_status="delivery_queued")
            self.assertEqual(desk._finished_jobs(), [])
            job["last_status"] = "ok"
            self.assertEqual([x[0] for x in desk._finished_jobs()], ["job"])  # nothing in a conversation: said here
            job["last_run_at"] = "2026-01-03T08:00:00+00:00"
            desk.reports[("juliet", "Morning report")] = time.time()
            self.assertEqual(desk._finished_jobs(), [])
            job.update(last_run_at="2026-01-04T08:00:00+00:00", last_status="delivery_failed")
            self.assertEqual([x[0] for x in desk._finished_jobs()], ["job_failed"])


class SpokenResultTests(unittest.IsolatedAsyncioTestCase):
    async def test_a_helper_result_after_a_voice_note_is_spoken(self):
        said = []

        async def rest(method, path, *, profile, body, timeout):
            said.append(body["text"])
            return {"data_url": "data:audio/mpeg;base64,SUQz"}
        app = {"voice_turns": {"a1": {"at": time.time()}}, "voice_last": {("juliet", "s1"): time.time()}, "voice_seen": deque(maxlen=200),
               "store": SimpleNamespace(messages=lambda *a, **k: []), "bridge": SimpleNamespace(rest=rest), "browsers": set()}
        hook = routes_extra.make_voice_reply_hook(app)

        async def done(admission, text, status="complete"):
            await hook("juliet", "s1", admission, {"text": text, "status": status})
        with mock.patch.object(routes_extra.asyncio, "sleep", mock.AsyncMock()), \
                mock.patch.object(voice, "save", lambda *a, **k: {"id": "v"}):
            await done("a1", "working on it")
            await done("a1", "working on it")   # the same turn, seen by a second watcher
            await done("a2", "the helper found it")
            await done("a3", "stopped", "interrupted")
            app["voice_last"].clear()           # the owner typed something
            await done("a4", "typed answer")
            app["voice_last"][("juliet", "s1")] = time.time() - routes_extra.VOICE_AFTER_S - 1
            await done("a5", "much later")
        self.assertEqual(said, ["working on it", "the helper found it"])


if __name__ == "__main__":
    unittest.main()
