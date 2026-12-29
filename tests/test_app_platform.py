"""The app as a chat platform of its own: turning it on and off, what the plugin keeps, files, cards, and moving a conversation.
Offline, with invented agents.   Run: .venv/bin/python -m unittest tests/test_app_platform.py"""
import json
import sqlite3
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import app_platform as ap, config, hermes_store, manage, platform_move as pm  # noqa: E402
from server.gateway_bridge import GatewayBridge, GatewayError  # noqa: E402

OWNER = "11111111-2222-3333-4444-555555555555"
OLD, NEW = f"agent:juliet:signal:dm:{OWNER}", "agent:juliet:ham:dm:owner"
ROUTING = "CREATE TABLE gateway_routing (scope TEXT, session_key TEXT, entry_json TEXT, updated_at REAL)"
TABLES = ("CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, created_source TEXT, session_key TEXT, user_id TEXT, chat_id TEXT, chat_type TEXT, "
          "origin_json TEXT, display_name TEXT, system_prompt_hash TEXT, parent_session_id TEXT, started_at REAL, ended_at REAL, end_reason TEXT, "
          "title TEXT, message_count INTEGER)",
          "CREATE TABLE messages (id INTEGER PRIMARY KEY, session_id TEXT, role TEXT, content TEXT, timestamp REAL, display_kind TEXT, "
          "display_metadata TEXT, tool_calls TEXT, platform_message_id TEXT)",
          "CREATE TABLE session_admissions (admission_id TEXT, principal_id TEXT, target_session_id TEXT, status TEXT)",
          "CREATE TABLE conversation_generations (source TEXT, session_key TEXT, generation INTEGER, PRIMARY KEY (source, session_key))",
          "CREATE TABLE async_delegations (delegation_id TEXT, origin_session TEXT, event_json TEXT, task_json TEXT, state TEXT)")


def fake_hermes(profile, *args):
    """`hermes config set/unset` and `plugins enable/disable` on the invented home."""
    import yaml
    path = config.profile_home(profile) / "config.yaml"
    d = yaml.safe_load(path.read_text()) or {}
    if args[0] == "plugins":
        on = d.setdefault("plugins", {}).setdefault("enabled", [])
        if args[1] == "enable" and args[2] not in on:
            on.append(args[2])
        if args[1] == "disable" and args[2] in on:
            on.remove(args[2])
    else:
        *up, last = args[2].split(".")
        at = d
        for k in up:
            at = at.setdefault(k, {})
        if args[1] == "unset":
            at.pop(last, None)
        else:
            at[last] = json.loads(args[3])
    path.write_text(yaml.safe_dump(d))
    manage._cfg_cache.clear()
    return ""


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "hermes"
        for d in (self.home, self.home / "profiles/juliet", self.home / "profiles/romeo"):
            d.mkdir(parents=True)
            (d / "config.yaml").write_text("model: {default: x}\n")
            (d / ".env").write_text("# mine\nOTHER=1\n")
        for p in (mock.patch.object(config, "HERMES_HOME", self.home), mock.patch.object(config, "DATA_DIR", Path(tmp.name) / "data"),
                  mock.patch.object(config, "BACKUP_DIR", Path(tmp.name) / "backups"), mock.patch.object(ap, "_hermes", fake_hermes)):
            p.start()
            self.addCleanup(p.stop)
        config._found.clear()
        manage._cfg_cache.clear()
        ap._seen_dirs.clear()

    def env(self, p="juliet"):
        return (config.profile_home(p) / ".env").read_text()

    def sent(self, p="juliet", **item):
        d = ap.data_dir(p) / "outbox"
        d.mkdir(parents=True, exist_ok=True)
        item = {"id": f"i{len(list(d.iterdir()))}", "at": time.time(), "text": "", **item}
        (d / f"{time.time_ns():020d}-{item['id']}.json").write_text(json.dumps(item))
        return item


