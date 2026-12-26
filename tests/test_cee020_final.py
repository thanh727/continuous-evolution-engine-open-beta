"""Scoped retrospective and collector orchestration regression checks."""

import json
from pathlib import Path
from unittest import TestCase

from cee import orchestration, targets, topic_history, topics
import test_cee020_evolution as fixture


class FinalAcceptance(TestCase):
    def setUp(self):
        self.case = fixture.ExecutableEvolutionTests()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.registry = self.case.registry
        fixture.enroll(self.case.f)

    def policy(self, lesson, edits=None):
        return {'schema':'cee.evolution.policy.v1','lesson':lesson,'revision':1,'benefit':'no-empty-cues',
                'execution':'deterministic','edits':edits if edits is not None else self.case.edits,
                'release':'candidate'}

    def test_owner_authorized_history_is_scoped_idempotent_and_unverified(self):
        workspace = self.case.repo
        selection = ('caption','topic','main')
        topics.bind(self.registry,*selection,'native-session')
        topics.learn(self.registry,*selection,full=True)
        path = self.case.root/'export.json'
        data = {'id':'historical-thread','sessionId':'native-session','cwd':str(workspace),
                'turns':[{'id':'turn-1','itemsView':'full','status':'completed','items':[
                    {'type':'userMessage','id':'one','content':[
                        {'type':'skill','name':'caption-plugin:caption-review'},
                        {'type':'text','text':'Fix the blank caption in `cut.srt`. PRIVATE_SYNTHETIC'}]},
                    {'type':'commandExecution','id':'two','pluginId':'caption-plugin@test','command':'pytest','exitCode':1},
                    {'type':'fileChange','id':'three','changes':[{'path':'cut.srt'}],'status':'completed'},
                    {'type':'agentMessage','id':'four','text':'Revised and tests passed.'}]},
                    {'id':'turn-2','itemsView':'full','status':'completed','items':[
                    {'type':'agentMessage','id':'five','text':'Review verified `cut.srt`.'}]}]}
        path.write_text(json.dumps({'thread':data}))
        path.chmod(0o600)
        imported = topic_history.import_export(self.registry,selection,str(workspace),'historical-thread',path)
        self.assertEqual(imported['coverage'],'partial')
        again = topic_history.import_export(self.registry,selection,str(workspace),'historical-thread',path,complete=True)
        self.assertEqual(again['new_or_changed_leads'],0)
        self.assertEqual(again['coverage'],'full_accessible')
        self.assertEqual(topic_history.import_export(self.registry,selection,str(workspace),'historical-thread',path,
                            complete=True)['status'],'retrospective_already_completed')
        with self.registry.connection() as db:
            status = topics.status(db,*selection)
            history = status['history']['leads'][0]
            self.assertEqual(history['target_attribution'],'plugin_used')
            self.assertEqual(history['validation'],'independent_evidence_required')
            self.assertNotIn('PRIVATE_SYNTHETIC',str(status))
            self.assertNotIn('cut.srt',str(status))
            self.assertEqual(len(status['history']['artifact_chains'][0]['sequence']),2)
            self.assertEqual(db.execute('SELECT count(*) FROM lessons').fetchone()[0],0)
        with self.assertRaisesRegex(ValueError,'another thread or workspace'):
            topic_history.import_export(self.registry,selection,str(self.case.root),'historical-thread',path)
        targets.change(self.registry,'caption','mode','off')
        with self.assertRaisesRegex(ValueError,'active selected target'):
            topic_history.import_export(self.registry,selection,str(workspace),'historical-thread',path)

    def test_collector_builds_once_only_with_validated_lesson_and_scoped_policy(self):
        targets.change(self.registry,'caption','mode','evolve')
        lesson,_ = self.case.lesson('blank-cues')
        self.assertEqual(orchestration.step(self.registry)['stage'],'idle')
        orchestration.configure(self.registry,'caption',self.policy(lesson))
        targets.change(self.registry,'caption','mode','observe')
        self.assertEqual(orchestration.step(self.registry)['stage'],'idle')
        targets.change(self.registry,'caption','mode','evolve')
        from cee import service
        self.assertEqual(service.tick(self.registry)['evolution_stage'],'candidate_validated')
        with self.registry.connection() as db:
            built = orchestration.status(db,'caption')[0]['receipt']
        from cee import evolution
        with self.registry.connection() as db:
            receipt = evolution.load_plan(db,built['candidate'])[-1]
        self.assertIn('line.strip()',Path(receipt['diff']).read_text())
        self.assertEqual(orchestration.step(self.registry)['stage'],'idle')
        self.assertEqual(self.case.git('status','--porcelain'),'')

    def test_failed_patch_and_unavailable_host_do_not_retry(self):
        targets.change(self.registry,'caption','mode','evolve')
        lesson,_ = self.case.lesson('blank-cues')
        orchestration.configure(self.registry,'caption',self.policy(lesson,[self.case.edits[0]|{'before':'stale'}]))
        self.assertEqual(orchestration.step(self.registry)['stage'],'failed')
        self.assertEqual(orchestration.step(self.registry)['stage'],'idle')
        orchestration.configure(self.registry,'caption',self.policy(lesson)|{'execution':'cro','edits':[]})
        self.assertEqual(orchestration.step(self.registry)['stage'],'awaiting_trusted_host')
        self.assertEqual(orchestration.step(self.registry)['stage'],'idle')
