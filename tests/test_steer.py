"""'Send now' (steer) for Hermes chats: GatewayBridge.steer / steer_queued against a scripted gateway.

Covers: steer lands (no submit), idle and stale_generation fall back to a normal submit, a 'rejected' that was
delivered is never re-sent, an undelivered rejection / attachments / unsupported agents fall back to the queue
with a message, queued-bubble Send now uses prompt.steer_queued when the row offers it and cancel+steer when it
does not (Slack chats), refuses attachment rows without cancelling anything, and reports races plainly.
"""
import asyncio
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server.gateway_bridge import GatewayBridge, GatewayError, Watch  # noqa: E402


class Scripted(GatewayBridge):
    def __init__(self, replies, pending=None, gen=7):
        super().__init__()
        self.replies = replies   # method -> result dict | GatewayError | callable
        self.calls = []
        w = Watch("juliet", "sess")
        w.session_id, w.subscription_id, w.execution_generation, w.running = "root", "sub", gen, True
        w.pending = pending or []
        self.watches[("juliet", "sess")] = w

    async def call(self, method, params, timeout=30):
        self.calls.append((method, params))
        r = self.replies.get(method)
        r = r(params) if callable(r) else r
        if isinstance(r, Exception):
            raise r
        return r if r is not None else {}

    def methods(self):
        return [m for m, _ in self.calls]


SUBMITTED = {"admission_id": "adm2", "status": "queued", "sequence": 3}
ROW = {"admission_id": "adm1", "text": "do it differently", "media_count": 0, "status": "queued", "controls": []}


def run(coro):
    return asyncio.run(coro)


class TestSteer(unittest.TestCase):
    def test_steer_lands_in_running_turn(self):
        b = Scripted({"session.steer": {"status": "queued", "text": "x", "execution_generation": 7}})
        out = run(b.steer("juliet", "sess", "x"))
        self.assertEqual(out["mode"], "steered")
        self.assertEqual(b.methods(), ["session.steer"])
        self.assertEqual(b.calls[0][1]["execution_generation"], 7)
        self.assertEqual(b.calls[0][1]["session_id"], "root")

    def test_no_generation_or_stale_generation_just_sends(self):
        b = Scripted({"prompt.submit": SUBMITTED}, gen=None)
        out = run(b.steer("juliet", "sess", "hello"))
        self.assertEqual((out["mode"], out["why"]), ("sent", "idle"))
        self.assertEqual(b.methods(), ["prompt.submit"])
        b = Scripted({"session.steer": GatewayError(4001, "stale_generation", {"reason": "stale_generation"}),
                      "prompt.submit": SUBMITTED})
        out = run(b.steer("juliet", "sess", "hello"))
        self.assertEqual((out["mode"], out["why"]), ("sent", "idle"))
        self.assertEqual(b.methods(), ["session.steer", "prompt.submit"])

    def test_rejected_after_delivery_is_never_resent(self):
        b = Scripted({"session.steer": {"status": "rejected", "text": "x", "execution_generation": 7}})
        with self.assertRaises(GatewayError):
            run(b.steer("juliet", "sess", "x"))
        self.assertNotIn("prompt.submit", b.methods())

    def test_rejected_but_undelivered_is_queued(self):
        b = Scripted({"session.steer": {"status": "rejected", "delivered": False}, "prompt.submit": SUBMITTED})
        out = run(b.steer("juliet", "sess", "x"))
        self.assertEqual((out["mode"], out["why"]), ("queued", "no_agent"))
        self.assertEqual(b.methods(), ["session.steer", "prompt.submit"])

    def test_attachments_cannot_steer_and_are_queued(self):
        b = Scripted({"prompt.submit": SUBMITTED})
        out = run(b.steer("juliet", "sess", "see image", ["handle"]))
        self.assertEqual((out["mode"], out["why"]), ("queued", "attachments"))
        self.assertEqual(b.methods(), ["prompt.submit"])

    def test_unsupported_agent_is_queued_with_a_message(self):
        b = Scripted({"session.steer": GatewayError(4001, "unsupported_control", {"reason": "unsupported_control"}),
                      "prompt.submit": SUBMITTED})
        out = run(b.steer("juliet", "sess", "x"))
        self.assertEqual((out["mode"], out["why"]), ("queued", "unsupported"))
        self.assertIn("cannot be steered", out["message"])

    def test_queued_bubble_uses_native_verb_when_offered(self):
        row = {**ROW, "controls": ["steer", "replace"]}
        b = Scripted({"prompt.steer_queued": {"admission_id": "adm1", "status": "started"}}, [row])
        out = run(b.steer_queued("juliet", "sess", "adm1"))
        self.assertEqual((out["mode"], out["via"]), ("steered", "gateway"))
        self.assertEqual(b.methods(), ["prompt.steer_queued"])

    def test_queued_bubble_falls_back_to_cancel_plus_steer(self):
        b = Scripted({"prompt.cancel": {}, "session.steer": {"status": "queued"}}, [ROW])
        out = run(b.steer_queued("juliet", "sess", "adm1"))
        self.assertEqual((out["mode"], out["via"]), ("steered", "cancel+steer"))
        self.assertEqual(b.methods(), ["prompt.cancel", "session.steer"])
        self.assertEqual(b.calls[1][1]["text"], "do it differently")

    def test_native_refusal_unsupported_then_fallback(self):
        row = {**ROW, "controls": None}   # an older gateway lists no controls: try native first
        b = Scripted({"prompt.steer_queued": GatewayError(4001, "unsupported_control", {"reason": "unsupported_control"}),
                      "prompt.cancel": {}, "session.steer": {"status": "queued"}}, [row])
        out = run(b.steer_queued("juliet", "sess", "adm1"))
        self.assertEqual(out["via"], "cancel+steer")
        self.assertEqual(b.methods(), ["prompt.steer_queued", "prompt.cancel", "session.steer"])

    def test_fallback_that_cannot_steer_requeues_not_drops(self):
        b = Scripted({"prompt.cancel": {}, "session.steer": {"status": "rejected", "delivered": False},
                      "prompt.submit": SUBMITTED}, [ROW])
        out = run(b.steer_queued("juliet", "sess", "adm1"))
        self.assertEqual(out["mode"], "queued")
        self.assertEqual(b.methods(), ["prompt.cancel", "session.steer", "prompt.submit"])
        self.assertEqual(b.calls[-1][1]["text"], "do it differently")

    def test_attachment_row_is_refused_without_cancelling(self):
        b = Scripted({}, [{**ROW, "media_count": 1}])
        with self.assertRaises(GatewayError) as cm:
            run(b.steer_queued("juliet", "sess", "adm1"))
        self.assertIn("attachment", cm.exception.message)
        self.assertEqual(b.methods(), [])

    def test_message_already_taken_is_reported(self):
        b = Scripted({})
        with self.assertRaises(GatewayError) as cm:
            run(b.steer_queued("juliet", "sess", "gone"))
        self.assertIn("no longer queued", cm.exception.message)
        b = Scripted({"prompt.cancel": GatewayError(4001, "admission_started", {"reason": "admission_started"})}, [ROW])
        with self.assertRaises(GatewayError):
            run(b.steer_queued("juliet", "sess", "adm1"))
        self.assertNotIn("session.steer", b.methods())


if __name__ == "__main__":
    unittest.main()