class OnOffTests(Base):
    def test_on_and_off_leave_no_trace(self):
        before = self.env(), (self.home / "profiles/juliet/config.yaml").read_text()
        ap.turn_on("juliet")
        self.assertTrue(ap.is_on("juliet"))
        self.assertIn("HAM_HOME_CHANNEL=owner", self.env())
        self.assertIs(ap._value("juliet", "cron.mirror_delivery"), True)
        self.assertTrue(ap._loaded("default"))   # so that Hermes knows the platform when it starts
        self.assertFalse(ap.is_on("default"))    # but it gets no chat of its own
        ap.turn_off("juliet")
        self.assertFalse(ap.folder("juliet").exists() or ap.folder("default").exists())
        self.assertEqual(self.env(), before[0])
        self.assertIsNone(ap._value("juliet", "cron.mirror_delivery"))

    def test_main_profile_keeps_the_plugin_while_another_needs_it(self):
        for p in ("default", "juliet"):
            ap.turn_on(p)
        ap.turn_off("default")
        self.assertTrue(ap._loaded("default"))
        self.assertFalse(ap.is_on("default"))
        self.assertTrue(ap.is_on("juliet"))

    def test_by_itself_only_after_the_installer_and_without_another_chat_app(self):
        self.assertEqual(ap.due(), [])
        (self.home / "profiles/romeo/.env").write_text("TELEGRAM_BOT_TOKEN=x\n")
        ap.write_state({"auto": True, "agents": {}, "off": []})
        self.assertEqual(ap.due(), ["default", "juliet"])
        ap.turn_on("juliet")
        ap.turn_off("juliet")
        self.assertEqual(ap.due(), ["default"])  # turned off by hand stays off


class OpeningTests(Base):
    def db(self, admissions=()):
        con = sqlite3.connect(self.home / "state.db")
        con.execute(ROUTING)
        con.execute("INSERT INTO gateway_routing VALUES ('x', ?, ?, 1)", (NEW, json.dumps({"session_id": "s2"})))
        con.commit()
        con.close()
        con = sqlite3.connect(self.home / "profiles/juliet/state.db")
        for t in TABLES:
            con.execute(t)
        con.executemany("INSERT INTO sessions (id, parent_session_id) VALUES (?, ?)", [("s1", None), ("s2", "s1")])
        con.executemany("INSERT INTO session_admissions VALUES ('a', ?, ?, 'terminal')", admissions)
        con.commit()
        con.close()

    def test_needed_until_something_came_in_through_the_platform(self):
        self.db([("uid:1000", "s2"), ('messaging:["juliet","signal","x"]', "s1")])
        self.assertTrue(ap.needs_opening("juliet"))

    def test_found_back_through_a_reset(self):
        self.db([('messaging:["juliet","ham","owner",null,"owner"]', "s1")])
        self.assertFalse(ap.needs_opening("juliet"))

    def test_the_opening_is_not_shown_as_the_owners_words(self):
        meta = json.dumps({"withheld_prompt": ap.OPENING})
        self.assertIsNone(hermes_store.normalize_row({"id": 1, "role": "user", "content": "[Message withheld: ...]", "display_metadata": meta}))
        self.assertIsNotNone(hermes_store.normalize_row({"id": 2, "role": "user", "content": "hello", "display_metadata": None}))


class FileTests(Base):
    def file(self, name="list.txt", at=None):
        uid = f"f{time.time_ns()}"
        d = ap.data_dir("juliet") / "files" / uid
        d.mkdir(parents=True)
        (d / name).write_text(uid)
        return self.sent(id=uid, at=at or time.time(), file={"kind": "document", "name": name, "file": f"{uid}/{name}", "source": f"/x/{name}"})

    def test_same_file_twice_goes_to_the_right_messages(self):
        now = time.time()
        one, two = self.file(at=now - 100), self.file(at=now - 10)
        reply = {"id": 1, "ts": now - 101, "role": "assistant", "text": "a", "media": [{"i": 0, "name": "list.txt", "kind": "file", "fetchable": True}]}
        later = {"id": 2, "ts": now - 9.9, "role": "assistant", "text": "b", "media": []}
        rows = ap.add_files("juliet", [reply, later])
        self.assertEqual([m["i"] for m in rows[1]["media"]], [ap.FILE_BASE])
        self.assertEqual(ap.file_of("juliet", rows[0], 0)[0].read_text(), one["id"])
        self.assertEqual(ap.file_of("juliet", rows[1], ap.FILE_BASE)[0].read_text(), two["id"])

    def test_never_outside_the_folder(self):
        now = time.time()
        self.sent(id="bad", at=now, file={"kind": "document", "name": "x", "file": "../../../.env", "source": "/x"})
        row = ap.add_files("juliet", [{"id": 1, "ts": now, "role": "assistant", "text": "", "media": []}])[0]
        self.assertIsNone(ap.file_of("juliet", row, ap.FILE_BASE))

    def test_only_harmless_types_open_in_the_browser(self):
        self.assertEqual(ap.content_type("a.html"), "application/octet-stream")
        self.assertEqual(ap.content_type("a.svg"), "application/octet-stream")
        self.assertEqual(ap.content_type("a.pdf"), "application/pdf")


