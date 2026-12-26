from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee import patches
from cee.store import scope_key
from test_selective import Fixture,assessment,event


class GovernanceTests(unittest.TestCase):
    def test_patch_is_scoped_regression_evidence_and_never_install_authority(self):
        with TemporaryDirectory() as tmp:
            f=Fixture(Path(tmp).resolve())
            f.submit("selective_event",event(details=assessment()))
            lesson=f.target("gaze")
            f.verify(lesson)
            with f.registry.connection() as db:
                evidence=db.execute("SELECT evidence FROM lesson_sources WHERE lesson=?",(lesson,)).fetchone()[0]
            proposal=dict(schema="cee.improvement.v1",lesson=lesson,revision=1,trigger="confirmed",evidence=[evidence],
                          target_version="2",target_digest="a"*64,problem="gaze",cause=None,change="verify_gaze",
                          applicability="same-angle",limitations=[],benefit="consistency",risks=["new-layout"],
                          validation="matched_replay",authority="scoped_owner",rollback="restore-prior")
            self.assertEqual(f.submit("improvement_plan",proposal),{"improvement_candidate":1})
            with f.registry.connection() as db:
                plan=db.execute("SELECT id FROM improvement_plans").fetchone()[0]
            candidate=dict(schema="cee.patch-candidate.v1",plan=plan,lesson=lesson,baseline_manifest="1"*64,
                           candidate_manifest="2"*64,current_source_digest=f.scope["source_digest"],
                           files=[dict(path="skills/testing/SKILL.md",before="3"*64,after="4"*64)],
                           regression="matched_replay",risk="unseen-layout")
            self.assertEqual(f.submit("patch_candidate",candidate|{"current_source_digest":"5"*64}),
                             {"patch_source_revision_mismatch":1})
            self.assertEqual(f.submit("patch_candidate",candidate),{"patch_candidate_recorded":1})
            card,=patches.describe(f.registry,f.scope,"controlled")
            review=dict(schema="cee.patch-review.v1",patch=card["patch"],baseline_manifest="1"*64,
                        candidate_manifest="2"*64,regression="matched_replay",outcome="pass",reference="independent-regression")
            with self.assertRaises(ValueError):
                f.submit("patch_review",review)
            self.assertEqual(f.submit("patch_review",review|{"candidate_manifest":"6"*64},"reviewer"),
                             {"patch_review_digest_mismatch":1})
            self.assertEqual(f.submit("patch_review",review,"reviewer"),{"patch_regression_pass":1})
            self.assertFalse(patches.describe(f.registry,f.scope,"controlled")[0]["automatic_install"])
            self.assertFalse(patches.describe(f.registry,f.scope|{"workspace":"other"},"controlled"))
