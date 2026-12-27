"""Offline concurrency and usage safeguards. No model or catalog access."""

import io
import json
import queue
import unittest

from tools.claims.engine import Engine, failure


class TransportTests(unittest.TestCase):
    def test_interleaved_replies_are_isolated(self):
        server = Engine.__new__(Engine)
        server.streams = {x: queue.SimpleQueue() for x in ("reader", "review")}
        server.pending = {i: queue.SimpleQueue() for i in [3, 4]}
        messages = [
            {"id": 4, "result": "four"},
            {"method": "item/completed", "params": {"threadId": "reader", "turnId": "t1"}},
            {"method": "turn/completed", "params": {"threadId": "review", "turn": {"id": "t2"}}},
            {"method": "turn/completed", "params": {"threadId": "reader", "turn": {"id": "t1"}}},
            {"id": 3, "result": "three"},
        ]
        from types import SimpleNamespace

        server.proc = SimpleNamespace(
            stdout=io.StringIO("".join(json.dumps(m) + "\n" for m in messages))
        )
        server.pump()
        self.assertEqual(server.pending[3].get_nowait()["result"], "three")
        self.assertEqual(server.pending[4].get_nowait()["result"], "four")
        self.assertEqual(server.streams["reader"].get_nowait()[0], "item/completed")
        self.assertEqual(server.streams["reader"].get_nowait()[1]["turn"]["id"], "t1")
        self.assertEqual(server.streams["review"].get_nowait()[1]["turn"]["id"], "t2")
        self.assertTrue(server.closed)

    def test_usage_stop_is_sticky(self):
        for info in (
            {"ordinaryUsageAllowed": False},
            {"rateLimits": {"primary": {"usedPercent": 100}}},
            {"rateLimits": {"spendControlReached": True}},
        ):
            server = Engine.__new__(Engine)
            server.blocked = False
            server.update_limits(info)
            server.update_limits({"rateLimits": {"primary": {"usedPercent": 2}}})
            self.assertTrue(server.blocked)

    def test_usage_and_transient_throttle_are_distinct(self):
        self.assertEqual(failure("usageLimitExceeded").status, "quota")
        self.assertEqual(failure("rateLimitExceeded").status, "throttle")
        self.assertEqual(failure("serverOverloaded").status, "throttle")
        self.assertNotEqual(failure("context length limit").status, "quota")

    def test_usage_poll_error_is_distinct_from_an_inference_error(self):
        error = failure(
            "Failed to fetch rate limits: 503 private detail", "account/rateLimits/read"
        )
        self.assertEqual(error.status, "account_check")
        self.assertIn("503", str(error))
        self.assertNotIn("private detail", str(error))
        self.assertEqual(failure("usageLimitExceeded", "account/rateLimits/read").status, "quota")
        self.assertEqual(failure("429 Too Many Requests", "turn/start").status, "throttle")
