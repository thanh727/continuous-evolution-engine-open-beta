from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee import learning, service
from cee.improvement import pending
from cee.registry import Registry
from test_selective import Fixture, assessment, event
from test_trust import SCOPE


class ScenarioTests(unittest.TestCase):
    def test_named_controlled_packages_keep_exact_scope_and_review_authority(self):
        scenarios=[("SEB","scientific-validation","causal_claim","OWNER_CORRECTION"),
                   ("EB","editorial-review","omitted_negative_control","REVIEW_GAP"),
                   ("APS","academic-slide-design","unclear_axis","NEW_REQUIREMENT"),
                   ("BSS","software-maintenance","data_migration","NEW_DEFECT"),
                   ("cro","resource-director","retrieval_failure","NEW_DEFECT")]
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            for package,skill,problem,category in scenarios:
                folder=root/package
                folder.mkdir()
                scope=SCOPE|{"package":package,"skill":skill}
                fixture=Fixture(folder,scope)
                p=event(details=assessment(problem,category))
                if category=="OWNER_CORRECTION":
                    p|={"feedback_class":"reusable_feedback","feedback_reference":"scoped-owner-feedback"}
                    result=fixture.submit("owner_event",p,"owner")
                else:
                    result=fixture.submit("selective_event",p)
                self.assertEqual(result,{"LEARNING_CANDIDATE":1})
                self.assertFalse(fixture.guide())
                lesson=fixture.target(problem)
                self.assertEqual(fixture.verify(lesson),{"validated":1})
                self.assertEqual(fixture.guide()[0]["guidance"],"check_"+problem)
                self.assertFalse(fixture.guide(scope|{"skill":"different"}))
                self.assertEqual(pending(fixture.registry,scope,"controlled"),[])
                self.assertFalse(learning.guidance(fixture.registry,scope,task_family="fixture",environment="offline",
                                                    facts=["comparable"])["guidance"])

    def test_verified_feedback_rate_and_reports_do_not_turn_unknown_into_zero(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()
            f=Fixture(root)
            f.submit("selective_event",event(usage="NOT_USED"))
            detail=assessment("reported_issue","OWNER_CORRECTION")
            p=event(details=detail,feedback_class="reusable_feedback",feedback_reference="reviewed-quote",
                    policy_reference="effective-instructions",session="second-session")
            f.submit("owner_event",p,"owner")
            lesson=f.target("reported_issue")
            f.verify(lesson)
            for index,successful in enumerate((True,False)):
                p=dict(schema="cee.review.v1",lesson=None,revision=None,subject="eligible-"+str(index),
                       reference="independent-sample",validation=None,metric="feedback_capture",eligible=True,
                       successful=successful)
                f.submit("review_event",p,"reviewer")
            with f.registry.connection() as db:
                report=service.daily(db,datetime.now(service.ZONE).date())["selective_learning"]
            metrics=report["effectiveness"]["controlled"]
            self.assertEqual(metrics["feedback_capture"],dict(numerator=1,denominator=2,reviewed=2,rate=.5))
            self.assertIsNone(metrics["learning_precision"]["rate"])
            self.assertEqual(metrics["feedback_to_guidance"]["sample_size"],1)
            self.assertEqual(report["session_coverage"]["controlled"]["selective_sessions"],2)
            self.assertEqual(report["session_coverage"]["controlled"]["policy_evidence_sessions"],1)
