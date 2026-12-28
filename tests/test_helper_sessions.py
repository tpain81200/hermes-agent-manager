"""Automatic helper-agent classification (entrypoint) + launcher labels + overrides.

Fixtures cover every entrypoint and launcher case we know of. Temp files only.
"""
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

HH = str(config.HERMES_HOME)

# (name, project folder, cwd, entrypoint, first prompt, expected helper, expected launcher)
CASES = [
    ("terminal", "-Users-someone", "/Users/someone", "cli", "Replace the entire juliet setup", False, "agent"),
    ("remote control", "-Users-someone", "/Users/someone", "cli", "claude --teleport session_x", False, "agent"),
    ("unknown entrypoint", "-Users-someone", "/Users/someone", "something-new", "hello", False, "agent"),
    ("scripted build", "-Users-someone-app", "/Users/someone/app", "sdk-cli", "# Brief: build an app", True, "agent"),
    ("unattended", "-Users-someone", "/Users/someone", "sdk-cli", "[Unattended run] You are running with no human present", True, "unattended"),
    ("hermes plugin juliet", "-x", f"{HH}/profiles/juliet/plugin-data/claude", "sdk-cli", "do it", True, "profile:juliet"),
    ("hermes plugin default", "-x", f"{HH}/profiles/default/plugin-data/claude", "sdk-cli", "do it", True, "profile:default"),
    ("hermes home", "-x", f"{HH}/plugin-data/claude", "sdk-cli", "do it", True, "hermes"),
    ("compact test", "-tmp-claude-1000-compact-test", "/tmp/claude-1000/compact-test", "sdk-cli", "Remember the word PINEAPPLE. Reply ok.", True, "agent"),
    ("pong test in /tmp", "-tmp-probe-x-proj", "/tmp/probe.x/proj", "sdk-cli", "Reply with exactly the word pong", True, "agent"),
]


