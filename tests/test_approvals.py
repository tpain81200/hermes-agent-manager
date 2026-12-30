"""Approvals away from the screen: the list, who can answer, and that everything but the owner's tap means no.

Run: .venv/bin/python tests/test_approvals.py
"""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import approvals, config, owner_input  # noqa: E402
from server.gateway_bridge import GatewayBridge, GatewayError, _clean_prompt  # noqa: E402
from tests.test_owner_input import Base, PROFILES  # noqa: E402


class PluginApprovals(Base):
    """A plugin that waits on the private socket."""

    async def ask(self, profile="juliet", **k):
        reader, writer = await asyncio.open_unix_connection(str(self.base / "agent.sock"), limit=2 ** 20)
        self.addCleanup(writer.close)
        token = owner_input.read_token(profile, self.base)
        msg = {"v": 1, "op": "confirm", "style": "approval", "profile": profile, "token": token, "label": "Text one person", "purpose": "To 555-0100:\nready",
               "timeout": 60, **k}
        writer.write(json.dumps(msg).encode() + b"\n")
        return json.loads(await reader.readline()), reader, writer

    async def test_one_tap_one_answer(self):
        told = []

        async def opened(r):
            told.append(r.label)
        self.broker.opened = opened
        first, reader, _ = await self.ask()
        self.assertTrue(first["ok"])
        [r] = await self.wait_pending()
        self.assertTrue(r["approval"])
        self.assertEqual((r["label"], r["purpose"]), ("Text one person", "To 555-0100:\nready"))
        self.assertEqual(told, ["Text one person"])
        body = {"id": r["id"], "profile": "juliet", "action": "confirm", "answer": True}
        self.assertEqual((await self.respond(body))[0], 200)
        self.assertEqual(json.loads(await reader.readline())["answer"], "yes")
        self.assertEqual((await self.respond(body))[0], 404)
        self.assertEqual((await self.listing())["recent"][0]["status"], "approved")

    async def test_anything_but_true_is_no(self):
        for answer in ("yes", 1, None, False):
            _, reader, _ = await self.ask()
            [r] = await self.wait_pending()
            await self.respond({"id": r["id"], "profile": "juliet", "action": "confirm", "answer": answer})
            self.assertEqual(json.loads(await reader.readline())["answer"], "no")

    async def test_nobody_without_a_sign_in(self):
        from server import auth
        _, _, _ = await self.ask()
        [r] = await self.wait_pending()
        with mock.patch.object(auth, "signed_in", lambda request: False):
            st, _ = await self.respond({"id": r["id"], "profile": "juliet", "action": "confirm", "answer": True})
        self.assertEqual(st, 401)
        self.assertEqual(len((await self.listing())["pending"]), 1)

    async def test_long_actions_are_refused_not_cut(self):
        self.assertTrue((await self.ask(purpose="x" * 11_900))[0]["ok"])
        self.assertFalse((await self.ask(purpose="x" * 12_100))[0]["ok"])
        self.assertFalse((await self.ask(purpose=""))[0]["ok"])
        self.assertFalse((await self.ask(style="", purpose="x" * 700))[0]["ok"])

    async def test_the_gateway_may_only_ask_for_approvals(self):
        with mock.patch.object(owner_input, "profile_from_environ", lambda pid: "default"):
            self.assertTrue((await self.ask())[0]["ok"])
            self.assertFalse((await self.ask(op="secret"))[0]["ok"])
            self.assertFalse((await self.ask(token="wrong"))[0]["ok"])
        with mock.patch.object(owner_input, "profile_from_environ", lambda pid: "bravo"):
            self.assertFalse((await self.ask())[0]["ok"])

    async def test_gone_plugin_takes_its_card_away(self):
        _, _, writer = await self.ask()
        await self.wait_pending()
        writer.close()
        for _ in range(50):
            if not (await self.listing())["pending"]:
                return
            await asyncio.sleep(0.02)
        self.fail("card stayed")


def prompt(pid, **k):
    return {"kind": "approval", "prompt_id": pid, "command": "rm -rf /tmp/x", "description": "delete a folder", "choices": ["once", "session", "always", "deny"], **k}


