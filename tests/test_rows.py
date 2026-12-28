"""Pass 11: "Remote control: ON" only for a live process that turned it on, and precise in-use refusals."""
import json
import os
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import claude_sessions as cs  # noqa: E402
from server import config  # noqa: E402
from server import helper_agents as ha  # noqa: E402

T0 = time.time() - 4 * 3600


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime(t))


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.running = {}
        self.patches = [mock.patch.object(cs, "running_index", side_effect=lambda claude_dir=None: self.running),
                        mock.patch.object(cs, "remote_server_alive", return_value=True),  # the host runs: must not matter
                        mock.patch.object(config, "BACKUP_DIR", self.root / "backups"), mock.patch.object(config, "APP_DIR", self.root)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def session(self, *, bridge_at=None, mtime=T0, status_line=False) -> tuple[str, Path]:
        sid = str(uuid.uuid4())
        d = self.root / "projects" / "-Users-someone"
        d.mkdir(parents=True, exist_ok=True)
        lines = [{"type": "user", "entrypoint": "cli", "cwd": "/Users/someone", "timestamp": iso(T0 - 600), "message": {"content": "Hermes setup"}}]
        if bridge_at is not None:
            lines.append({"type": "assistant", "timestamp": iso(bridge_at), "message": {"content": [{"type": "text", "text": "ok"}]}})
            if status_line:
                lines.append({"type": "system", "subtype": "bridge_status", "timestamp": iso(bridge_at), "content": "/remote-control is active"})
            lines.append({"type": "bridge-session", "sessionId": sid, "bridgeSessionId": "cse_x"})
        f = d / f"{sid}.jsonl"
        f.write_text("".join(json.dumps(x) + "\n" for x in lines))
        os.utime(f, (mtime, mtime))
        return sid, f

    def row(self, sid):
        return next(s for s in cs.list_sessions(self.root) if s["id"] == sid)


class RemoteTagTests(Base):
    def test_history_only_no_tag_and_not_blocked(self):
        sid, f = self.session(bridge_at=T0, status_line=True)
        r = self.row(sid)
        self.assertTrue(r["remote_control"])     # history is still known (quiet note in the detail view)
        self.assertFalse(r["remote_on"])
        self.assertNotIn("remote_active", r)
        self.assertIsNone(cs.live_blocker(sid, f, self.root))
        cs.rename_session(sid, "-Users-someone", "Hermes setup (renamed)", self.root)

    def test_live_process_that_turned_it_on(self):
        sid, f = self.session(bridge_at=time.time() - 120, mtime=time.time() - 120)
        self.running = {sid: {"pid": 4242, "started_at": time.time() - 600, "uptime": 600, "entrypoint": "cli"}}
        self.assertTrue(self.row(sid)["remote_on"])

    def test_live_process_without_remote_this_run(self):
        sid, f = self.session(bridge_at=T0)  # remote control was used before this process started
        self.running = {sid: {"pid": 4242, "started_at": time.time() - 600, "uptime": 600}}
        self.assertFalse(self.row(sid)["remote_on"])

    def test_no_bridge_at_all(self):
        sid, _ = self.session()
        self.running = {sid: {"pid": 1, "started_at": T0 - 999}}
        self.assertFalse(self.row(sid)["remote_on"])


class BlockerTests(Base):
    def test_process_blocker_message(self):
        sid, f = self.session()
        self.running = {sid: {"pid": 4242, "uptime": 5400, "entrypoint": "cli"}}
        why = cs.live_blocker(sid, f, self.root)
        self.assertIn("pid 4242", why)
        self.assertIn("cli", why)
        self.assertIn("1h 30m", why)
        with self.assertRaises(cs.MoveError) as e:
            cs.delete_session(sid, "-Users-someone", "DELETE", self.root)
        self.assertIn("open in a running claude process (pid 4242", str(e.exception))
        self.assertEqual(e.exception.status, 409)
        self.assertIsNone(cs.live_blocker(sid, f, self.root, ignore_pids={4242}))

    def test_recent_write_blocker_message(self):
        sid, f = self.session(mtime=time.time() - 10)
        why = cs.live_blocker(sid, f, self.root)
        self.assertRegex(why, r"written 1\d s ago")
        self.assertIn("try again in", why)
        with self.assertRaises(cs.MoveError):
            cs.move_session(sid, "-Users-someone", "archive", self.root)
        os.utime(f, (time.time() - 61, time.time() - 61))
        self.assertIsNone(cs.live_blocker(sid, f, self.root))
        cs.move_session(sid, "-Users-someone", "archive", self.root)

    def test_transcript_reports_flags(self):
        sid, _ = self.session(bridge_at=T0)
        t = cs.transcript(sid, claude_dir=self.root)
        self.assertEqual((t["remote_used"], t["remote_on"]), (True, False))


if __name__ == "__main__":
    unittest.main()
