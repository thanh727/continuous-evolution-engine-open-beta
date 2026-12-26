import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee.intake import receive, enroll_spool, drain_signed
from cee.observe import project
from cee.registry import Registry
from cee.store import now
from cee.trust import enroll, sign

SCOPE=dict(workspace="fixture",package="BSS",skill="testing",version="1",source_digest="d"*64)


def credential(root,name,value):
    path=root/name
    path.touch(mode=0o600)
    path.write_bytes(bytes([value])*32)
    return path


def message(actor, kind, identity, payload, basis="observed",scope=None):
    return dict(schema="cee.evidence.v2",actor=actor,kind=kind,id=identity,at=now(),
                payload=payload,scope=scope or SCOPE,basis=basis)


class TrustTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.registry=Registry(self.root/"state")
        self.key=credential(self.root,"key",34)
        enroll(self.registry,"producer","observer",SCOPE,["observed","controlled","synthetic","historical","unverified"],self.key)

    def test_runtime_completion_is_unverified_task_pending_and_usage_unknown(self):
        result=project("turn/completed",{"threadId":"session","turn":{"id":"task","status":"completed"}},
                       workspace="fixture",runtime_version="0.166.0",source_digest="a"*64)
        self.assertEqual((result["basis"],result["outcome"],result["usage"]),("unverified","pending","uncertain"))

    def test_spoofed_owner_review_quality_and_workspace_are_rejected(self):
        data=dict(session="session",task="task",runtime_status="completed",task_result="unknown",
                  quality_acceptance="accepted",skill_usage="unknown",skill_reference=None)
        quality=message("producer","lifecycle","quality",data)
        scope=quality|{"scope":SCOPE|{"workspace":"other"}}
        owner=message("producer","approve_upgrade","approval",dict())
        for record in (quality,scope,owner):
            with self.assertRaises(ValueError):
                receive(self.registry,record,sign(record,self.key),self.key)
        with self.assertRaises(ValueError):
            receive(self.registry,quality,"a"*64,self.key)

    def test_signed_spool_checkpoint_preserves_partial_lines_and_provenance(self):
        spool=self.root/"events"
        spool.touch(mode=0o600)
        data=dict(session="session",task="task",runtime_status="completed",task_result="unknown",
                  quality_acceptance="unknown",skill_usage="unknown",skill_reference=None)
        row=message("producer","lifecycle","event",data,basis="synthetic")
        wire=json.dumps({"envelope":row,"signature":sign(row,self.key)})
        spool.write_text(wire)
        enroll_spool(self.registry,"source",spool,"producer",SCOPE)
        self.assertEqual(drain_signed(self.registry,"source",self.key)["read"],0)
        with spool.open("a") as stream:
            stream.write("\n"+wire+"\n")
        self.assertEqual(drain_signed(self.registry,"source",self.key)["recorded"],1)
        self.assertEqual(drain_signed(self.registry,"source",self.key)["read"],0)
        with self.registry.connection() as db:
            self.assertEqual(db.execute("SELECT basis FROM evidence").fetchall(),[("synthetic",)])
        with spool.open("a") as stream:
            stream.write(json.dumps({"envelope":row|{"basis":"observed"},"signature":sign(row,self.key)})+"\n")
        with self.assertRaises(ValueError):
            drain_signed(self.registry,"source",self.key)
