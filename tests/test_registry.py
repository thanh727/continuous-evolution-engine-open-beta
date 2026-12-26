import concurrent.futures
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cee.registry import Registry, SCOPE


class RegistryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.registry = Registry(Path(temporary.name) / "state")
        self.receipt = {
            "schema": "cee.receipt.v1",
            "workspace": "alpha",
            "package": "example",
            "skill": "demo",
            "version": "1",
            "source_digest": "a" * 64,
            "session": "session-a",
            "task": "task-a",
            "event": "task",
            "usage": "used",
            "outcome": "success",
            "basis": "synthetic",
        }

    def scope(self, **changes):
        receipt = self.receipt | changes
        return [receipt[key] for key in SCOPE]

    def test_replay_and_scope(self):
        self.assertEqual(self.registry.record(self.receipt)["status"], "recorded")
        self.assertEqual(self.registry.record(self.receipt)["status"], "duplicate")
        self.assertEqual(self.registry.receipts(self.scope()), [self.receipt])
        self.assertEqual(self.registry.receipts(self.scope(workspace="beta")), [])
        self.assertEqual(self.registry.receipts(self.scope(version="2")), [])
        self.assertEqual(self.registry.receipts(self.scope(source_digest="b" * 64)), [])

    def test_concurrent_replay(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(self.registry.record, [self.receipt] * 12))
        self.assertEqual(sum(result["status"] == "recorded" for result in results), 1)

    def test_transaction_rollback_and_retry(self):
        with self.registry.connection() as db:
            db.execute("""
                CREATE TRIGGER reject_cursor BEFORE INSERT ON cursors
                BEGIN SELECT RAISE(ABORT, 'injected failure'); END
            """)
        with self.assertRaises(sqlite3.IntegrityError):
            self.registry.record(self.receipt)
        self.assertEqual(self.registry.receipts(self.scope()), [])
        with self.registry.connection() as db:
            db.execute("DROP TRIGGER reject_cursor")
        self.assertEqual(self.registry.record(self.receipt)["status"], "recorded")

    def test_rejects_extra_fields_and_invalid_identifiers(self):
        for changes in ({"approval": True}, {"workspace": "../beta"}, {"session": []}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.registry.record(self.receipt | changes)
        self.assertEqual(self.registry.receipts(self.scope()), [])

    def test_rejects_symlink_database(self):
        directory = self.registry.directory.parent / "other"
        directory.mkdir(mode=0o700)
        (directory / "registry.sqlite").symlink_to(self.registry.database)
        with self.assertRaises(OSError):
            Registry(directory)
