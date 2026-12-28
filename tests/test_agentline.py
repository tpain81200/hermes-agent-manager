"""Agent Line: grouping by pair, merging/de-duplication, direction, redaction, and keeping A2A sessions out of
Chats. Unit tests run on a temporary Hermes home (tests/agentline_fixture.py); the HTTP test starts a throwaway
Hermes Agent Manager on 127.0.0.1:9122 pointed at that home (skipped when the port is taken)."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from server import agentline, config  # noqa: E402
from server.hermes_store import HermesStore  # noqa: E402
import agentline_fixture as fx  # noqa: E402


class FixtureCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="ham-al-")
        self.home = fx.build(Path(self.tmp.name))
        self.now = time.time()
        patches = [
            mock.patch.object(config, "HERMES_HOME", self.home),
            mock.patch.object(config, "PROFILES", ["juliet", "bravo", "delta"]),
            mock.patch.object(config, "AGENT_PROFILES", ["juliet"]),
            mock.patch.dict(os.environ, {"HAM_A2A_PROFILES": "juliet,bravo,tango,delta"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("HAM_A2A_ROOT_OWNER", None)

    def tearDown(self):
        self.tmp.cleanup()


class GroupingTests(FixtureCase):
    def test_pairs_grouped_by_agents_for_random_and_fixed_ids(self):
        pairs = {p["pair"]: p for p in agentline.pairs(self.now)}
        self.assertEqual(set(pairs), {"delta~juliet", "bravo~juliet"})
        self.assertEqual(pairs["delta~juliet"]["count"], 5)
        self.assertEqual(pairs["bravo~juliet"]["count"], 3)
        self.assertTrue(pairs["bravo~juliet"]["fixed_line"])
        self.assertFalse(pairs["delta~juliet"]["fixed_line"])
        # newest pair first
        self.assertEqual(agentline.pairs(self.now)[0]["pair"], "bravo~juliet")

    def test_both_ends_and_session_are_deduplicated(self):
        t = agentline.transcript("delta~juliet", self.now)
        texts = [m["text"] for m in t["messages"]]
        self.assertEqual(len(texts), len(set(texts)), texts)
        follow = next(m for m in t["messages"] if m["text"] == "Follow-up question.")
        self.assertEqual(follow["sources"], ["log:delta", "log:juliet", "session:juliet"])
        # tool-step narration from the session ("Let me look.") is not a message
        self.assertNotIn("Let me look.", texts)
        # ordered by time
        ts = [m["ts"] for m in t["messages"]]
        self.assertEqual(ts, sorted(ts))
        self.assertEqual(t["sessions"][0]["id"], fx.A2A_SID)

    def test_direction_from_audit(self):
        t = agentline.transcript("delta~juliet", self.now)
        first, reply = t["messages"][0], t["messages"][1]
        self.assertEqual((first["from"], first["to"], first["kind"]), ("delta", "juliet", "request"))
        self.assertEqual((reply["from"], reply["to"], reply["kind"]), ("juliet", "delta", "reply"))
        line = agentline.transcript("bravo~juliet", self.now)["messages"]
        # juliet called bravo (audit: outbound only) ...
        self.assertEqual((line[0]["from"], line[0]["to"]), ("juliet", "bravo"))
        self.assertEqual((line[1]["from"], line[1]["to"]), ("bravo", "juliet"))
        # ... and a request with no audit record counts as received by the log's owner
        self.assertEqual((line[2]["from"], line[2]["to"]), ("bravo", "juliet"))

    def test_waiting_indicator(self):
        pairs = {p["pair"]: p for p in agentline.pairs(self.now)}
        self.assertEqual(pairs["bravo~juliet"]["waiting"]["agent"], "juliet")
        self.assertIsNone(pairs["delta~juliet"]["waiting"])  # last request is old
        self.assertIsNone(agentline.pairs(self.now + 3600)[0]["waiting"])

    def test_secrets_redacted(self):
        t = agentline.transcript("delta~juliet", self.now)
        blob = json.dumps(t)
        self.assertNotIn("abcdefghijklmnop1234567890", blob)
        self.assertIn("[REDACTED]", blob)

    def test_line_id_parsing(self):
        known = {"juliet", "bravo", "delta", "bra-vo"}
        self.assertEqual(agentline.parse_line_id("line-bravo-juliet", known), ("bravo", "juliet"))
        self.assertEqual(agentline.parse_line_id("line-bra-vo-juliet", known), ("bra-vo", "juliet"))
        self.assertEqual(agentline.parse_line_id("line-a-b", set()), ("a", "b"))
        self.assertIsNone(agentline.parse_line_id("ctx-1234", known))

    def test_root_owner_inferred_from_session_then_default(self):
        with mock.patch.dict(os.environ, {"HAM_A2A_ROOT_OWNER": "tango"}):
            # ctx-aaa is hosted by juliet' a2a session, so it stays juliet; the line file follows the default
            pairs = {p["pair"] for p in agentline.pairs(self.now)}
        self.assertIn("delta~juliet", pairs)
        self.assertIn("bravo~tango", pairs)  # line-bravo-juliet seen from tango's home -> its peer

    def test_invalid_pair_rejected(self):
        for bad in ("", "juliet", "../etc~x", "a~b~c", "a/b~c"):
            self.assertIsNone(agentline.transcript(bad, self.now), bad)
        self.assertIsNone(agentline.transcript("nobody~juliet", self.now))

    def test_missing_files_mean_empty(self):
        with mock.patch.object(config, "HERMES_HOME", Path(self.tmp.name) / "nothing-here"):
            self.assertEqual(agentline.pairs(self.now), [])

    def test_merge_keeps_repeats_far_apart(self):
        a = {"pair": "a~b", "from": "a", "to": "b", "text": "ping", "ts": 100.0, "origin": "log:a", "ctx": "c"}
        b = {**a, "ts": 100.5, "origin": "log:b"}
        c = {**a, "ts": 100.0 + agentline.DEDUP_WINDOW + 60, "origin": "log:a"}
        out = agentline.merge([c, b, a])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["origins"], ["log:a", "log:b"])


class ChatsExclusionTests(FixtureCase):
    def test_a2a_sessions_not_listed_but_reachable_by_id(self):
        store = HermesStore()
        ids = [s["id"] for s in store.list_sessions("juliet")]
        self.assertEqual(ids, [fx.CLI_SID])
        ids_hidden = [s["id"] for s in store.list_sessions("juliet", include_hidden=True)]
        self.assertNotIn(fx.A2A_SID, ids_hidden)
        self.assertIn(fx.A2A_SID, [s["id"] for s in store.list_sessions("juliet", include_a2a=True)])
        s = store.session("juliet", fx.A2A_SID)
        self.assertEqual(s["source"], "a2a")
        self.assertTrue(store.messages("juliet", fx.A2A_SID))


def _port_free(port):
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)  # a TIME_WAIT left by an earlier run is fine
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


@unittest.skipUnless(_port_free(9122), "127.0.0.1:9122 is in use (stop the test instance to run the HTTP test)")
class HttpTests(unittest.TestCase):
    """End to end over HTTP against a throwaway instance on the fixture home."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix="ham-al-http-")
        home = fx.build(Path(cls.tmp.name) / "hermes")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("HAM_", "HERMES_"))}
        env.update({"HAM_HOST": "127.0.0.1", "HAM_PORT": "9122", "HAM_HERMES_HOME": str(home),
                    "HAM_DATA_DIR": str(Path(cls.tmp.name) / "data"), "HAM_TAILSCALE": "0",
                    "HAM_TIMEZONE": "UTC",
                    "HAM_CLAUDE_DIR": str(Path(cls.tmp.name) / "claude"), "HAM_ALLOW_WRITES": "0",
                    "HAM_BACKUP_DIR": str(Path(cls.tmp.name) / "backups"), "HAM_LOG": "WARNING"})
        py = ROOT / ".venv" / "bin" / "python"
        cls.proc = subprocess.Popen([str(py if py.exists() else sys.executable), "-m", "server.app"], cwd=ROOT, env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.run([sys.executable, "-c", "from server import auth; auth.set_password('correct horse battery')"], cwd=ROOT, env=env, check=True)
        for _ in range(100):
            try:
                urllib.request.urlopen("http://127.0.0.1:9122/healthz", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        req = urllib.request.Request("http://127.0.0.1:9122/api/token", json.dumps({"password": "correct horse battery"}).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            cls.token = json.loads(r.read())["token"]

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(5)
        except subprocess.TimeoutExpired:
            cls.proc.kill()
        cls.tmp.cleanup()

    def get(self, path):
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:9122{path}", headers={"Authorization": f"Bearer {self.token}"}), timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_list_and_transcript(self):
        st, d = self.get("/api/agentline")
        self.assertEqual(st, 200)
        self.assertEqual([p["pair"] for p in d["pairs"]], ["bravo~default", "delta~juliet"])  # the main home is the default agent
        st, t = self.get("/api/agentline/delta~juliet")
        self.assertEqual(st, 200)
        self.assertEqual(t["count"], 5)
        self.assertEqual([m["from"] for m in t["messages"]], ["delta", "juliet", "delta", "juliet", "delta"])
        for m in t["messages"]:
            self.assertTrue({"from", "to", "text", "ts", "kind", "from_label", "to_label"} <= set(m))
        self.assertNotIn("abcdefghijklmnop1234567890", json.dumps(t))

    def test_errors(self):
        self.assertEqual(self.get("/api/agentline/nobody~juliet")[0], 404)
        self.assertEqual(self.get("/api/agentline/bad")[0], 400)

    def test_chats_list_excludes_a2a_but_direct_id_works(self):
        st, d = self.get("/api/hermes/sessions?profile=all")
        self.assertEqual(st, 200)
        self.assertEqual([s["id"] for s in d["sessions"]], [fx.CLI_SID])
        st, s = self.get(f"/api/hermes/session?profile=juliet&id={fx.A2A_SID}")
        self.assertEqual((st, s.get("source")), (200, "a2a"))
        st, m = self.get(f"/api/hermes/messages?profile=juliet&id={fx.A2A_SID}")
        self.assertEqual(st, 200)
        self.assertTrue(m["rows"])


if __name__ == "__main__":
    unittest.main()
