import tempfile
import unittest
from pathlib import Path

from cee.observe import project, reconcile
from cee.registry import Registry


class ObservationTests(unittest.TestCase):
    scope = {"workspace": "enrolled", "runtime_version": "0.166.0", "source_digest": "b" * 64}

    def test_reconciles_terminal_turns_and_deduplicates_live_delivery(self):
        turn = {"id": "turn-a", "status": "completed", "items": ["private content"]}
        live = project("turn/completed", {"threadId": "fork-a", "turn": turn}, **self.scope)
        snapshot = [{"id": "active", "status": "inProgress"}, {"status": []}, None, turn]
        replay = list(reconcile(snapshot, "fork-a", **self.scope))
        self.assertEqual(replay, [live])
        self.assertEqual(live["usage"], "uncertain")
        self.assertNotIn("private content", str(live))
        with tempfile.TemporaryDirectory() as directory:
            registry = Registry(Path(directory) / "registry")
            self.assertEqual(registry.record(live)["status"], "recorded")
            self.assertEqual(registry.record(replay[0])["status"], "duplicate")

    def test_interrupt_then_complete_and_no_inferred_closure(self):
        turns = [
            {"id": "turn-a", "status": "interrupted"},
            {"id": "turn-b", "status": "completed"},
        ]
        receipts = list(reconcile(turns, "thread-a", **self.scope))
        self.assertEqual([receipt["event"] for receipt in receipts], ["interrupted", "task"])
        close = project("thread/closed", {"threadId": "thread-a"}, **self.scope)
        self.assertEqual(close["event"], "closure")
        self.assertEqual(close["outcome"], "pending")

    def test_malformed_and_unknown_notification(self):
        for method, params in (
            ("invented", {}),
            ("thread/closed", {}),
            ("turn/completed", {"turn": {"status": "inProgress"}}),
        ):
            with self.subTest(method=method, params=params), self.assertRaises(ValueError):
                project(method, params, **self.scope)
