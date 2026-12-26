import json
import tempfile
import unittest
from pathlib import Path

from cee.registry import Registry
from cee.spool import drain


class SpoolTests(unittest.TestCase):
    def test_partial_delivery_resume_and_no_repeat_reads(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "state")
            spool = root / "events"
            spool.touch(mode=0o600)
            options = {
                "workspace": "enrolled", "runtime_version": "0.166.0", "source_digest": "d" * 64,
            }
            line = json.dumps({
                "method": "turn/completed",
                "params": {"threadId": "session", "turn": {"id": "task", "status": "completed"}},
            })
            spool.write_text(line)
            self.assertEqual(drain(registry, spool, **options)["processed"], 0)
            with spool.open("a") as stream:
                stream.write("\n")
            self.assertEqual(drain(registry, spool, **options)["processed"], 1)
            self.assertEqual(drain(registry, spool, **options)["processed"], 0)
            spool.write_text("")
            with self.assertRaisesRegex(ValueError, "truncated"):
                drain(registry, spool, **options)

    def test_rejection_preserves_position_for_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            registry = Registry(root / "state")
            spool = root / "events"
            spool.touch(mode=0o600)
            options = {
                "workspace": "enrolled", "runtime_version": "0.166.0", "source_digest": "d" * 64,
            }
            spool.write_text("broken\n")
            with self.assertRaises(ValueError):
                drain(registry, spool, **options)
            spool.write_text('{"method":"thread/closed","params":{"threadId":"session"}}\n')
            self.assertEqual(drain(registry, spool, **options)["processed"], 1)
