from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee import learning, selective
from cee.intake import receive
from cee.registry import Registry
from cee.store import digest, scope_key
from cee.trust import enroll, sign
from test_trust import SCOPE, credential, message


def assessment(problem="gaze", category="NEW_DEFECT", **changes):
    return dict(category=category,scope_level="SKILL_SPECIFIC",problem=problem,reference="method-evidence",
                source_sha256="a"*64,signature_fields=["structural_mismatch"],facts=["same_conditions"],
                root_cause=None,validation=None,relationship=None,relationship_reference=None,
                proposal=dict(topic=problem,category="failure_pattern",finding="behavior_mismatch",
                              guidance="check_"+problem,authority="fixture-reference",
                              applicability=dict(task_family="fixture",environment="offline",requires=["comparable"])),
                limitations=["controlled_only"],exclusions=["incompatible_layout"],required_validation="matched_replay",
                promotion_authority="independent_review")|changes


def event(*, usage="USED", details=None, **changes):
    return dict(schema="cee.selective.v1",session="session",task="task",usage=usage,
                usage_reference="executed-workflow" if usage=="USED" else None,policy_reference=None,
                trigger="completion",feedback_class="ordinary",feedback_reference=None,
                opportunity="material" if details else "none",general_workflow=False,assessment=details,artifact=None)|changes


class Fixture:
    def __init__(self,root,scope=None):
        self.root=root
        self.registry=Registry(root/"state")
        self.scope=scope or SCOPE
        self.keys={}
        self.counter=0
        self.add_scope(self.scope, "")

    def add_scope(self,scope,suffix):
        for actor,role in (("observer","observer"),("reviewer","reviewer"),("owner","owner")):
            name=actor+suffix
            self.counter+=1
            self.keys[name]=credential(self.root,name,self.counter)
            enroll(self.registry,name,role,scope,["controlled"],self.keys[name])

    def send(self,kind,p,actor="observer",scope=None,identity=None):
        self.counter+=1
        record=message(actor,kind,identity or ("e"+str(self.counter)),p,scope=scope or self.scope,basis="controlled")
        result=receive(self.registry,record,sign(record,self.keys[actor]),self.keys[actor])
        return result

    def submit(self,kind,p,actor="observer",scope=None,identity=None):
        self.send(kind,p,actor,scope,identity)
        return learning.process(self.registry)["outcomes"]

    def target(self,problem):
        with self.registry.connection() as db:
            return db.execute("SELECT lesson FROM selective_targets WHERE scope=? AND problem=?",
                              (scope_key(self.scope),problem)).fetchone()[0]

    def verify(self,lesson,revision=1):
        review=dict(schema="cee.review.v1",lesson=lesson,revision=revision,subject="check-"+str(revision),
                    reference="independent-replay",validation="matched_replay",metric="guidance_validation",
                    eligible=True,successful=True)
        return self.submit("review_event",review,"reviewer")

    def guide(self,scope=None, facts=None):
        return learning.guidance(self.registry,scope or self.scope,task_family="fixture",environment="offline",
                                 basis="controlled",facts=facts or ["comparable"])["guidance"]


class SelectiveTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.f=Fixture(Path(tmp.name).resolve())

    def test_no_learning_fast_paths_and_uncertain_usage(self):
        f=self.f
        for usage in ("NOT_USED","DISCOVERED","INSTALLED","INSTRUCTIONS_READ"):
            self.assertEqual(f.submit("selective_event",event(usage=usage,details=assessment())),
                             {"SKIP_NO_SKILL_USED":1})
        self.assertEqual(f.submit("selective_event",event()),{"SKIP_NO_NEW_EVIDENCE":1})
        self.assertEqual(f.submit("selective_event",event(usage="USAGE_UNCERTAIN",details=assessment())),
                         {"INSUFFICIENT_EVIDENCE":1})
        self.assertEqual(f.submit("selective_event",event(details=assessment(),trigger="generated_guidance")),
                         {"SKIP_NO_IMPROVEMENT_OPPORTUNITY":1})
        self.assertFalse(f.guide())

    def test_separate_skill_targets_and_cursors(self):
        f=self.f
        other=f.scope|{"skill":"other-skill"}
        f.add_scope(other,"-else")
        self.assertEqual(f.submit("selective_event",event(details=assessment())),{"LEARNING_CANDIDATE":1})
        self.assertEqual(f.submit("selective_event",event(usage="DISCOVERED",details=assessment()),
                                  "observer-else",other),{"SKIP_NO_SKILL_USED":1})
        with f.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM selective_cursors").fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*) FROM selective_targets").fetchone()[0],1)

    def test_exact_equivalent_corroboration_new_cause_validation_conflict_and_ambiguous(self):
        f=self.f
        first=assessment()
        self.assertEqual(f.submit("selective_event",event(details=first)),{"LEARNING_CANDIDATE":1})
        f.submit("selective_event",event(details=first,session="another"))
        f.submit("selective_event",event(details=first|{"source_sha256":"b"*64,"reference":"different-bytes"}))
        f.submit("selective_event",event(details=first|{"source_sha256":"c"*64,"facts":["new_conditions"],
                    "relationship":"CORROBORATING_EVIDENCE","relationship_reference":"fixture-review"}))
        f.submit("selective_event",event(details=first|{"source_sha256":"d"*64,"root_cause":"tracking"}))
        f.submit("selective_event",event(details=first|{"source_sha256":"e"*64,"validation":"comparison",
                    "relationship":"NEW_VALIDATION_EVIDENCE","relationship_reference":"comparison"}))
        f.submit("selective_event",event(details=first|{"source_sha256":"f"*64,"facts":["ambiguous"]}))
        lesson=f.target("gaze")
        self.assertEqual(f.verify(lesson),{"validated":1})
        self.assertTrue(f.guide())
        self.assertFalse(f.guide(f.scope|{"version":"2"}))
        self.assertFalse(f.guide(facts=["comparable","incompatible_layout"]))
        f.submit("selective_event",event(details=first|{"source_sha256":"0"*64,"relationship":"CONFLICTING_EVIDENCE",
                                                        "relationship_reference":"reviewed-conflict"}))
        self.assertFalse(f.guide())
        with f.registry.connection() as db:
            relations={r[0] for r in db.execute("SELECT relationship FROM selective_decisions")}
        self.assertTrue({"EXACT_DUPLICATE","SEMANTICALLY_EQUIVALENT","CORROBORATING_EVIDENCE","NEW_ROOT_CAUSE",
                         "NEW_VALIDATION_EVIDENCE","CONFLICTING_EVIDENCE","INSUFFICIENT_EVIDENCE"}<=relations)

    def test_owner_directive_project_local_and_optout(self):
        f=self.f
        directive=event(usage="NOT_USED",feedback_class="development_directive",feedback_reference="owner-task")
        with self.assertRaises(ValueError):
            f.submit("selective_event",directive)
        self.assertEqual(f.submit("owner_event",directive,"owner"),{"OWNER_DIRECTIVE":1})
        local=event(details=assessment(scope_level="ARTIFACT_SPECIFIC"),feedback_class="artifact_revision",
                    feedback_reference="art-direction")
        self.assertEqual(f.submit("owner_event",local,"owner"),{"PROJECT_SPECIFIC_ONLY":1})
        selective.opt_out(f.registry,f.scope["workspace"],disabled=True)
        self.assertEqual(f.send("selective_event",event(details=assessment()))["status"],"workspace_opted_out")
        self.assertFalse(f.guide())

    def test_recurrence_reopens_capability_and_attaches_evidence(self):
        f=self.f
        f.submit("selective_event",event(details=assessment()))
        lesson=f.target("gaze")
        self.assertEqual(f.verify(lesson),{"validated":1})
        plan=dict(lesson=lesson,target_version="2",target_digest="a"*64,change="check_gaze",
                  validation_plan="matched_replay",rollback="restore_old",reference="fixture",
                  next_state="lesson_recorded")
        self.assertEqual(f.submit("advance_capability",plan,"reviewer"),{"lesson_recorded":1})
        again=event(details=assessment(category="RECURRING_DEFECT",reference="later-confirmed"))
        self.assertEqual(f.submit("selective_event",again),{"CAPABILITY_REGRESSION":1})
        self.assertFalse(f.guide())
        with f.registry.connection() as db:
            self.assertEqual(db.execute("SELECT state FROM capabilities").fetchone()[0],"capability_regression")
            self.assertEqual(db.execute("SELECT count(*) FROM lessons").fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM lesson_sources").fetchone()[0],2)
