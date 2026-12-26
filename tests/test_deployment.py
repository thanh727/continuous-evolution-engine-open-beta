from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee.store import encode
from cee.upgrade import CEE_GATES
from cee.registry import Registry
from scripts.deploy_macos import acceptance_gate, archive_reverted_install, launcher_directory, normalized
from scripts.verify_runtime import merge_policy


class DeploymentTests(unittest.TestCase):
    def test_preflight_binds_candidate_and_all_gates(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            (root/"RELEASE.json").write_text(encode({"commit":"a"*40,"version":"0.1.0"}))
            approval = root/"preflight.json"
            evidence = {"schema":"cee.deployment-preflight.v1","manifest":"b"*64,"commit":"a"*40,
                        "external_model_calls":0,"passed":sorted(CEE_GATES),
                        "verification_authority":"deterministic_offline_checks"}
            approval.write_text(encode(evidence))
            self.assertEqual(acceptance_gate(root, "b"*64, approval), evidence)
            with self.assertRaises(ValueError):
                acceptance_gate(root, "c"*64, approval)
            approval.write_text(encode(evidence | {"passed":[]}))
            with self.assertRaises(ValueError):
                acceptance_gate(root, "b"*64, approval)

    def test_no_duplicates_and_config_changes_are_scoped(self):
        original = b"# CRO-FIRST Resource Policy\n<!-- End CRO Observe managed instructions -->\n"
        block = b"<!-- CEE-LAST managed block v1 -->\n## CEE-LAST\n"
        merged = merge_policy(original, block)
        self.assertTrue(merged.startswith(original))
        with self.assertRaises(ValueError):
            merge_policy(merged, block)
        current_block = block.replace(b"block v1", b"block v11")
        self.assertIn(current_block, merge_policy(original, current_block))
        with self.assertRaises(ValueError):
            merge_policy(merged, current_block)
        unrelated = {"model": "fixture", "plugins": {"cro@cro-local": {"enabled": True}}}
        installed = {"model": "fixture", "plugins": {
            "cro@cro-local": {"enabled": True}, "cee@cee-local": {"enabled": True}},
            "marketplaces": {"cee-local": {"source": "local"}}}
        self.assertEqual(normalized(installed), unrelated)

    def test_recovery_archives_configuration_and_preserves_current_registry(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            state = Registry(root/"state")
            (state.directory/"release").mkdir()
            (state.directory/"rollback").mkdir()
            (state.directory/"rollback"/"AGENTS.md").write_text("original")
            (state.directory/"deployment.json").write_text(encode(
                {"status":"rolled_back","registry_preserved":True,"manifest":"f"*64}))
            with state.connection() as db:
                db.execute("INSERT INTO controls VALUES ('fixture','true')")
            bin_path=launcher_directory(state)
            self.assertEqual(launcher_directory(state),bin_path)
            archive_reverted_install(state)
            self.assertEqual(launcher_directory(state),bin_path)
            backups=list((state.directory/"previous").glob("*/registry-before-recovery.sqlite"))
            self.assertEqual(len(backups),1)
            self.assertEqual((backups[0].parent/"rollback"/"AGENTS.md").read_text(),"original")
            with state.connection() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM controls").fetchone()[0],1)