def write_session(root: Path, project: str, cwd: str, entrypoint, prompt: str, *, archived=False, lead_lines=0) -> str:
    sid = str(uuid.uuid4())
    d = root / ("archived-projects" if archived else "projects") / project
    d.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({"type": "queue-operation", "operation": "enqueue"})] * lead_lines
    u = {"type": "user", "uuid": str(uuid.uuid4()), "cwd": cwd, "sessionId": sid, "message": {"role": "user", "content": prompt}}
    if entrypoint:
        u["entrypoint"] = entrypoint
    lines.append(json.dumps(u))
    lines.append(json.dumps({"type": "assistant", "uuid": str(uuid.uuid4()), "message": {"content": [{"type": "text", "text": "ok"}]}}))
    f = d / f"{sid}.jsonl"
    f.write_text("\n".join(lines) + "\n")
    os.utime(f, (time.time() - 3600,) * 2)
    return sid


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patches = [mock.patch.object(config, "PROFILES", ["default", "juliet"]), mock.patch.object(config, "PROFILE_LABELS", {"default": "Hermes", "juliet": "Juliet"}), mock.patch.object(ha, "REGISTRY", self.root / "data" / "helper_overrides.json"),
                        mock.patch.object(cs, "running_index", return_value={}),
                        mock.patch.object(cs, "remote_server_alive", return_value=False)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def listing(self):
        return {s["id"]: s for s in cs.list_sessions(self.root / "claude")}


class ClassificationTests(Base):
    def test_every_fixture_case(self):
        ids = {name: write_session(self.root / "claude", proj, cwd, ep, prompt, archived=(i % 3 == 0))
               for i, (name, proj, cwd, ep, prompt, _h, _l) in enumerate(CASES)}
        rows = self.listing()
        for name, _p, _c, ep, _pr, helper, launcher in CASES:
            with self.subTest(name):
                s = rows[ids[name]]
                self.assertEqual(s["entrypoint"], ep)
                self.assertEqual(s["helper"], helper)
                self.assertEqual(s["helper_source"], "auto")
                self.assertEqual(s["launcher"], launcher)
                self.assertEqual(s["launcher_label"], {"profile:default": "Hermes", "profile:juliet": "Juliet"}.get(launcher) or ha.LAUNCHERS[launcher])

    def test_cli_never_helper_by_rule_even_in_helper_looking_folders(self):
        for proj, cwd, prompt in (("-Users-someone-robot", "/Users/someone/robot", "Run today's morning routine"),
                                  ("-tmp-x", "/tmp/x", "[Unattended run] x"),
                                  ("-x", f"{HH}/profiles/juliet/plugin-data/c", "[Second x")):
            write_session(self.root / "claude", proj, cwd, "cli", prompt)
        self.assertFalse(any(s["helper"] for s in self.listing().values()))

    def test_entrypoint_found_after_leading_lines_and_cached(self):
        sid = write_session(self.root / "claude", "-Users-someone", "/Users/someone", "sdk-cli", "x", lead_lines=40)
        self.assertTrue(self.listing()[sid]["helper"])
        f = next((self.root / "claude").rglob(f"{sid}.jsonl"))
        with mock.patch.object(cs.json, "loads", side_effect=AssertionError("re-read")):
            cs.summarize(f)  # unchanged mtime+size: served from the cache

    def test_first_entrypoint_wins(self):
        sid = write_session(self.root / "claude", "-Users-someone", "/Users/someone", "sdk-cli", "x")
        f = next((self.root / "claude").rglob(f"{sid}.jsonl"))
        with f.open("a") as fh:
            fh.write(json.dumps({"type": "user", "entrypoint": "cli", "message": {"content": "later from a terminal"}}) + "\n")
        self.assertEqual(self.listing()[sid]["entrypoint"], "sdk-cli")


class OverrideTests(Base):
    def test_mark_mine_and_helper_and_clear(self):
        auto_h = write_session(self.root / "claude", "-Users-someone-robot", "/Users/someone/robot", "sdk-cli", "x")
        own = write_session(self.root / "claude", "-Users-someone", "/Users/someone", "cli", "x")
        ha.set_override(auto_h, False, True)
        ha.set_override(own, True, False)
        rows = self.listing()
        self.assertEqual((rows[auto_h]["helper"], rows[auto_h]["helper_source"]), (False, "marked"))
        self.assertEqual((rows[own]["helper"], rows[own]["helper_source"]), (True, "marked"))
        self.assertEqual(rows[auto_h]["launcher"], "agent")  # launcher still shown for the record
        ha.set_override(auto_h, True, True)  # back to what the rule says: override removed
        ha.set_override(own, False, False)
        reg = json.loads(ha.REGISTRY.read_text())
        self.assertEqual((reg["helper"], reg["mine"]), ([], []))
        self.assertFalse(list(ha.REGISTRY.parent.glob("*.ham-tmp")))

    def test_web_created_session_is_mine(self):
        sid = write_session(self.root / "claude", "-Users-someone-proj", "/Users/someone/proj", "sdk-cli", "hi from the web")
        self.assertTrue(self.listing()[sid]["helper"])
        ha.mark_mine(sid)
        self.assertFalse(self.listing()[sid]["helper"])

    def test_helper_projects_override(self):
        sid = write_session(self.root / "claude", "-Users-someone-scratch", "/Users/someone/scratch", "cli", "x")
        ha.REGISTRY.parent.mkdir(parents=True, exist_ok=True)
        ha.REGISTRY.write_text(json.dumps({"helper_projects": ["-Users-someone-scratch", "../etc"], "mine": ["bad"]}))
        self.assertEqual(ha.load(), {"helper": [], "mine": [], "helper_projects": ["-Users-someone-scratch"]})
        self.assertTrue(self.listing()[sid]["helper"])


    def test_rejects_bad_ids(self):
        with self.assertRaises(ValueError):
            ha.set_override("../x", True, False)


class ManagerHookTests(unittest.IsolatedAsyncioTestCase):
    async def test_create_calls_on_created(self):
        from server import claude_live as cl
        seen = []
        with tempfile.TemporaryDirectory() as d:
            os.environ["HAM_CC_EXTRA_ROOTS"] = d
            try:
                mgr = cl.ClaudeLiveManager(bin_path=str(Path(__file__).with_name("fake_claude.py")), claude_dir=Path(d),
                                           busy_probe=lambda s, o: None, on_created=lambda sid, cwd: seen.append((sid, str(cwd))))
                st = await mgr.create("clientAAAA1", d)
                await mgr.close()
            finally:
                os.environ.pop("HAM_CC_EXTRA_ROOTS", None)
        self.assertEqual(seen, [(st["sid"], str(Path(d).resolve()))])


if __name__ == "__main__":
    unittest.main()
