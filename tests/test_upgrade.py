import json
from pathlib import Path
from unittest import TestCase, mock

from cee import upgrade
from cee.store import encode
from test_trust import SCOPE
import test_learning


class UpgradeTests(TestCase):
    def setUp(self):
        fixture = test_learning.LearningTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.fixture = fixture
        self.registry = fixture.registry
        self.source = fixture.root / "package"
        self.source.mkdir()
        (self.source / "method.py").write_text("VALUE = 1\n")
        manifest = upgrade.make_manifest({"method.py": b"VALUE = 1\n"}, SCOPE["package"], SCOPE["version"])
        (self.source / upgrade.MARKER).write_text(encode(manifest))

    def approvals(self, staged, *, gates=None, basis="controlled"):
        payload = {k: staged[k] for k in ("target", "version", "package", "manifest")}
        send = self.fixture.send
        send("owner", "approve_upgrade", "deploy", payload | {"approval_reference": "fixture-owner"}, basis)
        send("owner", "approve_rollback", "revert", payload | {"approval_reference": "fixture-owner"}, basis)
        send("peer", "accept_package", "regressions",
             payload | {"reference": "fixture-review", "gates": gates or ["package_regression"]}, basis)

    def test_requires_attestations_and_rolls_back_without_discarding_learning(self):
        staged = upgrade.stage(self.registry, self.source, "fixture")
        with self.assertRaisesRegex(ValueError, "approve_upgrade"):
            upgrade.activate(self.registry, "fixture", staged["manifest"], SCOPE)
        self.approvals(staged)
        marker = upgrade.activate(self.registry, "fixture", staged["manifest"], SCOPE)
        self.fixture.candidate(test_learning.proposal())
        result = upgrade.rollback(self.registry, "fixture", marker["transaction"], SCOPE)
        self.assertIsNone(result["active"])
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM lessons").fetchone()[0], 1)
            self.assertEqual(db.execute("SELECT stage FROM upgrades ORDER BY seq DESC LIMIT 1").fetchone()[0],
                             "rolled_back")

    def test_manifest_and_concurrent_or_failed_activation(self):
        link = self.source / "linked"
        link.symlink_to(self.source / "method.py")
        with self.assertRaises(ValueError):
            upgrade.stage(self.registry, self.source, "fixture")
        link.unlink()
        with upgrade.lock(self.registry, "upgrade.lock"), self.assertRaises(BlockingIOError):
            upgrade.stage(self.registry, self.source, "fixture")
        staged = upgrade.stage(self.registry, self.source, "fixture")
        self.approvals(staged)
        real = upgrade.verify_stage
        observed = []
        def fail_after_switch(*args):
            observed.append(1)
            if len(observed) == 2:
                raise ValueError("fixture post-activation rejection")
            return real(*args)
        with mock.patch.object(upgrade, "verify_stage", side_effect=fail_after_switch):
            with self.assertRaisesRegex(ValueError, "post-activation"):
                upgrade.activate(self.registry, "fixture", staged["manifest"], SCOPE)
        area = self.registry.directory / "packages" / "fixture"
        self.assertFalse((area / "active.json").exists())
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT stage FROM upgrades ORDER BY seq DESC LIMIT 1").fetchone()[0],
                             "automatic_rollback")
        backup = list((area / "backups").glob("*/registry.sqlite"))
        self.assertEqual(len(backup), 1)

    def test_changed_payload_fails_before_stage(self):
        (self.source / "method.py").write_text("VALUE = 2\n")
        with self.assertRaisesRegex(ValueError, "exactly match"):
            upgrade.stage(self.registry, self.source, "fixture")