class CourierTests(Base):
    async def asyncSetUp(self):
        self.told, self.rows = [], []

        async def add(kind, profile, title, text, *, sid):
            self.told.append((kind, text))
        self.bridge = GatewayBridge.__new__(GatewayBridge)
        self.bridge.asks, self.bridge.cards, self.bridge.watches = {}, [], {}
        store = SimpleNamespace(chat_session=lambda p: {"id": "s1"}, messages=lambda p, s, limit: self.rows)
        self.c = ap.Courier({"browsers": set(), "news": SimpleNamespace(add=add), "store": store, "bridge": self.bridge})

    async def test_tells_only_what_is_not_in_the_conversation(self):
        self.rows = [{"role": "assistant", "text": "**Water** the basil"}]
        await self.c.tell("juliet", self.sent(text="Water the basil"))
        await self.c.tell("juliet", self.sent(text="Gateway online"))
        self.assertEqual(self.told, [("reply", "Gateway online")])

    async def test_what_was_sent_while_the_app_was_off_is_told(self):
        self.rows = [{"role": "assistant", "text": "Water the basil"}]
        await self.c.tell("juliet", self.sent(text="Water the basil", at=time.time() - 600))
        self.assertEqual(len(self.told), 1)

    async def test_a_question_in_words_becomes_a_card_once(self):
        text = "⚠️ **Hermes wants to schedule a job**\n\nReply `/approve` to create it.\nIf you don't answer within 5 minutes nothing happens.\n```\nWater the basil, daily\n```"
        with mock.patch.object(self.c, "_cards", mock.AsyncMock(return_value=[])):
            await self.c.ask("juliet", self.sent(text=text, ask=True))
            p = self.bridge.asks[("juliet", "s1")][0]
            self.assertEqual((p["command"], p["description"]), ("Water the basil, daily", "Hermes wants to schedule a job"))
            self.assertEqual(self.told, [("waiting", "Water the basil, daily")])
            self.bridge.cards = [(time.time(), "juliet", "rm x")]  # this one was a live card
            await self.c.ask("juliet", self.sent(text=text.replace("Water the basil, daily", "rm x"), ask=True))
        self.assertEqual(len(self.bridge.asks[("juliet", "s1")]), 1)
        self.bridge._attached = lambda p, s: None
        self.bridge.submit = mock.AsyncMock()
        await self.bridge.respond("juliet", "s1", "approval", p["prompt_id"], "deny")
        self.bridge.submit.assert_awaited_once_with("juliet", "s1", "/deny")
        with self.assertRaises(GatewayError):  # answered once is enough
            await self.bridge.respond("juliet", "s1", "approval", p["prompt_id"], "once")


class PluginTests(unittest.TestCase):
    """The plugin itself, with stand-ins for the few names it takes from Hermes' SDK."""

    def setUp(self):
        rec = lambda **k: SimpleNamespace(**k)  # noqa: E731
        plugin = SimpleNamespace(platform=lambda p: setattr(self, "platform", p), on=lambda hook: (lambda f: f))
        mods = {"hermes_sdk": dict(Plugin=lambda: plugin, turn=SimpleNamespace(before_start=1)), "hermes_sdk.hooks": dict(BlockTurn=lambda m: m),
                "hermes_sdk.platform": dict(ChatInfo=rec, Inbound=rec, Platform=rec, PlatformTraits=rec, Receipt=rec)}
        fake = {}
        for name, names in mods.items():
            fake[name] = types.ModuleType(name)
            fake[name].__dict__.update(names)
        self.ns = {"__name__": "ham_plugin"}
        with mock.patch.dict(sys.modules, fake):
            exec(compile((ROOT / "plugin/ham/__init__.py").read_text(), "ham", "exec"), self.ns)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def send(self, text="", chat="owner", **k):
        m = SimpleNamespace(chat_id=chat, text=text, reply_to=None, payload=None, metadata=None, interim=False, origin_session_id=None)
        m.__dict__.update(k)
        return self.ns["deliver"](self.root, m)

    def kept(self):
        return [json.loads(p.read_text()) for p in sorted((self.root / "outbox").glob("*.json"))]

    def test_only_the_owner(self):
        self.assertFalse(self.send("hi", chat="+15550100").success)
        self.assertFalse((self.root / "outbox").exists())

    def test_keeps_words_files_and_questions_but_no_progress(self):
        src = self.root / "a.txt"
        src.write_text("A")
        self.send("hello")
        self.send("thinking", interim=True)
        self.send("may I", interim=True, metadata={"is_approval_prompt": True})
        self.send(payload=SimpleNamespace(kind="document", source=str(src), filename=None, is_voice=False))
        src.unlink()
        self.assertEqual([(i["text"], i["ask"]) for i in self.kept()], [("hello", False), ("may I", True), ("", False)])
        self.assertEqual((self.root / "files" / self.kept()[2]["file"]["file"]).read_text(), "A")
        self.assertFalse(self.send(payload=SimpleNamespace(kind="document", source="/gone", filename=None, is_voice=False)).success)

    def test_same_words_in_both_places(self):
        self.assertEqual((self.ns["OPENING"], self.ns["OPENED"], self.ns["NAME"]), (ap.OPENING, ap.OPENED, ap.NAME))

    def test_only_the_opening_is_stopped(self):
        f = self.ns["opened"]
        self.assertEqual(f(None, SimpleNamespace(platform="ham", user_message=ap.OPENING)), ap.OPENED)
        self.assertIsNone(f(None, SimpleNamespace(platform="ham", user_message="hello")))
        self.assertIsNone(f(None, SimpleNamespace(platform="telegram", user_message=ap.OPENING)))


