"""Moving over from another copy of the app: own icon, data and backups outside the app folder, older voice notes. Offline."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from aiohttp.test_utils import TestClient, TestServer

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import app as appmod, auth, config, manage  # noqa: E402
from server.gateway_bridge import GatewayBridge  # noqa: E402

JS = Path(__file__).resolve().parents[1] / "web" / "assets" / "js"


class QuietBridge(GatewayBridge):
    def start(self):
        pass


class MovingOver(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        (self.d / "hermes").mkdir()
        for p in (mock.patch.object(config, "HERMES_HOME", self.d / "hermes"), mock.patch.object(config, "DATA_DIR", self.d / "data"),
                  mock.patch.object(config, "BACKUP_DIR", self.d / "elsewhere"), mock.patch.object(config, "IMPORT_STORAGE", "old"),
                  mock.patch.object(config, "look_for_tailscale", lambda: None), mock.patch.object(auth, "signed_in", lambda r: True),
                  mock.patch.object(appmod, "GatewayBridge", QuietBridge)):
            p.start()
            self.addCleanup(p.stop)
        app = appmod.make_app(1)
        self.client = TestClient(TestServer(app))
        await self.client.start_server()
        self.addAsyncCleanup(self.client.close)
        app._state["port"] = self.client.port

    async def test_own_icon_replaces_the_standard_one(self):
        standard = await (await self.client.get("/assets/icon.svg")).read()
        self.assertEqual(standard, (config.WEB_DIR / "assets" / "icon.svg").read_bytes())
        (config.DATA_DIR / "icons").mkdir(parents=True)
        (config.DATA_DIR / "icons" / "icon.svg").write_text("<svg/>")
        res = await self.client.get("/assets/icon.svg")
        self.assertEqual((await res.text(), res.content_type), ("<svg/>", "image/svg+xml"))
        self.assertEqual((await self.client.get("/assets/icon-192.png")).status, 200)
        self.assertEqual((await self.client.get("/assets/icon-7.png")).status, 404)

    async def test_the_page_is_told_which_preferences_to_take_over(self):
        self.assertEqual((await (await self.client.get("/api/bootstrap")).json())["import_storage"], "old")

    async def test_connection_self_test_answers_while_offline(self):
        res = await self.client.get("/api/bridge/selftest")
        self.assertEqual((res.status, await res.json()), (200, {"connected": False, "capabilities_count": 0}))

    def test_backups_can_be_outside_the_app_folder(self):
        skill = config.profile_home("default") / "skills" / "demo" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("---\nname: demo\n---\nold\n")
        sha = manage.sha(skill.read_text())
        out = manage.write_skill("default", "demo/SKILL.md", "new\n", sha, dry_run=False)
        self.assertRegex(out["backup"], r"^backups/\d{8}/")
        out = manage.delete_skill("default", "demo/SKILL.md", out["sha256"])
        self.assertRegex(out["moved_to"], r"^backups/")
        self.assertFalse(skill.exists())

    def test_older_voice_notes_are_still_recognised(self):
        self.assertIn(r"(?:\w+ )?web app\]/", (JS / "voice.js").read_text())
        self.assertIn("VOICE_MARKER_RE.test(text)", (JS / "views" / "chats.js").read_text())


if __name__ == "__main__":
    unittest.main()
