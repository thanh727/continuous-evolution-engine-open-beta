import json
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase

from cee import cro, exchange
from cee.intake import receive
from cee.learning import process
from cee.registry import Registry
from cee.service import ZONE, control, tick
from cee.trust import enroll, sign
from examples.offline_acceptance import sample
from test_trust import SCOPE, credential, message
from test_learning import proposal


class OperationalTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_complete_controlled_learning_cycle(self):
        self.assertGreater(sample(self.root)["intake_us"], 0)

    def test_cro_exact_scope_resumed_session_and_read_only_collection(self):
        key = credential(self.root, "key", 41).read_bytes()
        path = self.root / "observe.sqlite3"
        path.touch(mode=0o600)
        workspace = self.root / "selected"
        workspace.mkdir()
        project = cro.project_key(key, workspace)
        now = datetime.now(ZONE).replace(microsecond=0)
        db = sqlite3.connect(path)
        self.addCleanup(db.close)
        db.execute("PRAGMA user_version=1")
        db.execute("CREATE TABLE events(identity TEXT,day TEXT,at TEXT,kind TEXT,session TEXT,turn TEXT,project TEXT,data TEXT)")
        for idx, (kind, data, enrolled) in enumerate([
            ("turn", {"status": "interrupted"}, True), ("turn", {"status": "running"}, True),
            ("turn", {"status": "completed"}, True), ("skill_listed", {}, True),
            ("cro", {"source_bytes": 100, "output_bytes": 20, "exit": 1}, True), ("turn", {"status": "running"}, False),
        ]):
            at = now - timedelta(minutes=10 - idx)
            db.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?,?)",
                       (f"{idx:032x}", at.date().isoformat(), at.isoformat(), kind, "a" * 32, "b" * 32,
                        project if enrolled else "c" * 32, json.dumps(data)))
        db.commit()
        before = path.read_bytes()
        registry = Registry(self.root / "state")
        with self.assertRaises(ValueError):
            cro.enroll_cro(registry, "excluded", path, workspace, SCOPE, excluded_paths=[self.root])
        cro.enroll_cro(registry, "selected", path, workspace, SCOPE)
        control(registry, "paused", True)
        self.assertEqual(tick(registry, now)["status"], "paused")
        control(registry, "paused", False)
        result = cro.poll(registry, "selected", now)
        self.assertEqual((result["recorded"], result["resumed"]), (5, 1))
        self.assertEqual(cro.poll(registry, "selected", now)["recorded"], 0)
        with registry.connection() as index:
            evidence = [json.loads(row[0]) for row in index.execute("SELECT payload FROM evidence WHERE kind='lifecycle'")]
        self.assertIn("resumed", [row["runtime_status"] for row in evidence])
        self.assertIn("listed", [row["skill_usage"] for row in evidence])
        self.assertTrue(all(row["task_result"] == row["quality_acceptance"] == "unknown" for row in evidence))
        self.assertEqual(process(registry)["outcomes"]["candidate"], 1)
        with registry.connection() as index:
            self.assertEqual(index.execute("SELECT state FROM lessons").fetchone()[0], "candidate")
        self.assertEqual(path.read_bytes(), before)

    def test_cro_delivery_lifecycle_keeps_authority_and_revokes_conflicted_guidance(self):
        registry = Registry(self.root / "state")
        scope = SCOPE | {"package": "cro"}
        keys = {}
        for index, (actor, role) in enumerate((("source", "observer"), ("peer", "reviewer"), ("cro", "observer")), 1):
            keys[actor] = credential(self.root, actor, index)
            enroll(registry, actor, role, scope, ["observed"], keys[actor])

        def submit(actor, kind, identity, data):
            record = message(actor, kind, identity, data, scope=scope)
            receive(registry, record, sign(record, keys[actor]), keys[actor])
            return process(registry)

        def learned(draft, index):
            submit("source", "candidate", "candidate" + index, draft)
            with registry.connection() as db:
                lesson = db.execute("SELECT id FROM lessons WHERE json_extract(proposal,'$.guidance')=?",
                                    (draft["guidance"],)).fetchone()[0]
            submit("peer", "validate", "review" + index, dict(lesson=lesson, revision=1, reference="fixture"))

        learned(proposal(), "a")
        query = dict(task_family="pipeline", environment="local", facts=["unit_metadata"])
        result = exchange.publish(registry, scope, **query)["deliveries"][0]
        self.assertEqual(exchange.publish(registry, scope, **query)["deliveries"][0], result)
        token = result["delivery"]
        self.assertFalse(exchange.cro_candidate(result, result["issued_at"])["owner_authorized"])
        self.assertIn("exchange_peer_not_enrolled", submit("source", "exchange_ack", "unauthenticated",
                      dict(delivery=token, acknowledgement="accepted"))["outcomes"])
        exchange.enroll_peer(registry, "cro", scope)
        submit("cro", "exchange_ack", "deferred", dict(delivery=token, acknowledgement="deferred"))
        self.assertEqual(exchange.pending(registry, scope)[0]["status"], "deferred")
        submit("cro", "exchange_ack", "accepted", dict(delivery=token, acknowledgement="accepted"))
        self.assertEqual(exchange.pending(registry, scope), [])
        self.assertEqual(exchange.pending(registry, scope, delivery=token)[0]["status"], "accepted")
        learned(proposal("convert_units"), "b")
        self.assertEqual(exchange.pending(registry, scope, delivery=token)[0]["status"], "withdrawn")
