"""Process manager for interactive Claude Code sessions, driven against tests/fake_claude.py.

Covers: --resume keeps the id (no fork flags), cwd and env scrubbing, the per-tab lock and take-over,
the concurrency cap, busy-elsewhere refusal, idle shutdown, the permission-prompt bridge (allow, deny,
timeout -> deny, never auto-approved), remote-control toggle, fork detection, sub-agent stop,
interrupt, queued-message cancel, image staging and project-folder validation.
"""
import asyncio
import base64
import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import claude_live as cl  # noqa: E402
from server import claude_sessions as cs  # noqa: E402
from server import config  # noqa: E402

FAKE = str(Path(__file__).with_name("fake_claude.py"))
A = "clientAAAA1"
B = "clientBBBB2"


class Env:
    """A throwaway ~/.claude with one saved session whose cwd is a temp project folder."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ham-cc-test-")
        root = Path(self.tmp.name)
        self.claude = root / "claude"
        self.proj_dir = root / "proj"
        self.proj_dir.mkdir()
        self.project = "-" + str(self.proj_dir).strip("/").replace("/", "-")
        (self.claude / "projects" / self.project).mkdir(parents=True)
        (self.claude / "archived-projects" / self.project).mkdir(parents=True)
        self.log = root / "fake.log"
        os.environ["HAM_CC_EXTRA_ROOTS"] = str(root)

    def session(self, archived=False, cwd=None) -> str:
        sid = str(uuid.uuid4())
        d = self.claude / ("archived-projects" if archived else "projects") / self.project
        entry = {"type": "user", "uuid": str(uuid.uuid4()), "cwd": str(cwd or self.proj_dir), "sessionId": sid,
                 "timestamp": "2026-11-30T00:00:00Z", "message": {"role": "user", "content": "hello"}}
        (d / f"{sid}.jsonl").write_text(json.dumps(entry) + "\n")
        return sid

    def received(self) -> list[dict]:
        if not self.log.exists():
            return []
        return [json.loads(l) for l in self.log.read_text().splitlines() if l.strip()]

    def close(self):
        os.environ.pop("HAM_CC_EXTRA_ROOTS", None)
        self.tmp.cleanup()


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.env = Env()
        self.events: list[tuple[str, dict]] = []
        self.alive = {A, B}
        self.busy = None
        self.extra_env = {}
        self.mgr = self.make()

    def make(self, **kw):
        def env_factory():
            base = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""),
                    "HERMES_DASHBOARD_SESSION_TOKEN": "secret", "HAM_PORT": "1", "FAKE_CLAUDE_LOG": str(self.env.log),
                    **self.extra_env}
            e = cl.child_env(base)
            # child_env drops nothing named FAKE_*; keep the stub's switches
            return e
        mgr = cl.ClaudeLiveManager(bin_path=FAKE, claude_dir=self.env.claude, env_factory=env_factory,
                                   busy_probe=lambda sid, ours: self.busy, client_alive=lambda c: c in self.alive, **kw)

        async def listen(sid, msg):
            self.events.append((sid, msg))
        mgr.listeners.add(listen)
        return mgr

    async def asyncTearDown(self):
        await self.mgr.close()
        self.env.close()

    async def wait_for(self, pred, timeout=8.0):
        t0 = time.monotonic()
        while time.monotonic() - t0 < timeout:
            if pred():
                return True
            await asyncio.sleep(0.02)
        self.fail("condition not met in time")

    def evs(self, k):
        return [m["ev"] for _, m in self.events if m.get("type") == "cc" and m["ev"].get("k") == k]

    def results(self):
        return self.evs("result")


class TestResumeAndChat(Base):
    async def test_resume_keeps_id_cwd_and_scrubbed_env(self):
        sid = self.env.session()
        st = await self.mgr.start(sid, A)
        self.assertEqual(st["state"], "ready")
        self.assertEqual(st["owner"], A)
        start = next(x["start"] for x in self.env.received() if "start" in x)
        self.assertIn("--resume", start["argv"])
        self.assertEqual(start["argv"][start["argv"].index("--resume") + 1], sid)
        self.assertNotIn("--fork-session", start["argv"])
        self.assertNotIn("--session-id", start["argv"])
        self.assertIn("--permission-prompt-tool", start["argv"])
        self.assertEqual(start["argv"][start["argv"].index("--permission-mode") + 1], "auto")
        self.assertEqual(os.path.realpath(start["cwd"]), os.path.realpath(self.env.proj_dir))
        self.assertNotIn("HERMES_DASHBOARD_SESSION_TOKEN", start["env_keys"])
        self.assertNotIn("HAM_PORT", start["env_keys"])
        self.assertIsNone(start["scrub"])  # needs bubblewrap on 2.1.x; see child_env
        self.assertEqual(start["umask"], 0o002)  # files Claude creates look like the owner's terminal ones

    async def test_send_streams_items_and_result(self):
        sid = self.env.session()
        r = await self.mgr.send(sid, A, "hi there")  # auto-starts
        self.assertFalse(r["queued"])
        await self.wait_for(lambda: self.results())
        texts = [i["text"] for ev in self.evs("items") for i in ev["items"] if i["kind"] == "assistant"]
        self.assertIn("echo: hi there", texts)
        users = [i for ev in self.evs("items") for i in ev["items"] if i["kind"] == "user"]
        self.assertTrue(any(i["key"].startswith(r["uuid"]) for i in users), "replayed prompt keyed by our uuid")
        streamed = "".join(op.get("text", "") for ev in self.evs("stream") for op in ev["ops"] if op["k"] == "delta")
        self.assertEqual(streamed, "echo: hi there")
        await self.wait_for(lambda: self.mgr.sessions[sid].state == "ready" and self.mgr.sessions[sid].context)
        snap = self.mgr.snapshot(sid)
        self.assertGreater(snap["cost"], 0)
        self.assertEqual(snap["context"]["totalTokens"], 1234)

    async def test_new_session_uses_session_id(self):
        st = await self.mgr.create(A, str(self.env.proj_dir), title="Demo")
        start = next(x["start"] for x in self.env.received() if "start" in x)
        self.assertEqual(start["argv"][start["argv"].index("--session-id") + 1], st["sid"])
        self.assertNotIn("--resume", start["argv"])

    async def test_fork_detected_and_stopped(self):
        self.extra_env = {"FAKE_CLAUDE_FORK": "1"}
        sid = self.env.session()
        await self.mgr.start(sid, A)
        await self.wait_for(lambda: sid not in self.mgr.sessions)
        self.assertTrue(any("different session id" in n["text"] for n in self.evs("note")))

    async def test_crash_on_start_reports_stderr(self):
        self.extra_env = {"FAKE_CLAUDE_CRASH": "1"}
        sid = self.env.session()
        # the stub answers initialize and then dies: the session must not linger
        try:
            await self.mgr.start(sid, A)
        except cl.LiveError:
            pass
        await self.wait_for(lambda: sid not in self.mgr.sessions)


class TestSafety(Base):
    async def test_lock_and_takeover(self):
        sid = self.env.session()
        await self.mgr.start(sid, A)
        with self.assertRaises(cl.LiveError) as e:
            await self.mgr.send(sid, B, "from B")
        self.assertEqual(e.exception.status, 423)
        with self.assertRaises(cl.LiveError):
            await self.mgr.start(sid, B)
        st = await self.mgr.start(sid, B, take=True)
        self.assertEqual(st["owner"], B)
        with self.assertRaises(cl.LiveError):
            await self.mgr.interrupt(sid, A)

    async def test_lock_released_when_tab_goes_away(self):
        sid = self.env.session()
        await self.mgr.start(sid, A)
        self.alive.discard(A)
        r = await self.mgr.send(sid, B, "now B")
        self.assertTrue(r["uuid"])
        self.assertEqual(self.mgr.sessions[sid].owner, B)
        self.mgr.release_client(B)
        self.assertIsNone(self.mgr.sessions[sid].owner)

    async def test_capacity_cap(self):
        self.mgr = self.make(max_sessions=2)
        s1, s2, s3 = self.env.session(), self.env.session(), self.env.session()
        await self.mgr.start(s1, A)
        await self.mgr.start(s2, A)
        with self.assertRaises(cl.LiveError) as e:
            await self.mgr.start(s3, A)
        self.assertEqual(e.exception.status, 429)
        self.assertEqual(len(e.exception.extra["live"]), 2)
        with self.assertRaises(cl.LiveError):
            await self.mgr.create(A, str(self.env.proj_dir))
        await self.mgr.stop(s1, A)
        await self.mgr.start(s3, A)

    async def test_busy_elsewhere_refused(self):
        sid = self.env.session()
        self.busy = {"kind": "process", "pid": 4242, "uptime": 4000, "cwd": str(self.env.proj_dir), "entrypoint": "cli"}
        with self.assertRaises(cl.LiveError) as e:
            await self.mgr.start(sid, A)
        self.assertEqual(e.exception.status, 409)
        self.assertIn("pid 4242", e.exception.message)
        self.assertEqual(e.exception.extra["who"]["pid"], 4242)
        self.assertNotIn(sid, self.mgr.sessions)

    async def test_default_busy_probe_ignores_own_pid(self):
        mgr = cl.ClaudeLiveManager(bin_path=FAKE, claude_dir=self.env.claude)
        sid = self.env.session()
        orig = cs.running_processes
        cs.running_processes = lambda claude_dir=None: [{"pid": 999999, "session_id": sid, "uptime": 10}]
        try:
            self.assertIsNotNone(mgr._default_busy_probe(sid, set()))
            self.assertIsNone(mgr._default_busy_probe(sid, {999999}))
        finally:
            cs.running_processes = orig

    async def test_archived_and_bad_cwd_refused(self):
        with self.assertRaises(cl.LiveError) as e:
            await self.mgr.start(self.env.session(archived=True), A)
        self.assertEqual(e.exception.code, "archived")
        with self.assertRaises(cl.LiveError) as e:
            await self.mgr.start(self.env.session(cwd="/nonexistent/dir"), A)
        self.assertEqual(e.exception.code, "bad_cwd")
        with self.assertRaises(cl.LiveError):
            await self.mgr.start("../../etc", A)

    async def test_idle_shutdown(self):
        self.mgr = self.make(idle_timeout=0.3)
        sid = self.env.session()
        await self.mgr.start(sid, A)
        await self.mgr.reap()
        self.assertIn(sid, self.mgr.sessions, "not idle yet")
        await asyncio.sleep(0.4)
        await self.mgr.reap()
        self.assertNotIn(sid, self.mgr.sessions)
        self.assertEqual(self.mgr.recent_exits[sid]["reason"], "idle")

    async def test_busy_turn_not_reaped(self):
        self.mgr = self.make(idle_timeout=0.1)
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.3)
        self.mgr.sessions[sid].last_activity -= 10
        await self.mgr.reap()
        self.assertIn(sid, self.mgr.sessions, "a running turn is never reaped")

    def test_env_scrub_drops_names_from_hermes_env(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / ".env").write_text("OPENAI_API_KEY=abc\nexport SIGNAL_SECRET = x\n# COMMENTED=1\n")
            old = config.HERMES_HOME
            config.HERMES_HOME = Path(d)
            try:
                env = cl.child_env({"OPENAI_API_KEY": "abc", "SIGNAL_SECRET": "x", "COMMENTED": "keep", "HERMES_X": "1",
                                    "PATH": "/usr/bin", "LANG": "C.UTF-8"})
            finally:
                config.HERMES_HOME = old
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("SIGNAL_SECRET", env)
        self.assertNotIn("HERMES_X", env)
        self.assertEqual(env["COMMENTED"], "keep")
        self.assertTrue(env["PATH"].startswith(str(config.HOME / ".local" / "bin")))
        self.assertNotIn("CLAUDE_CODE_SUBPROCESS_ENV_SCRUB", env)

    def test_project_dir_validation(self):
        with self.assertRaises(cl.LiveError):
            cl.validate_project_dir("relative/path")
        with self.assertRaises(cl.LiveError):
            cl.validate_project_dir("/etc")
        with self.assertRaises(cl.LiveError):
            cl.validate_project_dir(str(self.env.proj_dir / "missing"))
        self.assertEqual(cl.validate_project_dir(str(self.env.proj_dir)), self.env.proj_dir.resolve())
        with self.assertRaises(cl.LiveError):
            cl.validate_project_dir(str(config.CLAUDE_DIR))

    def test_client_id_required(self):
        with self.assertRaises(cl.LiveError):
            cl._check_client("x")
        cl._check_client(A)


class TestApprovals(Base):
    async def test_allow(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "TOOL touch x")
        await self.wait_for(lambda: self.evs("approval"))
        card = self.evs("approval")[0]["card"]
        self.assertEqual(card["tool"], "Bash")
        self.assertIn("touch x", card["input"])
        self.assertEqual(card["reason"], "fake classifier says ask")
        self.assertNotIn("_input", card)
        await asyncio.sleep(0.3)
        self.assertFalse(self.results(), "nothing proceeds without an answer")
        with self.assertRaises(cl.LiveError):
            await self.mgr.respond(sid, B, card["id"], True)  # B does not hold the lock
        await self.mgr.respond(sid, A, card["id"], True)
        await self.wait_for(lambda: self.results())
        self.assertTrue(any(i["text"] == "ran: touch x" for ev in self.evs("items") for i in ev["items"] if i["kind"] == "tool_result"))
        with self.assertRaises(cl.LiveError):
            await self.mgr.respond(sid, A, card["id"], True)  # already answered

    async def test_deny_with_message(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "TOOL rm -rf /")
        await self.wait_for(lambda: self.evs("approval"))
        card = self.evs("approval")[0]["card"]
        await self.mgr.respond(sid, A, card["id"], False, "no thanks")
        await self.wait_for(lambda: self.results())
        res = [i for ev in self.evs("items") for i in ev["items"] if i["kind"] == "tool_result"]
        self.assertTrue(res[0]["is_error"])
        self.assertEqual(res[0]["text"], "no thanks")

    async def test_timeout_denies(self):
        self.mgr = self.make(approval_timeout=0.2)
        sid = self.env.session()
        await self.mgr.send(sid, A, "TOOL curl evil")
        await self.wait_for(lambda: self.evs("approval"))
        await asyncio.sleep(0.3)
        await self.mgr.reap()
        await self.wait_for(lambda: self.results())
        done = self.evs("approval_done")
        self.assertEqual(done[0]["decision"], "deny")
        self.assertEqual(done[0]["by"], "timeout")
        res = [i for ev in self.evs("items") for i in ev["items"] if i["kind"] == "tool_result"]
        self.assertIn("10 minutes", res[0]["text"])

    async def test_unsupported_control_requests_answered_with_error(self):
        sid = self.env.session()
        await self.mgr.start(sid, A)
        s = self.mgr.sessions[sid]
        await s._on_control_request({"request_id": "abc", "request": {"subtype": "hook_callback"}})
        self.assertFalse(s.approvals)


class TestControls(Base):
    async def test_remote_control_toggle(self):
        sid = self.env.session()
        r = await self.mgr.remote_control(sid, A, True)  # starts the process if needed
        self.assertTrue(r["enabled"])
        self.assertEqual(r["session_url"], "https://claude.ai/code/session_fake123")
        self.assertEqual(self.mgr.snapshot(sid)["idle_limit"], self.mgr.remote_idle_timeout)
        r = await self.mgr.remote_control(sid, A, False)
        self.assertFalse(r["enabled"])
        sent = [x for x in self.env.received() if x.get("type") == "control_request" and x["request"]["subtype"] == "remote_control"]
        self.assertEqual([x["request"]["enabled"] for x in sent], [True, False])
        with self.assertRaises(cl.LiveError):
            await self.mgr.remote_control(sid, B, True)

    def test_safe_url(self):
        self.assertIsNone(cl._safe_url("javascript:alert(1)"))
        self.assertIsNone(cl._safe_url("http://claude.ai/x"))
        self.assertIsNone(cl._safe_url('https://x"><script>'))
        self.assertEqual(cl._safe_url("https://claude.ai/code/s"), "https://claude.ai/code/s")

    async def test_subagent_listed_and_stopped(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SUBAGENT")
        await self.wait_for(lambda: self.mgr.sessions[sid].tasks.get("task1", {}).get("total_tokens"))
        t = self.mgr.snapshot(sid)["tasks"][0]
        self.assertEqual((t["status"], t["subagent_type"], t["tool_use_id"]), ("running", "general-purpose", "toolu_sub"))
        await self.mgr.stop_task(sid, A, "task1")
        await self.wait_for(lambda: self.mgr.sessions[sid].tasks["task1"]["status"] == "stopped")
        with self.assertRaises(cl.LiveError):
            await self.mgr.stop_task(sid, A, "nope")

    async def test_interrupt(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.3)
        await self.mgr.interrupt(sid, A)
        await self.wait_for(lambda: self.results())
        self.assertTrue(self.results()[0]["is_error"])
        await self.wait_for(lambda: self.mgr.sessions[sid].state == "ready")

    async def test_queue_and_cancel(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.2)
        r = await self.mgr.send(sid, A, "second")
        self.assertTrue(r["queued"])
        self.assertEqual([q["text"] for q in self.mgr.snapshot(sid)["queue"]], ["second"])
        c = await self.mgr.cancel_queued(sid, A, r["uuid"])
        self.assertTrue(c["cancelled"])
        self.assertEqual(self.mgr.snapshot(sid)["queue"], [])
        await self.mgr.interrupt(sid, A)

    async def test_send_now_on_queued_message(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.2)
        r = await self.mgr.send(sid, A, "second")
        self.assertTrue(r["queued"])
        self.assertTrue(self.mgr.snapshot(sid)["send_now"])
        t0 = time.monotonic()
        out = await self.mgr.send_now(sid, A, r["uuid"])
        self.assertEqual(out["send_now"], "stopped")
        self.assertTrue(out["sent_now"])
        await self.wait_for(lambda: len(self.results()) >= 2)
        self.assertLess(time.monotonic() - t0, 5)  # SLOW would have run 30 s
        texts = [i["text"] for ev in self.evs("items") for i in ev["items"] if i["kind"] == "assistant"]
        self.assertIn("echo: second", texts)

    async def test_send_now_from_composer_sends_then_pushes(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.2)
        out = await self.mgr.send_now(sid, A, text="change of plan")
        self.assertEqual(out["send_now"], "stopped")
        await self.wait_for(lambda: len(self.results()) >= 2)
        texts = [i["text"] for ev in self.evs("items") for i in ev["items"] if i["kind"] == "assistant"]
        self.assertIn("echo: change of plan", texts)
        sent = [x for x in self.env.received() if x.get("request", {}).get("send_now")]
        self.assertEqual(sent[0]["request"]["message_uuid"], out["uuid"])

    async def test_send_now_idle_just_sends(self):
        sid = self.env.session()
        out = await self.mgr.send_now(sid, A, text="hello idle")
        self.assertEqual(out["send_now"], "idle")
        self.assertFalse(out["queued"])
        await self.wait_for(lambda: self.results())
        self.assertFalse([x for x in self.env.received() if x.get("request", {}).get("send_now")])

    async def test_send_now_unknown_message_is_refused(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.2)
        with self.assertRaises(cl.LiveError) as cm:
            await self.mgr.send_now(sid, A, "00000000-0000-0000-0000-000000000000")
        self.assertEqual(cm.exception.code, "gone")
        await self.mgr.interrupt(sid, A)

    async def test_send_now_unsupported_cli_says_so(self):
        self.extra_env = {"FAKE_CLAUDE_NO_SENDNOW": "1"}
        self.mgr = self.make()
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.2)
        r = await self.mgr.send(sid, A, "second")
        self.assertFalse(self.mgr.snapshot(sid)["send_now"])
        with self.assertRaises(cl.LiveError) as cm:
            await self.mgr.send_now(sid, A, r["uuid"])
        self.assertEqual(cm.exception.code, "unsupported")
        self.assertFalse([x for x in self.env.received() if x.get("request", {}).get("send_now")])  # never sent as a Stop
        await self.mgr.interrupt(sid, A)

    async def test_mode_switch(self):
        sid = self.env.session()
        await self.mgr.start(sid, A, mode="default")
        start = next(x["start"] for x in self.env.received() if "start" in x)
        self.assertEqual(start["argv"][start["argv"].index("--permission-mode") + 1], "default")
        await self.mgr.set_mode(sid, A, "auto")
        self.assertEqual(self.mgr.snapshot(sid)["mode"], "auto")
        with self.assertRaises(cl.LiveError):
            await self.mgr.set_mode(sid, A, "bypassPermissions")

    async def test_images(self):
        png = b"\x89PNG\r\n\x1a\n" + b"0" * 100
        h = self.mgr.stage_image(base64.b64encode(png).decode(), "a.png")
        self.assertEqual(h["mime"], "image/png")
        with self.assertRaises(cl.LiveError):
            self.mgr.stage_image(base64.b64encode(b"#!/bin/sh\n").decode())
        with self.assertRaises(cl.LiveError):
            self.mgr.stage_image(base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * (cl.MAX_IMAGE_BYTES + 1)).decode())
        sid = self.env.session()
        await self.mgr.send(sid, A, "look", [h["handle"]])
        await self.wait_for(lambda: self.results())
        texts = [i["text"] for ev in self.evs("items") for i in ev["items"] if i["kind"] == "assistant"]
        self.assertIn("echo: look [1 image]", texts)
        with self.assertRaises(cl.LiveError) as e:
            await self.mgr.send(sid, A, "again", [h["handle"]])  # handles are single-use
        self.assertEqual(e.exception.code, "image_expired")


class TestReviewRegressions(Base):
    async def test_absurdly_nested_json_does_not_wedge_reader(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "DEEP")
        await self.wait_for(lambda: self.results())
        self.assertTrue(self.mgr.sessions[sid].alive)

    async def test_interrupt_clears_queued_messages(self):
        sid = self.env.session()
        await self.mgr.send(sid, A, "SLOW")
        await asyncio.sleep(0.2)
        r = await self.mgr.send(sid, A, "second")
        self.assertTrue(r["queued"])
        await self.mgr.interrupt(sid, A)
        await self.wait_for(lambda: self.results())
        await self.wait_for(lambda: self.mgr.sessions[sid].state == "ready")
        self.assertEqual(self.mgr.snapshot(sid)["queue"], [])
        self.assertFalse(self.mgr.sessions[sid].turn_active)

    async def test_stalled_turn_watchdog(self):
        self.mgr = self.make(idle_timeout=0.1)
        self.mgr.stall_seconds = 0.1
        sid = self.env.session()
        await self.mgr.start(sid, A)
        s = self.mgr.sessions[sid]
        s.turn_active = True
        s.state = "busy"
        s.last_activity -= 5
        await self.mgr.reap()
        self.assertFalse(s.turn_active)
        await self.mgr.reap()  # now plain idle
        self.assertNotIn(sid, self.mgr.sessions)

    async def test_stop_records_reason_not_crash(self):
        sid = self.env.session()
        await self.mgr.start(sid, A)
        await self.mgr.stop(sid, A, reason="stopped from the web")
        self.assertEqual(self.mgr.recent_exits[sid]["reason"], "stopped from the web")

    async def test_images_kept_when_lock_refuses(self):
        sid = self.env.session()
        await self.mgr.start(sid, A)
        h = self.mgr.stage_image(base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"0" * 10).decode())["handle"]
        with self.assertRaises(cl.LiveError):
            await self.mgr.send(sid, B, "x", [h])
        self.assertIn(h, self.mgr.staged)


class TestEntryItems(unittest.TestCase):
    def test_keys_stable_between_stream_and_file(self):
        entry = {"type": "assistant", "uuid": "u-1", "message": {"content": [{"type": "text", "text": "a"},
                                                                               {"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]}}
        keys = [i["key"] for i in cs.entry_items(entry)]
        self.assertEqual(keys, ["u-1:0", "u-1:1"])
        self.assertEqual(cs.entry_items({"type": "user", "message": {"content": "x"}}, fallback_key="l3")[0]["key"], "l3:0")
        img = cs.entry_items({"type": "user", "uuid": "u2", "message": {"content": [{"type": "image"}, {"type": "text", "text": "see"}]}})
        self.assertEqual((img[0]["text"], img[0]["images"]), ("see", 1))

    def test_queued_messages_and_handbacks(self):
        q = cs.entry_items({"type": "attachment", "uuid": "a1", "attachment": {"type": "queued_command", "prompt": "also do X"}})
        self.assertEqual((q[0]["kind"], q[0]["text"], q[0]["key"]), ("user", "also do X", "a1:0"))
        hb = '<agent-message from="abcdef123456">\n[Subagent hand-back] blah. The report follows:\n  done\n  - item\n</agent-message>'
        r = cs.entry_items({"type": "attachment", "uuid": "a2", "attachment": {"type": "queued_command", "prompt": hb}})
        self.assertEqual(r[0]["kind"], "agent_report")
        self.assertEqual(cs.entry_items({"type": "user", "uuid": "u", "message": {"content": hb}})[0]["kind"], "agent_report")
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "s.jsonl"
            f.write_text(json.dumps({"type": "attachment", "attachment": {"type": "queued_command", "prompt": hb}}) + "\n")
            self.assertEqual(cs._handbacks(f), {"agent-abcdef123456": "done\n- item"})


if __name__ == "__main__":
    unittest.main()
