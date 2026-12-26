from cee.capability import STAGES,history
from cee.learning import process
import unittest
import test_learning


class CapabilityFixture(unittest.TestCase):
    def test_full_append_only_recovery_chain(self):
        fixture=test_learning.LearningTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        self.registry=fixture.registry
        self.send=fixture.send
        self.lookup=fixture.lookup
        lesson=fixture.candidate(test_learning.proposal())
        fixture.review(lesson)
        process(self.registry)
        base=dict(lesson=lesson,target_version="2",target_digest="a"*64,change="validate_units",
                  validation_plan="matched_replay",rollback="restore_previous_method",reference="fixture")
        self.send("peer","advance_capability","invalid_advance",base|{"next_state":"generalization_verified"})
        self.assertEqual(process(self.registry)["outcomes"],{"invalid_capability_transition":1})
        for index,stage in enumerate(STAGES):
            actor="owner" if stage=="capability_integrated" else "peer"
            self.send(actor,"advance_capability",f"step{index}",base|{"next_state":stage})
            self.assertEqual(process(self.registry)["outcomes"],{stage:1})
        self.assertEqual([e["state"] for e in history(self.registry,lesson)],list(reversed(STAGES)))
        self.send("source","recurrence","again",dict(lesson=lesson,revision=1,reference="recurrence"))
        process(self.registry)
        self.assertEqual(history(self.registry,lesson)[0]["state"],"capability_regression")
        self.assertEqual(self.lookup(),[])
