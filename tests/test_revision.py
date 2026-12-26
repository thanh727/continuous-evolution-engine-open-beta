from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee import learning, revision
from test_selective import Fixture, assessment, event


def revision_event(index, phase, *, defect=None, attempt=None, outcome=None, reference=None, assessment=None):
    return dict(schema="cee.revision.v1",session=f"session-{index}",task="task",artifact="controlled-video",
                revision=f"v{index}",predecessor=f"v{index-1}" if index>1 else None,
                artifact_sha256=str(index)*64,phase=phase,defect=defect,attempt=attempt,
                requested_change="improve-"+str(defect) if phase=="FEEDBACK_RECORDED" else None,
                attempted_modification="adjust-"+str(defect) if phase=="REVISED" else None,outcome=outcome,
                reference=reference or "phase-evidence",validation_method="matched_replay" if phase=="VERIFIED" else None,limitations=["controlled_only"],assessment=assessment)


class RevisionTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.fixture=Fixture(Path(temp.name).resolve())

    def test_controlled_video_revisions_keep_failed_fixes_and_later_feedback(self):
        f=self.fixture
        for version in range(1,5):
            self.assertEqual(f.submit("artifact_observation",revision_event(version,"PRODUCED")),{"revision_produced":1})
            if version>1:
                previous=["gaze","performance","identity"][:version-1]
                for defect in previous:
                    f.submit("artifact_observation",revision_event(version,"REVISED",defect=defect,attempt=f"attempt-{version}"))
                    result="pass" if version==4 and defect!="performance" else "partial"
                    f.submit("artifact_review",revision_event(version,"VERIFIED",defect=defect,
                                attempt=f"attempt-{version}",outcome=result,reference="matched_replay"),"reviewer")
            if version<4:
                issue=["gaze","performance","identity"][version-1]
                f.submit("artifact_review",revision_event(version,"EVALUATED",defect=issue,outcome="fail"),"reviewer")
                payload=event(details=assessment(issue,"OWNER_CORRECTION"),trigger="feedback",
                              feedback_class="reusable_feedback",feedback_reference="owner-feedback",
                              session=f"later-session-{version}",artifact={"artifact":"controlled-video","revision":f"v{version}"})
                change=revision_event(version,"FEEDBACK_RECORDED",defect=issue,reference="owner-feedback",
                                      assessment=payload)|{"session":f"later-session-{version}"}
                self.assertEqual(f.submit("artifact_feedback",change,"owner"),{"LEARNING_CANDIDATE":1})
                self.assertFalse(f.guide())
        topics={x["guidance"] for x in f.guide()}
        self.assertEqual(topics,{"check_gaze","check_identity"})
        history=revision.timeline(f.registry,f.scope,"controlled","controlled-video",100)
        self.assertTrue(any(r["phase"]=="VERIFIED" and r["defect"]=="performance" and r["outcome"]=="partial" for r in history))
        with f.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM lessons").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM artifact_pending").fetchone()[0],0)
            self.assertEqual(db.execute("SELECT count(*) FROM artifact_lessons").fetchone()[0],9)

    def test_late_dependency_and_concurrent_learning(self):
        f=self.fixture
        before=revision_event(1,"EVALUATED",defect="gaze",outcome="fail")
        self.assertEqual(f.submit("artifact_review",before,"reviewer"),{"revision_link_pending":1})
        f.send("artifact_observation",revision_event(1,"PRODUCED"))
        with ThreadPoolExecutor(max_workers=2) as workers:
            results=list(workers.map(lambda _:learning.process(f.registry),range(2)))
        self.assertEqual(sum(r["processed"] for r in results),1)
        with f.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM artifact_events").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM artifact_pending").fetchone()[0],0)

    def test_feedback_cannot_approve_fix_and_improvement_plan_is_scoped(self):
        f=self.fixture
        payload=event(details=assessment("diagram","OWNER_CORRECTION"),trigger="feedback",
                      feedback_class="reusable_feedback",feedback_reference="owner-feedback")
        f.submit("owner_event",payload,"owner")
        lesson=f.target("diagram")
        self.assertFalse(f.guide())
        unauthorized=dict(schema="cee.review.v1",lesson=lesson,revision=1,subject="candidate",
                          reference="owner-feedback",validation="matched_replay",metric="guidance_validation",
                          eligible=True,successful=True)
        with self.assertRaises(ValueError):
            f.submit("review_event",unauthorized,"owner")
        with f.registry.connection() as db:
            ref=db.execute("SELECT evidence FROM lesson_sources").fetchone()[0]
        plan=dict(schema="cee.improvement.v1",lesson=lesson,revision=1,trigger="owner-feedback",evidence=[ref],
                  target_version="2",target_digest="c"*64,problem="diagram",cause=None,change="check_diagram",
                  applicability="controlled",limitations=["one_case"],benefit="quality",risks=["missed_edge"],
                  validation="matched_replay",authority="scoped_owner",rollback="restore_previous")
        self.assertEqual(f.submit("improvement_plan",plan),{"improvement_candidate":1})
        self.assertEqual(f.verify(lesson),{"validated":1})
        self.assertTrue(f.guide())
