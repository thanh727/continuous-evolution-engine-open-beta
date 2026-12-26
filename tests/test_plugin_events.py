from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cee import learning,plugin_events,revision
from cee.intake import receive
from cee.store import now
from cee.trust import sign
from test_revision import revision_event
from test_selective import Fixture,assessment,event
from test_trust import message

PROJECT="production-fixture"


def envelope(checkpoint,body,role,scope,index,project=PROJECT):
    return message(role,"plugin_"+{"observer":"observe","reviewer":"review","owner":"owner"}[role],"p"+str(index),
                   dict(schema=plugin_events.SCHEMA,project=project,turn="turn-1",event=checkpoint,
                        reference="associated-evidence",body=body),scope=scope,basis="controlled")


def enroll(fixture,scope=None,suffix="",project=PROJECT):
    expires=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
    for actor in ("observer","reviewer","owner"):
        plugin_events.grant(fixture.registry,actor+suffix,scope or fixture.scope,project,expires,
            [name for name,role in plugin_events.EVENT_ROLES.items() if role==actor])


class PluginTests(unittest.TestCase):
    def setUp(self):
        temporary=TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.f=Fixture(Path(temporary.name).resolve())
        self.count=0
        enroll(self.f)

    def submit(self,checkpoint,p,role="observer",scope=None,project=PROJECT):
        self.count+=1
        record=envelope(checkpoint,p,role,scope or self.f.scope,self.count,project)
        return plugin_events.submit(self.f.registry,record,sign(record,self.f.keys[role]),self.f.keys[role])

    def test_actual_skill_use_and_no_learning_paths_with_exact_project(self):
        candidate=assessment()
        for usage in ("DISCOVERED","INSTRUCTIONS_READ","NOT_USED"):
            self.assertEqual(self.submit("usage",event(usage=usage,details=candidate))["learning_decision"],"SKIP_NO_SKILL_USED")
        self.assertEqual(self.submit("usage",event())["learning_decision"],"SKIP_NO_NEW_EVIDENCE")
        self.assertEqual(self.submit("usage",event(usage="USAGE_UNCERTAIN",details=candidate))["learning_decision"],
                         "INSUFFICIENT_EVIDENCE")
        self.assertEqual(self.submit("usage",event(details=candidate))["learning_decision"],"LEARNING_CANDIDATE")
        with self.assertRaises(ValueError):
            self.submit("usage",event(details=assessment("outside")),project="different")
        other=self.f.scope|{"package":"unrelated","skill":"other"}
        self.f.add_scope(other,"-other")
        enroll(self.f,other,"-other")
        self.assertFalse(learning.guidance(self.f.registry,other,task_family="fixture",environment="offline",
                                          facts=["comparable"],basis="controlled")["guidance"])

    def test_expired_scope_and_concurrent_replay_after_interruption(self):
        f=self.f
        record=envelope("usage",event(details=assessment()),"observer",f.scope,99)
        signature=sign(record,f.keys["observer"])
        with self.assertRaises(ValueError):
            receive(f.registry,record,"a"*64,f.keys["observer"])
        saved=receive(f.registry,record,signature,f.keys["observer"])
        self.assertEqual(saved["status"],"recorded")
        with ThreadPoolExecutor(max_workers=3) as pool:
            received=list(pool.map(lambda _:plugin_events.submit(f.registry,record,signature,f.keys["observer"]),range(3)))
        self.assertTrue(all(r["status"]=="duplicate" for r in received))
        learning.process(f.registry)
        with f.registry.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM lessons").fetchone()[0],1)
            db.execute("UPDATE plugin_grants SET expires='2000-01-01T00:00:00.000000+00:00' WHERE actor='observer'")
        with self.assertRaises(ValueError):
            self.submit("usage",event())

    def test_exact_guidance_delivery_then_stale_after_recurrence(self):
        f=self.f
        self.submit("usage",event(details=assessment()))
        lesson=f.target("gaze")
        f.verify(lesson)
        delivery=plugin_events.resolve(f.registry,f.scope,PROJECT,"session","task","fixture","offline",
                                       ["comparable"],basis="controlled")
        self.assertIsNotNone(delivery["delivery"])
        apply=dict(session="session",task="task",delivery=delivery["delivery"],lesson=lesson,revision=1)
        self.assertEqual(self.submit("guidance_applied",apply|{"session":"other"})["learning_decision"],"plugin_guidance_invalid_delivery")
        self.assertEqual(self.submit("guidance_applied",apply)["learning_decision"],"plugin_guidance_application_reported")
        self.assertEqual(self.submit("usage",event(details=assessment(category="RECURRING_DEFECT",
                                reference="confirm-regression")))["learning_decision"],"CAPABILITY_REGRESSION")
        self.assertEqual(self.submit("guidance_applied",apply)["learning_decision"],"plugin_guidance_stale")
        unavailable=plugin_events.resolve(f.registry,f.scope,PROJECT,"continued","task","fixture","offline",
                                          ["comparable"],basis="controlled")
        self.assertEqual((unavailable["delivery"],unavailable["guidance"]),(None,[]))

    def test_daily_checkpoint_and_next_cutoff_verification(self):
        from datetime import time
        from cee import service
        f=self.f
        self.submit("usage",event(details=assessment()))
        lesson=f.target("gaze")
        f.verify(lesson)
        delivery=plugin_events.resolve(f.registry,f.scope,PROJECT,"session","task","fixture","offline",
                                       ["comparable"],basis="controlled")
        self.submit("guidance_applied",dict(session="session",task="task",delivery=delivery["delivery"],
                                          lesson=lesson,revision=1))
        day=datetime.now(service.ZONE).date()
        service.expect_report(f.registry,day)
        deferred=datetime.combine(day+timedelta(days=1),time(0,4),service.ZONE)
        due=datetime.combine(day+timedelta(days=1),time(0,5),service.ZONE)
        service.tick(f.registry,deferred)
        self.assertEqual(service.health(f.registry)["scheduled_report_verification"]["status"],"pending")
        service.tick(f.registry,due)
        self.assertEqual(service.health(f.registry)["scheduled_report_verification"]["status"],"verified")
        with f.registry.connection() as db:
            report=service.daily(db,day)["production_learning"]
        self.assertEqual(report["guidance"]["controlled"],{"delivered":1,"authenticated_applications":1})
        self.assertIsNone(report["confirmed_global_foreground_adoption"])