class HermesApprovals(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = [{"session_id": "a1", "source": "a2a", "running": True}, {"session_id": "m1", "source": "ham", "running": True},
                         {"session_id": "k1", "source": "cron", "running": True}]
        self.prompts = {"a1": [prompt("p1")], "m1": [], "k1": [prompt("pk")]}
        self.said, self.told, self.status, self.watched = [], [], "resolved", []
        b = self.bridge = GatewayBridge()

        async def call(method, params, timeout=30):
            if method == "session.list":
                return {"sessions": self.sessions}
            if method == "session.resume":
                self.watched.append(params["session_id"])
                return {"session_id": params["session_id"], "subscription_id": "s", "execution_generation": 3, "running": True, "prompts": self.prompts[params["session_id"]]}
            if method == "approval.respond":
                self.said.append((params["session_id"], params["prompt_id"], params["choice"]))
                return {"status": self.status}
            return {}
        b.call, b.reachable = call, lambda p: True
        self.broker = owner_input.Broker(base=Path("/nonexistent"), profiles=PROFILES)

        async def opened(r):
            self.told.append(r.label)
        self.broker.opened = opened
        rows = {"a1": {"source": "a2a", "user_id": "bravo"}, "m1": {"source": "ham", "chat_type": "dm", "title": "Garden"}, "k1": {"source": "cron"}}
        self.browser = SimpleNamespace(watching={})
        self.app = {"bridge": b, "owner_input": self.broker, "browsers": [self.browser], "store": SimpleNamespace(session=lambda p, sid: dict(rows[sid]))}
        p = mock.patch.object(config, "PROFILES", ["juliet"])
        p.start()
        self.addCleanup(p.stop)
        self.desk = approvals.Desk(self.app)

    async def look(self):
        self.desk.listed_at = 0.0 - 10 ** 6
        await self.desk.look()
        return list(self.broker.pending.values())

    async def answer(self, r, yes):
        return await self.broker.respond({"id": r.id, "profile": r.profile, "action": "confirm", "answer": yes})

    async def test_the_line_between_agents(self):
        [r] = await self.look()
        self.assertEqual((r.label, self.told), ("delete a folder", ["delete a folder"]))
        self.assertIn("rm -rf /tmp/x", r.purpose)
        self.assertIn("line with bravo", r.purpose)
        self.assertNotIn("k1", self.watched)  # scheduled runs are left alone
        await self.answer(r, True)
        self.assertEqual(self.said, [("a1", "p1", "once")])
        with self.assertRaises(owner_input.InputError):
            await self.answer(r, True)
        self.assertEqual(len(self.said), 1)

    async def test_deny(self):
        [r] = await self.look()
        await self.answer(r, False)
        self.assertEqual(self.said, [("a1", "p1", "deny")])

    async def test_too_late_is_said(self):
        [r] = await self.look()
        self.status = "already_resolved"
        with self.assertRaises(owner_input.InputError):
            await self.answer(r, True)
        self.assertEqual(self.broker.recent[0]["status"], "failed")

    async def test_gateway_away(self):
        [r] = await self.look()
        with mock.patch.object(self.bridge, "respond", mock.AsyncMock(side_effect=GatewayError(-1, "lost"))), self.assertRaises(owner_input.InputError):
            await self.answer(r, True)

    async def test_goes_away_when_hermes_is_done_with_it(self):
        [r] = await self.look()
        self.bridge.watches[("juliet", "a1")].prompts = []
        self.assertEqual(await self.look(), [])
        self.assertEqual((r.status, self.said), ("closed", []))

    async def test_own_chat_only_while_it_is_not_open(self):
        self.prompts["a1"], self.prompts["m1"] = [], [prompt("p2")]
        [r] = await self.look()
        self.assertEqual(self.told, [])  # server/news.py tells about these
        self.browser.watching[("juliet", "m1")] = 1
        self.assertEqual(await self.look(), [])
        self.browser.watching.clear()
        self.assertEqual(len(await self.look()), 1)

    async def test_work_that_ends(self):
        await self.look()
        self.sessions = []
        await self.look()
        self.assertEqual(await self.look(), [])
        self.assertEqual((self.desk.follows, self.bridge.watches), ({}, {}))

    async def test_nothing_is_cut_silently(self):
        self.assertIn("NOT SHOWN", _clean_prompt("approval", {"command": "x" * 13_000})["command"])
        long = prompt("p3", description="d" * 300)
        self.prompts["a1"] = [long]
        [r] = await self.look()
        self.assertIn("d" * 300, r.purpose)


del Base  # not a test case of this file

if __name__ == "__main__":
    unittest.main()
