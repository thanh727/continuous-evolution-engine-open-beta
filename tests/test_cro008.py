from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from cee import cro008, learning
from cee.intake import receive
from cee.registry import Registry
from cee.store import digest
from cee.trust import enroll, sign
from test_trust import SCOPE, credential, message
from test_learning import proposal


class Cro008Tests(TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.registry = Registry(self.root / "state")
        self.scope = SCOPE | {"package": "cro"}
        self.writer = credential(self.root, "writer", 41)
        self.reviewer = credential(self.root, "reviewer", 42)
        enroll(self.registry, "cro-peer", "observer", self.scope, ["controlled"], self.writer)
        enroll(self.registry, "reviewer", "reviewer", self.scope, ["controlled"], self.reviewer)

    def payload(self, category="routing", **changes):
        scope = {k: self.scope[k] for k in ("workspace","package","skill","version")}
        return scope | {"schema": cro008.INBOUND, "kind": category, "basis": "controlled", "correlation_id": "fixture",
                        "evidence_ref": "route-result", "source_sha256": self.scope["source_digest"]} | changes

    def test_exact_durable_acknowledgment_and_replay(self):
        for category in cro008.CATEGORIES:
            envelope = self.payload(category)
            identity = digest(envelope)
            signed = cro008.sign_delivery("cro-peer", identity, envelope, self.writer)
            first = cro008.accept(self.registry, signed, self.writer)
            self.assertEqual(first, cro008.accept(Registry(self.registry.directory), signed, self.writer))
            self.assertEqual((first["id"], first["status"]), (identity, "accepted"))
            with self.assertRaises(ValueError):
                cro008.accept(self.registry, signed | {"signature": "0"*64}, self.writer)
        self.assertEqual(learning.process(self.registry)["processed"], 6)
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM cro008_receipts").fetchone()[0], 6)
        with self.assertRaises(ValueError):
            cro008.sign_delivery("cro-peer", "e"*64, self.payload(), self.writer)

    def test_rejects_unenrolled_workspace_and_mixed_provenance(self):
        for changes in ({"basis": "observed"}, {"workspace": "other"}):
            envelope = self.payload(**changes)
            signed = cro008.sign_delivery("cro-peer", digest(envelope), envelope, self.writer)
            with self.assertRaises(ValueError):
                cro008.accept(self.registry, signed, self.writer)
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM evidence").fetchone()[0], 0)

    def test_scoped_policy_review_reference_withdrawal(self):
        def submit(actor, kind, key, payload):
            record = message(actor, kind, kind, payload, scope=self.scope, basis="controlled")
            receive(self.registry, record, sign(record, key), key)
            learning.process(self.registry)
        submit("cro-peer","candidate",self.writer,proposal())
        with self.registry.connection() as db:
            lesson = db.execute("SELECT id FROM lessons").fetchone()[0]
        material=dict(lesson=lesson,revision=1,reference="fixture")
        policy = "1"*64
        options=dict(actor="reviewer",credential=self.reviewer,lesson=lesson,policy=policy,task_family="pipeline",
                     environment="local",facts=["unit_metadata"],basis="controlled")
        with self.assertRaises(ValueError):
            cro008.return_reference(self.registry,self.scope,**options)
        submit("reviewer","validate",self.reviewer,material)
        signed = cro008.return_reference(self.registry,self.scope,**options)
        self.assertEqual(signed["envelope"]["schema"],cro008.RETURN)
        self.assertTrue(cro008.verify_reference(self.registry,signed,self.reviewer,scope=self.scope,
                                                policy=policy,basis="controlled"))
        self.assertFalse(cro008.verify_reference(self.registry,signed,self.reviewer,scope=self.scope,policy=policy))
        self.assertFalse(cro008.verify_reference(self.registry,signed,self.reviewer,scope=self.scope,
                                                 policy="0"*64,basis="controlled"))
        submit("cro-peer","recurrence",self.writer,material)
        self.assertFalse(cro008.verify_reference(self.registry,signed,self.reviewer,scope=self.scope,
                                                 policy=policy,basis="controlled"))
