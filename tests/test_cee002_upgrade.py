from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee.registry import Registry
from cee.store import encode, now
from scripts.upgrade_cee002 import backup_registry, replace_policy, verify_registry


class UpgradeContinuityTests(unittest.TestCase):
    def test_managed_section_edit_leaves_surrounding_bytes_and_rejects_duplicates(self):
        previous=(b"prefix\r\n<!-- End CRO Observe managed instructions -->\n\n"
                  b"<!-- CEE-LAST managed block v1 -->\n## CEE-LAST\nold\n<!-- End CEE-LAST managed block -->"
                  b"\n\nother instructions\n")
        updated=b"<!-- CEE-LAST managed block v2 -->\n## CEE-LAST\nnew\n<!-- End CEE-LAST managed block -->\n"
        output=replace_policy(previous,updated)
        self.assertTrue(output.startswith(previous.split(b"<!-- CEE-LAST",1)[0]))
        self.assertTrue(output.endswith(b"\n\nother instructions\n"))
        with self.assertRaises(ValueError):
            replace_policy(output,updated)

    def test_registry_migration_keeps_evidence_and_cursor_and_detects_loss(self):
        with TemporaryDirectory() as directory:
            root=Path(directory).resolve()
            registry=Registry(root/"state")
            with registry.connection() as db:
                db.execute("INSERT INTO learning_cursor VALUES ('lessons',9)")
                db.execute("""INSERT INTO evidence(identity,scope,kind,basis,actor,at,payload) VALUES (?,?,?,?,?,?,?)""",
                           ("existing-evidence","scope","lifecycle","observed","cro",now(),encode({"task":"historic"})))
                db.execute("INSERT INTO receipts_v2 VALUES (?,?,?,?)",("existing-evidence","digest","verified",1))
            backup=root/"registry.sqlite"
            backup_registry(registry,backup)
            with registry.connection() as db:
                db.execute("UPDATE learning_cursor SET seq=13")
            self.assertEqual(verify_registry(registry,backup)["evidence"],1)
            with registry.connection() as db:
                db.execute("DELETE FROM evidence")
            with self.assertRaises(ValueError):
                verify_registry(registry,backup)