class MoveTests(Base):
    def setUp(self):
        super().setUp()
        org = {"platform": "signal", "chat_id": OWNER, "user_id": OWNER, "profile": "juliet"}
        self.home_j = self.home / "profiles/juliet"
        (self.home_j / ".env").write_text(f"# Signal\nSIGNAL_ACCOUNT=x\nexport SIGNAL_HOME_CHANNEL={OWNER}\nOTHER=1\n")
        con = sqlite3.connect(self.home / "state.db")
        con.execute(ROUTING)
        entry = {"session_key": OLD, "session_id": "s2", "platform": "signal", "display_name": "O", "origin": org, "yolo": True, "prompt_pin": {"v": 1}}
        con.execute("INSERT INTO gateway_routing VALUES ('x', ?, ?, 1)", (OLD, json.dumps(entry)))
        con.commit()
        con.close()
        (self.home / "sessions").mkdir()
        (self.home / "sessions/sessions.json").write_text(json.dumps({OLD: entry, "agent:romeo:slack:dm:1": {}}))
        con = sqlite3.connect(self.home_j / "state.db")
        for t in TABLES:
            con.execute(t)
        for sid, up, end in (("s1", None, 5.0), ("s2", "s1", None)):
            con.execute("INSERT INTO sessions (id, source, created_source, session_key, user_id, chat_id, chat_type, origin_json, display_name, system_prompt_hash, "
                        "parent_session_id, ended_at) VALUES (?, 'signal', 'signal', ?, ?, ?, 'dm', ?, 'O', 'h', ?, ?)", (sid, OLD, OWNER, OWNER, json.dumps(org), up, end))
            con.execute("INSERT INTO messages (session_id, role, content) VALUES (?, 'user', 'hello')", (sid,))
        con.execute("INSERT INTO sessions (id, source, session_key) VALUES ('c1', 'cron', 'agent:juliet:local:dm:c1')")
        con.execute("INSERT INTO conversation_generations VALUES ('signal', ?, 6)", (OLD,))
        con.execute("INSERT INTO async_delegations VALUES ('d', ?, ?, NULL, 'running')", (OLD, json.dumps({"session_key": OLD})))
        con.commit()
        con.close()
        (self.home_j / "cron").mkdir()
        self.jobs = [{"id": "1", "name": "a", "deliver": "signal", "failure_deliver": f"signal:{OWNER}", "origin": {"platform": "signal", "chat_id": OWNER, "user_id": OWNER}},
                     {"id": "2", "name": "b", "deliver": "slack:#ops,signal", "prompt": "tell me on Signal"}, {"id": "3", "name": "c", "deliver": "local"}]
        (self.home_j / "cron/jobs.json").write_text(json.dumps({"jobs": self.jobs}))
        fake_hermes("juliet", "config", "set", "platform_toolsets.signal", '["web"]')

    def rows(self, q, db=None):
        con = sqlite3.connect(db or self.home_j / "state.db")
        try:
            return con.execute(q).fetchall()
        finally:
            con.close()

    def dump(self):
        t = [self.rows(f"SELECT * FROM {x} ORDER BY 1") for x in ("messages", "conversation_generations", "async_delegations")]
        s = self.rows("SELECT id, source, created_source, session_key, user_id, chat_id, origin_json, display_name FROM sessions ORDER BY id")
        r = [(a, b, {k: v for k, v in json.loads(c).items() if k != "prompt_pin"}) for a, b, c in
             self.rows("SELECT scope, session_key, entry_json FROM gateway_routing", self.home / "state.db")]
        return t, s, r, self.env(), json.loads((self.home_j / "cron/jobs.json").read_text())

    def test_there_and_back(self):
        before = self.dump()
        pm.move("juliet", "signal")
        self.assertEqual(self.rows("SELECT DISTINCT source, session_key, user_id FROM sessions WHERE id != 'c1'"), [("ham", NEW, "owner")])
        self.assertEqual(self.rows("SELECT source FROM sessions WHERE id = 'c1'"), [("cron",)])
        self.assertEqual(self.rows("SELECT * FROM messages"), before[0][0])
        self.assertEqual(self.rows("SELECT origin_session FROM async_delegations"), [(NEW,)])
        key, entry = self.rows("SELECT session_key, entry_json FROM gateway_routing", self.home / "state.db")[0]
        entry = json.loads(entry)
        self.assertEqual((key, entry["session_id"], entry["yolo"], entry["prompt_pin"], entry["origin"]["platform"]), (NEW, "s2", True, None, "ham"))
        self.assertEqual(set(json.loads((self.home / "sessions/sessions.json").read_text())), {NEW, "agent:romeo:slack:dm:1"})
        jobs = json.loads((self.home_j / "cron/jobs.json").read_text())["jobs"]
        self.assertEqual([(j["deliver"], j.get("failure_deliver")) for j in jobs], [("ham", "ham:owner"), ("slack:#ops,ham", None), ("local", None)])
        self.assertEqual(jobs[0]["origin"]["chat_id"], "owner")
        self.assertNotIn("\nSIGNAL_ACCOUNT", self.env())
        self.assertEqual(ap._value("juliet", "platform_toolsets.ham"), ["web"])
        # a conversation that began after the move, and a new message, survive the way back
        con = sqlite3.connect(self.home_j / "state.db")
        con.execute("INSERT INTO sessions (id, source, session_key, user_id) VALUES ('s3', 'ham', ?, 'owner')", (NEW,))
        con.execute("INSERT INTO messages (session_id, role, content) VALUES ('s3', 'user', 'later')")
        con.commit()
        con.close()
        pm.undo("juliet")
        self.assertEqual(self.rows("SELECT source, session_key, user_id FROM sessions WHERE id = 's3'"), [("signal", OLD, OWNER)])
        self.assertEqual(self.rows("SELECT content FROM messages WHERE session_id = 's3'"), [("later",)])
        con = sqlite3.connect(self.home_j / "state.db")
        con.execute("DELETE FROM sessions WHERE id = 's3'")
        con.execute("DELETE FROM messages WHERE session_id = 's3'")
        con.commit()
        con.close()
        self.assertEqual(self.dump(), before)
        self.assertEqual(pm.records(), {})

    def test_stops_before_anything_is_written(self):
        before = self.dump()
        with mock.patch.object(pm, "gateway_running", return_value=True):
            self.assertEqual(pm.main(["--from", "signal", "--apply", "juliet"]), 1)
        self.assertEqual(pm.main(["--from", "telegram", "--apply", "juliet"]), 1)
        self.assertEqual(pm.main(["--from", "signal", "juliet"]), 0)  # only a look
        con = sqlite3.connect(self.home_j / "state.db")
        con.execute("INSERT INTO session_admissions VALUES ('a', 'x', 's2', 'queued')")
        con.commit()
        con.close()
        self.assertEqual(pm.main(["--from", "signal", "--apply", "juliet"]), 1)
        self.assertEqual(self.dump(), before)


if __name__ == "__main__":
    unittest.main()

    def test_app_settings_follow_the_conversation(self):
        from server import settings
        old, new = "agent:main:signal:dm:x", "agent:main:ham:dm:owner"
        settings.save({"platform": "signal"})
        with mock.patch.object(settings, "load", return_value={"platform": "signal", "agents": {"default": {"chat": old}}}), \
                mock.patch.object(settings, "save") as save:
            pm._point_app("default", ("signal", old), ("ham", new))
        save.assert_called_once_with({"platform": "ham", "agents": {"default": {"chat": new}}})

