"""Unit tests for the follow-up features: sub-agents, cron helpers, hub identifiers, voice store, prefs keys.
All data lives in temp dirs; real Hermes/Claude data is never touched.   Run: .venv/bin/python -m unittest discover -s tests
"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import claude_sessions as cs  # noqa: E402
from server import config, cron, voice  # noqa: E402
from server import hermes_store  # noqa: E402
from server.app import PREF_KEY_RE  # noqa: E402
from server.routes_extra import normalize_identifier  # noqa: E402

SID = "11111111-2222-3333-4444-555555555555"


class HubIdentifierTests(unittest.TestCase):
    def test_accepts(self):
        self.assertEqual(normalize_identifier("official/productivity/foo"), "official/productivity/foo")
        self.assertEqual(normalize_identifier("https://github.com/acme/skills/tree/main/tools/pdf"), "acme/skills/tools/pdf")
        self.assertEqual(normalize_identifier("https://github.com/acme/skills/blob/main/tools/pdf/SKILL.md"), "acme/skills/tools/pdf")
        self.assertEqual(normalize_identifier("https://example.com/x/SKILL.md"), "https://example.com/x/SKILL.md")
        self.assertEqual(normalize_identifier("skills-sh/openclaw/openclaw/weather"), "skills-sh/openclaw/openclaw/weather")

    def test_rejects(self):
        for bad in ["", "http://example.com/SKILL.md", "https://user:pw@github.com/a/b", "https://example.com/x.txt",
                    "https://example.com/SKILL.md?x=1", "../../etc", "a b", "javascript:alert(1)", "x" * 400,
                    "https://github.com/onlyowner"]:
            self.assertIsNone(normalize_identifier(bad), bad)


class CronTests(unittest.TestCase):
    def test_describe(self):
        cases = {"0 8 * * 1": "Every Monday at 8 am", "30 14 * * 1,3,5": "Every Mon, Wed, Fri at 2:30 pm",
                 "0 9 * * 1-5": "Weekdays at 9 am", "*/15 * * * *": "Every 15 minutes", "0 7 1 * *": "Monthly on the 1st at 7 am",
                 "0 0 * * *": "Every day at 12 am", "0 8,17 * * *": "Every day at 8 am and 5 pm"}
        for expr, want in cases.items():
            self.assertEqual(cron.describe_cron(expr), want, expr)
        for odd in ["0 0 1 1 *", "@reboot", "0 9 * * 1 2099", "5-10 * * * *"]:
            self.assertIsNone(cron.describe_cron(odd), odd)
        self.assertEqual(cron.describe_schedule({"kind": "interval", "minutes": 120}, None, None), "Every 2 hours")

    def test_output_confinement(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            out = home / "profiles" / "juliet" / "cron" / "output" / "abc123"
            out.mkdir(parents=True)
            (out / "2026-11-30_08-00-00.md").write_text("# Cron Job: x\n\n## Response\n\nhello token=SECRETVALUE\n")
            (out / "notes.txt").write_text("nope")
            outside = home / "elsewhere"; outside.mkdir()
            os.symlink(outside, home / "profiles" / "juliet" / "cron" / "output" / "linked")
            with mock.patch.object(config, "HERMES_HOME", home), mock.patch.object(config, "PROFILES", ["juliet"]):
                runs = cron.list_outputs("juliet", "abc123")
                self.assertEqual([r["file"] for r in runs], ["2026-11-30_08-00-00.md"])
                text = cron.read_output("juliet", "abc123", "2026-11-30_08-00-00.md")
                self.assertNotIn("SECRETVALUE", text)
                self.assertIsNone(cron.read_output("juliet", "abc123", "notes.txt"))
                self.assertIsNone(cron.read_output("juliet", "abc123", "../../x.md"))
                self.assertIsNone(cron.read_output("juliet", "../x", "2026-11-30_08-00-00.md"))
                self.assertEqual(cron.list_outputs("juliet", "linked"), [])
                self.assertEqual(cron.list_outputs("nope", "abc123"), [])


class VoiceStoreTests(unittest.TestCase):
    def test_save_list_and_serve(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(voice, "VOICE_DIR", Path(d)), mock.patch.object(voice, "INDEX", Path(d) / "index.jsonl"):
                text = voice.voice_text("hello there")
                self.assertTrue(text.startswith('"hello there"'))
                e = voice.save("in", "juliet", "s1", b"OggS" + b"\0" * 2000, "audio/ogg;codecs=opus", text=text, transcript="hello there")
                self.assertEqual(e["mime"], "audio/ogg")
                voice.update(e["id"], duration=3.2)
                got = voice.entries("juliet", "s1")
                self.assertEqual(len(got), 1)
                self.assertEqual(got[0]["duration"], 3.2)
                self.assertEqual(got[0]["text_key"], voice.text_key(text))
                self.assertEqual(voice.entries("second", "s1"), [])
                path, mime = voice.file_for(e["id"])
                self.assertEqual(mime, "audio/ogg")
                self.assertTrue(path.is_file())
                for bad in ["../index", "x" * 32, e["id"] + ".ogg", ""]:
                    self.assertIsNone(voice.file_for(bad), bad)
                with self.assertRaises(ValueError):
                    voice.save("in", "juliet", "s1", b"x", "text/html", text="t")
                with self.assertRaises(ValueError):
                    voice.save("in", "juliet", "s1", b"", "audio/webm", text="t")

    def test_data_url(self):
        audio, mime = voice.decode_data_url("data:audio/mpeg;base64,SUQz")
        self.assertEqual((audio, mime), (b"ID3", "audio/mpeg"))
        with self.assertRaises(ValueError):
            voice.decode_data_url("https://x")


class ClaudeSubagentTests(unittest.TestCase):
    def test_listing_status_and_transcript(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            pdir = root / "projects" / "-p"
            sub = pdir / SID / "subagents"
            sub.mkdir(parents=True)
            parent = pdir / f"{SID}.jsonl"
            parent.write_text("\n".join(json.dumps(x) for x in [
                {"type": "user", "message": {"content": "go"}, "timestamp": "2026-11-29T10:00:00Z"},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_A", "content": "final answer A"}]}},
                {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "toolu_B", "content": "boom", "is_error": True}]}},
            ]) + "\n")

            def agent(aid, meta, lines):
                (sub / f"{aid}.meta.json").write_text(json.dumps(meta))
                (sub / f"{aid}.jsonl").write_text("\n".join(json.dumps(x) for x in lines) + "\n")
            line_u = {"type": "user", "isSidechain": True, "message": {"content": "Find the thing"}, "timestamp": "2026-11-29T10:00:01Z"}
            line_a = {"type": "assistant", "isSidechain": True, "message": {"content": [{"type": "text", "text": "working"}]}}
            agent("agent-aaaaaa1", {"agentType": "x", "description": "done one", "toolUseId": "toolu_A", "finished": True}, [line_u, line_a])
            agent("agent-bbbbbb2", {"agentType": "x", "description": "failed one", "toolUseId": "toolu_B"}, [line_u])
            agent("agent-cccccc3", {"agentType": "x", "description": "bg live", "toolUseId": "toolu_C", "requestShape": "background"}, [line_u, line_a])
            (sub / "evil.jsonl").write_text("{}\n")
            os.symlink(parent, sub / "agent-dddddd4.jsonl")
            with mock.patch.object(cs, "running_index", return_value={SID: {"pid": 1}}):
                rows = {r["agent_id"]: r for r in cs.list_subagents(SID, root)}
            self.assertEqual(set(rows), {"agent-aaaaaa1", "agent-bbbbbb2", "agent-cccccc3"})
            self.assertEqual(rows["agent-aaaaaa1"]["status"], "finished")
            self.assertEqual(rows["agent-aaaaaa1"]["summary"], "final answer A")
            self.assertEqual(rows["agent-bbbbbb2"]["status"], "failed")
            self.assertEqual(rows["agent-cccccc3"]["status"], "running")
            self.assertEqual(rows["agent-cccccc3"]["goal"], "Find the thing")
            with mock.patch.object(cs, "running_index", return_value={}):
                self.assertEqual({r["agent_id"]: r["status"] for r in cs.list_subagents(SID, root)}["agent-cccccc3"], "stopped")
                t = cs.subagent_transcript(SID, "agent-aaaaaa1", root)
                self.assertEqual([i["kind"] for i in t["items"]], ["user", "assistant"])
                for bad in ["agent-dddddd4", "../x", "evil", "agent-zzz"]:
                    self.assertIsNone(cs.subagent_transcript(SID, bad, root), bad)
                self.assertEqual(cs.list_sessions(root)[0]["subagent_count"], 4)  # count includes the symlink name; it is never read


class HermesSubagentTests(unittest.TestCase):
    def test_subagents_of(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            prof = home / "profiles" / "second"
            prof.mkdir(parents=True)
            con = sqlite3.connect(prof / "state.db")
            con.executescript("""
                CREATE TABLE sessions (id TEXT, source TEXT, parent_session_id TEXT, title TEXT, started_at REAL, ended_at REAL,
                  end_reason TEXT, message_count INT, model TEXT, model_config TEXT, last_activity_at REAL, tool_call_count INT);
                CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, tool_name TEXT);
                CREATE TABLE resumable_subagents (subagent_id TEXT, state TEXT, stop_cause TEXT, owner_pid INT, record_json TEXT, updated_at REAL);
            """)
            con.execute("INSERT INTO sessions VALUES ('c1','subagent','p1','Subagent: a',1,2,'agent_close',5,'opus',?,2,1)", (json.dumps({"_subagent_id": "sa-1"}),))
            con.execute("INSERT INTO sessions VALUES ('c2','subagent','p1','Subagent: b',1,2,'agent_close',5,'opus',?,2,1)", (json.dumps({"_subagent_id": "sa-2"}),))
            con.execute("INSERT INTO sessions VALUES ('c3','subagent','p1','Subagent: c',1,NULL,NULL,5,'opus',?,2,1)", (json.dumps({"_subagent_id": "sa-3"}),))
            con.execute("INSERT INTO sessions VALUES ('x9','subagent','other','Subagent: z',1,2,'agent_close',5,'opus','{}',2,1)")
            con.execute("INSERT INTO resumable_subagents VALUES ('sa-1','completed',NULL,NULL,?,1)", (json.dumps({"goal": "G1", "context": "C1", "session_id": "c1", "owners": ["p1"]}),))
            con.execute("INSERT INTO resumable_subagents VALUES ('sa-2','resumable','gateway_shutdown',NULL,?,1)", (json.dumps({"goal": "G2", "session_id": "c2", "outcome": "interrupted"}),))
            con.execute("INSERT INTO resumable_subagents VALUES ('sa-3','running',NULL,?,?,1)", (os.getpid(), json.dumps({"goal": "G3", "session_id": "c3"})))
            con.execute("INSERT INTO messages (session_id, role, content, tool_name) VALUES ('p1','tool',?,'delegate_task')",
                        (json.dumps({"results": [{"subagent_id": "sa-1", "status": "completed", "summary": "S1"}]}),))
            con.commit(); con.close()
            with mock.patch.object(config, "HERMES_HOME", home):
                rows = {r["session_id"]: r for r in hermes_store.subagents_of("second", "p1")}
                self.assertEqual(set(rows), {"c1", "c2", "c3"})
                self.assertEqual((rows["c1"]["status"], rows["c1"]["summary"], rows["c1"]["context"]), ("finished", "S1", "C1"))
                self.assertEqual(rows["c2"]["status"], "interrupted")
                self.assertEqual(rows["c3"]["status"], "running")
                self.assertEqual(hermes_store.subagents_of("second", "p1'; DROP TABLE sessions;--"), [])


class OriginTagTests(unittest.TestCase):
    def test_web_vs_slack_origin(self):
        web = hermes_store.normalize_row({"id": 1, "role": "user", "content": "hi",
                                          "display_metadata": '{"gateway_input_owner": "x", "submission_id": "abc"}'})
        sig = hermes_store.normalize_row({"id": 2, "role": "user", "content": "hi",
                                          "display_metadata": '{"gateway_input_owner": "x"}'})
        self.assertTrue(web["meta"].get("via_app"))
        self.assertFalse(sig["meta"].get("via_app"))


class PrefKeyTests(unittest.TestCase):
    def test_keys(self):
        for ok in ["hermes:juliet:20261130_1_x", f"claude:{SID}", f"claude:{SID}:agent-abc123"]:
            self.assertTrue(PREF_KEY_RE.match(ok), ok)
        for bad in [f"claude:{SID}:../x", "hermes:../x:y", f"claude:{SID}:agent-zz", "other:x"]:
            self.assertFalse(PREF_KEY_RE.match(bad), bad)


if __name__ == "__main__":
    unittest.main()
