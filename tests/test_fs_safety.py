"""Unit/smoke tests for the file-moving code paths and path validation.

Run:  .venv/bin/python -m unittest discover -s tests -v
Everything happens inside temporary directories; the real ~/.claude and ~/.hermes are never touched.
"""
import json
import os
import sys
import tempfile
import time
import unittest

import psutil
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import claude_sessions as cs  # noqa: E402
from server import config, manage, security  # noqa: E402
from server.fsutil import WriteError, confined  # noqa: E402
from server.redact import redact_text, redact_tree  # noqa: E402

SID = "11111111-2222-3333-4444-555555555555"
SID2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
OLD = time.time() - 3600


def make_session(root: Path, project: str, sid: str, *, with_dir=True, title=None, old=True):
    pdir = root / "projects" / project
    pdir.mkdir(parents=True, exist_ok=True)
    f = pdir / f"{sid}.jsonl"
    lines = [{"type": "user", "message": {"role": "user", "content": "hello there"}, "timestamp": "2026-11-29T10:00:00Z",
              "cwd": "/Users/someone/demo"},
             {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "hi"}]},
              "timestamp": "2026-11-29T10:00:05Z"}]
    if title:
        lines.append({"type": "custom-title", "customTitle": title, "sessionId": sid})
    f.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    if with_dir:
        (pdir / sid / "subagents").mkdir(parents=True)
        (pdir / sid / "subagents" / "agent-x.jsonl").write_text("{}\n")
    if old:
        os.utime(f, (OLD, OLD))
    return f


class ClaudeMoveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "sessions").mkdir()
        self.no_running = mock.patch.object(cs, "running_index", return_value={})
        self.no_running.start()

    def tearDown(self):
        self.no_running.stop()
        self.tmp.cleanup()

    def files(self):
        return sorted(str(p.relative_to(self.root)) for p in self.root.rglob("*") if p.is_file())

    def test_round_trip_moves_file_and_dir(self):
        f = make_session(self.root, "-Users-someone-demo", SID, title="Demo")
        content = f.read_bytes()
        before = len(self.files())
        r = cs.move_session(SID, "-Users-someone-demo", "archive", self.root)
        self.assertTrue(r["ok"] and r["moved_dir"])
        self.assertFalse(f.exists())
        a = self.root / "archived-projects" / "-Users-someone-demo" / f"{SID}.jsonl"
        self.assertEqual(a.read_bytes(), content)
        self.assertTrue((a.parent / SID / "subagents" / "agent-x.jsonl").exists())
        self.assertEqual(len(self.files()), before, "nothing may be deleted")
        listed = {s["id"]: s for s in cs.list_sessions(self.root)}
        self.assertEqual(listed[SID]["state"], "archived")
        self.assertEqual(listed[SID]["title"], "Demo")
        os.utime(a, (OLD, OLD))
        cs.move_session(SID, "-Users-someone-demo", "restore", self.root)
        self.assertEqual(f.read_bytes(), content)
        self.assertTrue((f.parent / SID / "subagents" / "agent-x.jsonl").exists())
        self.assertEqual(len(self.files()), before)

    def test_session_without_sibling_dir(self):
        make_session(self.root, "-p", SID, with_dir=False)
        r = cs.move_session(SID, "-p", "archive", self.root)
        self.assertFalse(r["moved_dir"])

    def test_rejects_bad_ids(self):
        make_session(self.root, "-p", SID)
        for bad in ["../" + SID, "ABCDEF12-2222-3333-4444-555555555555", SID + "x", "", "x" * 36, SID[:-1] + "/", "../../etc/passwd"]:
            with self.assertRaises(cs.MoveError, msg=bad):
                cs.move_session(bad, "-p", "archive", self.root)

    def test_rejects_bad_projects(self):
        make_session(self.root, "-p", SID)
        for bad in ["..", ".", "a/b", "../projects", "-p/..", "", "-p\0", "nonexistent"]:
            with self.assertRaises(cs.MoveError, msg=bad):
                cs.move_session(SID, bad, "archive", self.root)

    def test_rejects_symlinked_project_dir(self):
        outside = self.root / "outside"
        outside.mkdir()
        (outside / f"{SID}.jsonl").write_text("{}\n")
        (self.root / "projects").mkdir()
        os.symlink(outside, self.root / "projects" / "-linked")
        with self.assertRaises(cs.MoveError):
            cs.move_session(SID, "-linked", "archive", self.root)
        self.assertTrue((outside / f"{SID}.jsonl").exists())

    def test_rejects_symlinked_session_file(self):
        outside = self.root / "secret.jsonl"
        outside.write_text("{}\n")
        (self.root / "projects" / "-p").mkdir(parents=True)
        os.symlink(outside, self.root / "projects" / "-p" / f"{SID}.jsonl")
        with self.assertRaises(cs.MoveError):
            cs.move_session(SID, "-p", "archive", self.root)

    def test_refuses_overwrite_file(self):
        make_session(self.root, "-p", SID)
        dst = self.root / "archived-projects" / "-p"
        dst.mkdir(parents=True)
        (dst / f"{SID}.jsonl").write_text("existing\n")
        with self.assertRaises(cs.MoveError) as ctx:
            cs.move_session(SID, "-p", "archive", self.root)
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual((dst / f"{SID}.jsonl").read_text(), "existing\n")
        self.assertTrue((self.root / "projects" / "-p" / f"{SID}.jsonl").exists())

    def test_refuses_overwrite_dir(self):
        make_session(self.root, "-p", SID)
        dst = self.root / "archived-projects" / "-p" / SID
        dst.mkdir(parents=True)
        (dst / "keep.txt").write_text("keep")
        with self.assertRaises(cs.MoveError):
            cs.move_session(SID, "-p", "archive", self.root)
        self.assertTrue((self.root / "projects" / "-p" / f"{SID}.jsonl").exists())
        self.assertEqual((dst / "keep.txt").read_text(), "keep")

    def test_refuses_running(self):
        make_session(self.root, "-p", SID)
        with mock.patch.object(cs, "running_index", return_value={SID: {"pid": 1}}):
            with self.assertRaises(cs.MoveError) as ctx:
                cs.move_session(SID, "-p", "archive", self.root)
        self.assertEqual(ctx.exception.status, 409)

    def test_refuses_recently_written(self):
        make_session(self.root, "-p", SID, old=False)
        with self.assertRaises(cs.MoveError):
            cs.move_session(SID, "-p", "archive", self.root)

    def test_restore_requires_archived_project(self):
        make_session(self.root, "-p", SID)
        with self.assertRaises(cs.MoveError):
            cs.move_session(SID, "-p", "restore", self.root)

    def test_bad_direction(self):
        make_session(self.root, "-p", SID)
        with self.assertRaises(cs.MoveError):
            cs.move_session(SID, "-p", "delete", self.root)

    def test_dir_move_failure_rolls_back_file(self):
        make_session(self.root, "-p", SID)
        real_move = cs._move_noreplace

        def failing(src, dst):
            if Path(src).name == SID:
                raise OSError(5, "simulated")
            return real_move(src, dst)
        with mock.patch.object(cs, "_move_noreplace", side_effect=failing):
            with self.assertRaises(cs.MoveError):
                cs.move_session(SID, "-p", "archive", self.root)
        self.assertTrue((self.root / "projects" / "-p" / f"{SID}.jsonl").exists())
        self.assertFalse((self.root / "archived-projects" / "-p" / f"{SID}.jsonl").exists())
        self.assertTrue((self.root / "projects" / "-p" / SID / "subagents").is_dir())

    def test_renameat2_never_replaces(self):
        a = self.root / "a.txt"; b = self.root / "b.txt"
        a.write_text("A"); b.write_text("B")
        with self.assertRaises(FileExistsError):
            cs._move_noreplace(a, b)
        self.assertEqual(b.read_text(), "B")
        self.assertEqual(a.read_text(), "A")
        c = self.root / "c.txt"
        cs._move_noreplace(a, c)
        self.assertFalse(a.exists())
        self.assertEqual(c.read_text(), "A")

    def test_find_and_transcript(self):
        make_session(self.root, "-p", SID, title="T")
        t = cs.transcript(SID, claude_dir=self.root)
        self.assertEqual(t["title"], "T")
        self.assertEqual([i["kind"] for i in t["items"]], ["user", "assistant"])
        self.assertIsNone(cs.transcript("../" + SID, claude_dir=self.root))
        self.assertIsNone(cs.transcript(SID2, claude_dir=self.root))

    def test_sidecar_title_and_untrusted_content(self):
        f = make_session(self.root, "-p", SID)
        (f.parent / SID / "custom-title.json").write_text(json.dumps({"customTitle": "<script>x</script>"}))
        s = {x["id"]: x for x in cs.list_sessions(self.root)}[SID]
        self.assertEqual(s["title"], "<script>x</script>")  # returned as data; the UI renders it as text


