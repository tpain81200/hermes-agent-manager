"""Archiving old sub-agent chats and bringing one back. Offline, with an invented home.
Run: .venv/bin/python -m unittest tests/test_tidy.py"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import app_platform as ap, config, routes_extra, settings, tidy  # noqa: E402


class Tidy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name) / "hermes"
        (home / "profiles/juliet").mkdir(parents=True)
        (home / "profiles/juliet/config.yaml").write_text("model: {default: x}\n")
        self.calls = []
        for p in (mock.patch.object(config, "HERMES_HOME", home), mock.patch.object(config, "DATA_DIR", Path(tmp.name) / "data"),
                  mock.patch.object(config, "ALLOW_WRITES", True),
                  mock.patch.object(ap, "_hermes", lambda profile, *args: self.calls.append((profile, args)) or "")):
            p.start()
            self.addCleanup(p.stop)
        config._found.clear()
        settings._cache.clear()

    def test_on_by_default_once_a_day_every_agent(self):
        self.assertTrue(settings.load()["archive_helpers"])
        self.assertTrue(tidy.sweep(1000.0))
        self.assertEqual(self.calls, [(p, ("sessions", "archive", "--source", "subagent", "--older-than", "1d", "--yes"))
                                      for p in ("default", "juliet")])
        self.assertFalse(tidy.sweep(1000.0 + 3600))
        self.assertTrue(tidy.sweep(1000.0 + tidy.EVERY_S))

    def test_existing_settings_file_without_the_key_is_on_and_off_stays_off(self):
        settings.path().parent.mkdir(parents=True)
        settings.path().write_text(json.dumps({"name": "Mine"}))
        self.assertTrue(settings.load()["archive_helpers"])
        settings.save({"archive_helpers": False})
        self.assertFalse(tidy.sweep(1000.0))
        self.assertEqual(self.calls, [])
        with self.assertRaises(settings.SettingsError):
            settings.save({"archive_helpers": "no"})

    def test_a_failing_agent_does_not_stop_the_others(self):
        def run(profile, *args):
            self.calls.append(profile)
            if profile == "default":
                raise ap.PlatformError("locked")
        with mock.patch.object(ap, "_hermes", run), self.assertLogs("ham.tidy", "WARNING"):
            tidy.sweep(1000.0)
        self.assertEqual(self.calls, ["default", "juliet"])

    async def test_bringing_back_unarchives_and_pins_in_one_step(self):
        seen = []

        async def rest(method, path, **kw):
            seen.append((method, path, kw["profile"], kw.get("body")))
            return {"runtime_revision": 7}

        async def body():
            return {"profile": "juliet", "id": "20260101_000000_abc123"}
        request = SimpleNamespace(json=body, content_length=10, app={
            "bridge": SimpleNamespace(rest=rest), "store": SimpleNamespace(session=lambda p, s: {"id": s})})
        res = await routes_extra.hermes_session_unarchive(request)
        self.assertEqual(res.status, 200)
        self.assertEqual([x[:3] for x in seen], [(m, "/api/sessions/20260101_000000_abc123", "juliet") for m in ("GET", "PATCH")])
        body = seen[1][3]
        self.assertEqual((body["archived"], body["pinned"], body["expected_revision"]), (False, True, 7))
        self.assertTrue(body["request_id"])


if __name__ == "__main__":
    unittest.main()
