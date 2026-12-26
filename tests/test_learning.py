from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee.intake import receive
from cee.learning import guidance,process
from cee.registry import Registry
from cee.store import encode
from cee.trust import enroll, sign
from test_trust import SCOPE, credential, message


def proposal(guidance="verify_units"):
    return dict(topic="unit_mismatch", category="failure_pattern", finding="unit_disagreement",
                guidance=guidance,applicability=dict(task_family="pipeline",environment="local",requires=["unit_metadata"]),
                authority="fixture-methods")


class LearningTests(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name).resolve()
        self.registry=Registry(self.root/"registry")
        self.keys={}
        for index,(actor,role) in enumerate((("source","observer"),("peer","reviewer"),("owner","owner")),1):
            self.keys[actor]=credential(self.root,actor,10+index)
            enroll(self.registry,actor,role,SCOPE,["observed","controlled","synthetic","historical"],self.keys[actor])

    def send(self, actor, kind, name, payload, basis="observed"):
        record=message(actor,kind,name,payload,basis=basis)
        return receive(self.registry,record,sign(record,self.keys[actor]),self.keys[actor])

    def review(self, identity, receipt="review", basis="observed", revision=1):
        return self.send("peer","validate",receipt,dict(lesson=identity,revision=revision,reference="independent-fixture"),basis)

    def candidate(self, p, name="first", basis="observed"):
        self.send("source","candidate",name,p,basis)
        process(self.registry)
        with self.registry.connection() as db:
            return db.execute("SELECT id FROM lessons WHERE proposal=? AND basis=?",
                (encode(p),basis)).fetchone()[0]

    def lookup(self, basis="observed", facts=None, family="pipeline"):
        return guidance(self.registry,SCOPE,task_family=family,environment="local",
                        facts=["unit_metadata"] if facts is None else facts,basis=basis)["guidance"]

    def test_separate_cursors_immediate_guidance_and_deduplication(self):
        p=proposal()
        first=self.send("source","candidate","one",p)
        self.assertGreater(first["sequence"],0)
        self.assertEqual(self.lookup(),[])
        state=process(self.registry)
        self.assertTrue(state["outcomes"]["candidate"])
        lesson=self.candidate(p,"second")
        self.assertEqual(self.lookup(),[])
        self.review(lesson)
        self.assertEqual(process(self.registry)["outcomes"],{"validated":1})
        self.assertEqual(self.lookup()[0]["guidance"],"verify_units")
        self.assertEqual(self.lookup(facts=[]),[])
        self.assertEqual(self.lookup(family="other"),[])
        self.assertEqual(process(self.registry)["processed"],0)
        self.assertEqual(self.send("source","candidate","one",p)["status"],"duplicate")
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM lessons").fetchone()[0],1)

    def test_synthetic_validation_cannot_become_production_guidance(self):
        lesson=self.candidate(proposal(),basis="synthetic")
        self.review(lesson,basis="observed",receipt="wrong")
        self.assertEqual(process(self.registry)["outcomes"],{"out_of_scope_or_revision":1})
        self.review(lesson,basis="synthetic")
        process(self.registry)
        self.assertEqual(len(self.lookup(basis="synthetic")),1)
        self.assertEqual(self.lookup(),[])

    def test_conflict_suppresses_reviewed_guidance_and_recurrence_reopens(self):
        one=self.candidate(proposal(),"one")
        self.review(one,"review-a")
        process(self.registry)
        self.assertEqual(len(self.lookup()),1)
        two=self.candidate(proposal("convert_units"),"two")
        self.review(two,"review-b")
        process(self.registry)
        self.assertEqual(self.lookup(),[])
        self.send("source","recurrence","return",dict(lesson=two,revision=1,reference="repeat"))
        process(self.registry)
        self.assertEqual(self.lookup()[0]["lesson"],one)
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT state,revision FROM lessons WHERE id=?",(two,)).fetchone(),("reopened",2))

    def test_owner_policy_needs_separately_enrolled_owner_decision(self):
        lesson=self.candidate(proposal()|{"category":"owner_policy"})
        self.review(lesson)
        process(self.registry)
        self.assertEqual(self.lookup(),[])
        self.send("owner","approve_policy","approved",dict(lesson=lesson,revision=1,reference="owner-decision"))
        process(self.registry)
        self.assertEqual(self.lookup()[0]["state"],"approved")