class ProcTests(unittest.TestCase):
    def test_start_time_formats(self):
        t = 1798405072.0
        for text in (time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(t)), time.strftime("%a %b  %d %H:%M:%S %Y", time.gmtime(t))):
            self.assertTrue(cs._start_matches({"procStart": text}, t + 0.4, 1), text)
            self.assertFalse(cs._start_matches({"procStart": text}, t + 90, 1), text)
        self.assertTrue(cs._start_matches({"startedAt": (t + 2) * 1000}, t, 1))
        self.assertFalse(cs._start_matches({"startedAt": (t + 500) * 1000}, t, 1))
        self.assertFalse(cs._start_matches({}, t, 1))

    def test_claude_cmd_detection(self):
        self.assertTrue(cs._is_claude_cmd(["claude", "-p", "x"]))
        self.assertTrue(cs._is_claude_cmd(["/usr/bin/claude"]))
        self.assertTrue(cs._is_claude_cmd(["node", "/opt/x/node_modules/@anthropic-ai/claude-code/cli.js"]))
        self.assertFalse(cs._is_claude_cmd(["bash", "-c", "claude -p hi"]))
        self.assertFalse(cs._is_claude_cmd(["/home/u/.claude/remote/srv/x/server", "--serve"]))

    def test_registry_mismatch_not_trusted(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "sessions").mkdir()
            pid = os.getpid()
            (root / "sessions" / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": SID, "procStart": "1"}))
            later = time.time() + 60  # pretend the process is older than the 15 s transient filter
            with mock.patch.object(cs, "_is_claude_cmd", return_value=True), mock.patch.object(cs.time, "time", return_value=later):
                procs = [p for p in cs.running_processes(root) if p["pid"] == pid]
            self.assertEqual(len(procs), 1)
            self.assertIsNone(procs[0]["session_id"], "start time mismatch must not attribute the session")
            (root / "sessions" / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": SID,
                                                                       "procStart": time.ctime(psutil.Process(pid).create_time())}))
            with mock.patch.object(cs, "_is_claude_cmd", return_value=True):
                procs = [p for p in cs.running_processes(root) if p["pid"] == pid]
            self.assertEqual(procs[0]["session_id"], SID)


class ConfinementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.home = base / "hermes"
        self.outside = base / "elsewhere"
        prof = self.home / "profiles" / "juliet"
        (prof / "skills" / "cat" / "mine").mkdir(parents=True)
        (prof / "skills" / "cat" / "mine" / "SKILL.md").write_text("---\nname: mine\ndescription: d\n---\nbody\n")
        (self.outside / "linked").mkdir(parents=True)
        (self.outside / "linked" / "SKILL.md").write_text("---\nname: linked\n---\nexternal\n")
        os.symlink(self.outside / "linked", prof / "skills" / "cat" / "linked")
        (prof / "memories").mkdir()
        (prof / "memories" / "MEMORY.md").write_text("one\n§\ntwo")
        (prof / "config.yaml").write_text("memory:\n  memory_char_limit: 50\n  user_char_limit: 30\n")
        self.patches = [mock.patch.object(config, "HERMES_HOME", self.home),
                        mock.patch.object(config, "PROFILES", ["juliet"]),
                        mock.patch.object(config, "BACKUP_DIR", base / "backups"),
                        mock.patch.object(config, "APP_DIR", base),
                        mock.patch.object(config, "ALLOW_WRITES", True)]
        for p in self.patches:
            p.start()
        manage._cfg_cache.clear()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_list_marks_symlinked_readonly(self):
        skills = {s["name"]: s for s in manage.list_skills("juliet")}
        self.assertFalse(skills["mine"]["readonly"])
        self.assertTrue(skills["linked"]["readonly"])

    def test_write_through_symlink_refused(self):
        d = manage.read_skill("juliet", "cat/linked/SKILL.md")
        self.assertFalse(d["writable"])
        with self.assertRaises(WriteError):
            manage.write_skill("juliet", "cat/linked/SKILL.md", "hacked", d["sha256"], dry_run=False)
        self.assertIn("external", (self.outside / "linked" / "SKILL.md").read_text())
        with self.assertRaises(WriteError):
            manage.delete_skill("juliet", "cat/linked/SKILL.md", d["sha256"])
        self.assertTrue((self.outside / "linked" / "SKILL.md").exists())

    def test_traversal_refused(self):
        for bad in ["../../../etc/SKILL.md", "/etc/SKILL.md", "cat/../../SKILL.md", "cat/mine/README.md", "cat\\mine\\SKILL.md"]:
            with self.assertRaises(WriteError, msg=bad):
                manage.write_skill("juliet", bad, "x", "0" * 64, dry_run=True)
        with self.assertRaises(WriteError):
            manage.list_skills("../juliet")

    def test_write_skill_atomic_with_backup_and_sha_guard(self):
        rel = "cat/mine/SKILL.md"
        d = manage.read_skill("juliet", rel)
        pv = manage.write_skill("juliet", rel, d["content"] + "more\n", d["sha256"], dry_run=True)
        self.assertIn("+more", pv["diff"])
        with self.assertRaises(WriteError):
            manage.write_skill("juliet", rel, "x", "0" * 64, dry_run=False)  # stale sha
        r = manage.write_skill("juliet", rel, d["content"] + "more\n", d["sha256"], dry_run=False)
        self.assertTrue(r["changed"])
        backups = list((config.BACKUP_DIR).rglob("*SKILL.md"))
        self.assertEqual(len(backups), 1)
        self.assertNotIn("more", backups[0].read_text())

    def test_create_and_delete_moves_to_backup(self):
        r = manage.create_skill("juliet", "cat", "fresh-one", "A test skill", None)
        path = config.HERMES_HOME / "profiles" / "juliet" / "skills" / r["path"]
        self.assertTrue(path.exists())
        with self.assertRaises(WriteError):
            manage.create_skill("juliet", "cat", "fresh-one", "dup", None)
        with self.assertRaises(WriteError):
            manage.create_skill("juliet", "../x", "evil", "d", None)
        with self.assertRaises(WriteError):
            manage.create_skill("juliet", None, "Bad Name", "d", None)
        d = manage.read_skill("juliet", r["path"])
        manage.delete_skill("juliet", r["path"], d["sha256"])
        self.assertFalse(path.exists())
        self.assertTrue(list(config.BACKUP_DIR.rglob("SKILL.md")))

    def test_memory_budget_and_lock(self):
        m = manage.read_memory("juliet")
        self.assertEqual(m["memory"]["chars"], len("one\n§\ntwo"))
        self.assertEqual(m["memory"]["limit"], 50)
        with self.assertRaises(WriteError):
            manage.write_memory("juliet", "memory", "x" * 60, m["memory"]["sha256"], dry_run=False)
        r = manage.write_memory("juliet", "memory", "one\n§\nthree", m["memory"]["sha256"], dry_run=False)
        self.assertTrue(r["ok"])
        with self.assertRaises(WriteError):  # stale sha after the write
            manage.write_memory("juliet", "memory", "again", m["memory"]["sha256"], dry_run=False)
        with self.assertRaises(WriteError):
            manage.write_memory("juliet", "../../x", "a", None, dry_run=True)

    def test_confined_helper(self):
        root = config.HERMES_HOME / "profiles" / "juliet" / "skills"
        confined(root / "cat" / "mine" / "SKILL.md", root)
        with self.assertRaises(WriteError):
            confined(root / "cat" / "linked" / "SKILL.md", root)
        with self.assertRaises(WriteError):
            confined(root / ".." / ".." / "x", root)


class SecurityTests(unittest.TestCase):
    def test_hosts(self):
        with mock.patch.object(config, "public_hosts", lambda: {"mac.example.ts.net"}):
            ok = ["mac.example.ts.net", "MAC.example.ts.net", "mac.example.ts.net:443", "localhost:9121", "127.0.0.1:9121"]
            bad = ["evil.com", "mac.example.ts.net.evil.com", "100.64.0.1:9121", "127.0.0.1:9999", "", None, "127.0.0.1", "localhost",
                   "x.mac.example.ts.net"]
            for h in ok:
                self.assertTrue(security.host_ok(h, 9121), h)
            for h in bad:
                self.assertFalse(security.host_ok(h, 9121), h)

    def test_origins(self):
        with mock.patch.object(config, "public_hosts", lambda: {"mac.example.ts.net"}):
            good = [("https://mac.example.ts.net", "mac.example.ts.net"), ("https://mac.example.ts.net:443", "mac.example.ts.net"),
                    ("http://127.0.0.1:9121", "127.0.0.1:9121"),
                    ("http://localhost:9121", "localhost:9121"),
                    ("https://mac.example.ts.net", "127.0.0.1:9121")]  # a proxy that rewrites Host
            for o, h in good:
                self.assertTrue(security.origin_ok(o, 9121, h), (o, h))
            bad = [("https://evil.com", "mac.example.ts.net"), ("null", "mac.example.ts.net"), (None, "mac.example.ts.net"),
                   ("http://mac.example.ts.net", "mac.example.ts.net"),  # plain http copy of the public host
                   ("http://localhost", "mac.example.ts.net"), ("http://localhost:9121", "mac.example.ts.net"),
                   ("https://mac.example.ts.net.evil.com", "mac.example.ts.net"),
                   ("https://user@mac.example.ts.net", "mac.example.ts.net"), ("javascript:alert(1)", "mac.example.ts.net"),
                   ("http://127.0.0.1:9121", "evil.com"), ("http://127.0.0.1:99999", "127.0.0.1:9121")]
            for o, h in bad:
                self.assertFalse(security.origin_ok(o, 9121, h), (o, h))


class RedactTests(unittest.TestCase):
    def test_redaction(self):
        s = redact_text("Authorization: Bearer abcdefghijklmnop123 HERMES_DASHBOARD_SESSION_TOKEN=xyz ws://h/api/ws?token=SECRET "
                        "call +15551234567 key sk-ant-abcdefghijklmnopqrstuv")
        for leaked in ["abcdefghijklmnop123", "=xyz", "SECRET", "5551234567", "abcdefghijklmnopqrstuv"]:
            self.assertNotIn(leaked, s)
        t = redact_tree({"api_key": "k", "nested": {"password": "p", "ok": "fine"}, "list": [{"token": "t"}]})
        self.assertEqual(t["api_key"], "[REDACTED]")
        self.assertEqual(t["nested"]["password"], "[REDACTED]")
        self.assertEqual(t["nested"]["ok"], "fine")
        self.assertEqual(t["list"][0]["token"], "[REDACTED]")


if __name__ == "__main__":
    unittest.main()
