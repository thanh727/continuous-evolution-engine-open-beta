"""Offline selectable topic intake and a real regression repair and rollback."""

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from cee import evolution, learning, plugin_events, targets, topics, upgrade
from cee.store import digest, encode, scope_key
from cee.trust import sign
from adapters import cee_evolution_cro
from test_learning import proposal
from test_plugin_events import PROJECT, enroll, envelope
from test_selective import Fixture, assessment, event
from test_trust import SCOPE


class TargetAndTopicTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fixture = Fixture(Path(tmp.name).resolve())
        enroll(self.fixture)
        self.registry = self.fixture.registry
        self.count = 0

    def add(self, mode='observe', **extra):
        spec = {'schema':targets.SCHEMA,'id':'selected','scope':self.fixture.scope,
                'project':PROJECT,'kind':'owned','mode':mode,'source':None} | extra
        return targets.add(self.registry,spec)

    def send(self, body, *, replay=None):
        self.count += 1
        record = envelope('usage',body,'observer',self.fixture.scope,replay if replay is not None else self.count)
        key = self.fixture.keys['observer']
        return plugin_events.submit(self.registry,record,sign(record,key),key)['learning_decision']

    def view(self, topic='topic', branch='main'):
        with self.registry.connection() as db:
            return topics.status(db,'selected',topic,branch)

    def test_explicit_target_selection_off_and_history_survive_removal(self):
        with self.assertRaises(ValueError):
            topics.bind(self.registry,'unregistered','topic','main','session')
        for kind in ('builtin','protected','locked','third_party'):
            with self.assertRaises(ValueError):
                self.add('evolve',kind=kind)
        self.add('off')
        self.assertEqual(self.send(event(details=assessment())),'target_off')
        targets.change(self.registry,'selected','mode','observe')
        self.assertEqual(self.send(event(details=assessment())),'LEARNING_CANDIDATE')
        self.fixture.verify(self.fixture.target('gaze'))
        self.assertTrue(self.fixture.guide())
        targets.change(self.registry,'selected','pause')
        self.assertFalse(self.fixture.guide())
        targets.change(self.registry,'selected','resume')
        self.assertTrue(self.fixture.guide())
        targets.change(self.registry,'selected','remove')
        with self.registry.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM lessons').fetchone()[0],1)
            self.assertTrue(targets.status(db,'selected')['removed'])
            self.assertEqual(targets.history(db,'selected')[0]['action'],'remove')

    def test_first_replay_incremental_fork_and_consolidation(self):
        self.add()
        method = assessment('caption-spacing','NEW_METHOD')
        method['proposal']['category'] = 'new_method'
        first = event(details=method)
        # A routine event advances the cursor without becoming experience.
        self.assertEqual(self.send(event()),'SKIP_NO_NEW_EVIDENCE')
        self.assertEqual(self.send(first),'LEARNING_CANDIDATE')
        lesson = self.fixture.target('caption-spacing')
        self.fixture.verify(lesson)
        topics.bind(self.registry,'selected','topic','main','session')
        topics.bind(self.registry,'selected','topic','fork','fork-session')
        with self.assertRaises(ValueError):
            topics.learn(self.registry,'selected','topic','main')
        self.assertEqual(topics.learn(self.registry,'selected','topic','main',full=True,limit=1)['status'],'more')
        self.assertEqual(topics.learn(self.registry,'selected','topic','main',full=True)['retained'],1)
        self.assertEqual(topics.learn(self.registry,'selected','topic','main',full=True)['status'],
                         'retrospective_already_completed')
        topics.learn(self.registry,'selected','topic','fork',full=True)
        other = assessment('caption-spacing','NEW_METHOD',source_sha256='e'*64,
                           relationship='CORROBORATING_EVIDENCE',relationship_reference='source-proof',
                           facts=['other_conditions'])
        other['proposal'] = method['proposal']
        self.send(event(details=other,session='fork-session'))
        self.assertEqual(len(self.view()['experience']),1)
        self.assertEqual(len(self.view(branch='fork')['experience']),1)
        self.assertEqual(topics.learn(self.registry,'selected','topic','fork')['processed'],0)
        self.assertEqual(topics.consolidate(self.registry,'selected')['candidates'][0]['status'],'compatible')
        self.assertIsNone(self.view()['last_skill_evolution'])
        with self.assertRaises(ValueError):
            topics.bind(self.registry,'selected','topic','main','different-session')

    def test_owner_classification_and_pending_receipt_update(self):
        from test_revision import revision_event

        self.add()
        revision = revision_event(1,'FEEDBACK_RECORDED',reference='owner-directive',defect='spacing',
                                  assessment=event(usage='NOT_USED',feedback_class='development_directive',
                                  feedback_reference='owner-directive',session='session-1',
                                  artifact={'artifact':'controlled-video','revision':'v1'}))
        record = envelope('feedback',revision,'owner',self.fixture.scope,111)
        secret = self.fixture.keys['owner']
        topics.bind(self.registry,'selected','topic','main','session-1')
        topics.learn(self.registry,'selected','topic','main',full=True)
        first = plugin_events.submit(self.registry,record,sign(record,secret),secret)
        self.assertEqual(first['learning_decision'],'revision_link_pending')
        self.assertTrue(self.view()['experience'][0]['pending'])
        produced = envelope('produced',revision_event(1,'PRODUCED'),'observer',self.fixture.scope,112)
        source = self.fixture.keys['observer']
        plugin_events.submit(self.registry,produced,sign(produced,source),source)
        stored = self.view()['experience']
        self.assertEqual(len(stored),2)
        self.assertFalse(stored[0]['pending'])
        self.assertEqual(stored[0]['lineage']['owner_feedback_class'],'development_directive')


class ExecutableEvolutionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.repo = self.root/'caption-plugin'
        self.files = {
            '.codex-plugin/plugin.json': b'{"name":"caption-plugin","version":"1.0.0"}\n',
            'normalize.py': b'def keep(lines):\n    return [line for line in lines if line]\n',
            'docs/encoding.md': b'Preserve Vietnamese characters as UTF-8.\n',
            'tests/test_caption.py': ('import unittest\nfrom normalize import keep\n\nclass CaptionTest(unittest.TestCase):\n'
            '    def test_preserves_text(self):\n        self.assertEqual(keep(["Đề mục"]),["Đề mục"])\n'
            '    def test_omits_blank_cues(self):\n        self.assertEqual(keep(["", "  ", "Đề mục"]),["Đề mục"])\n').encode(),
        }
        evolution.materialize(self.repo,self.files)
        self.git('init','-q')
        self.git('add','.')
        self.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','caption fixture baseline')
        self.commit = self.git('rev-parse','HEAD').strip()
        self.scope = SCOPE | {'package':'caption-plugin','skill':'caption-review','version':'1.0.0',
                              'source_digest':digest(upgrade.make_manifest(self.files,'caption-plugin','1.0.0'))}
        self.f = Fixture(self.root,self.scope)
        self.registry = self.f.registry
        self.spec = {'schema':targets.SCHEMA,'id':'caption','scope':self.scope,'project':PROJECT,
                     'kind':'owned','mode':'observe','source':{'repository':str(self.repo),'commit':self.commit,
                        'manifest':'.codex-plugin/plugin.json','paths':['normalize.py','tests/test_caption.py'],
                        'tests':{'directory':'tests','pattern':'test_caption.py'}}}
        targets.add(self.registry,self.spec)
        self.edits = [{'path':'normalize.py','before':'if line]','after':'if line.strip()]'}]

    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.repo),*args],text=True)

    def lesson(self,name):
        p = proposal(name) | {'topic':name}
        evidence = self.f.send('candidate',p)['identity']
        learning.process(self.registry)
        lesson = digest([scope_key(self.scope),'controlled',p])
        self.f.submit('validate',{'lesson':lesson,'revision':1,'reference':'peer-regression'},'reviewer')
        return lesson,evidence

    def improvement(self, lesson, evidence):
        request = {'schema':'cee.improvement.v1','lesson':lesson,'revision':1,'trigger':'blank-caption-cue',
                   'evidence':[evidence],'target_version':'1.0.1','target_digest':self.scope['source_digest'],
                   'problem':'whitespace-caption','cause':None,'change':'omit-whitespace-only-cues',
                   'applicability':'caption-metadata','limitations':[],'benefit':'no-empty-caption-cues','risks':[],
                   'validation':'same-executable-caption-regression','authority':'scoped_owner','rollback':'prior-caption-version'}
        self.assertEqual(self.f.submit('improvement_plan',request),{'improvement_candidate':1})
        return digest([scope_key(self.scope),'controlled',request])

    def approvals(self, scope, manifest, suffix=''):
        public = {'target':'caption','version':scope['version'],'package':scope['package'],'manifest':manifest}
        self.f.send('approve_upgrade',public|{'approval_reference':'fixture-owner'}, 'owner'+suffix,scope)
        self.f.send('approve_rollback',public|{'approval_reference':'fixture-rollback'}, 'owner'+suffix,scope)
        self.f.send('accept_package',public|{'reference':'fixture-independent-review','gates':['package_regression']},
                    'reviewer'+suffix,scope)

    def test_real_candidate_diff_package_activation_inheritance_and_rollback(self):
        lesson, evidence = self.lesson('blank-cues')
        stable, _ = self.lesson('encoding')
        affected, _ = self.lesson('normalization')
        improvement = self.improvement(lesson,evidence)
        with self.assertRaisesRegex(ValueError,'EVOLVE'):
            evolution.plan(self.registry,'caption',improvement,self.edits)
        targets.change(self.registry,'caption','mode','evolve')
        suggested = evolution.propose(self.registry,'caption',lesson)
        self.assertEqual(suggested['version'],'1.0.1')
        self.assertEqual(evolution.propose(self.registry,'caption',lesson),suggested)
        evolution.bind_lesson(self.registry,'caption',stable,['docs/encoding.md'],'encoding-review')
        evolution.bind_lesson(self.registry,'caption',affected,['normalize.py'],'normalize-review')
        with self.assertRaisesRegex(ValueError,'independent test files'):
            evolution.plan(self.registry,'caption',improvement,[self.edits[0]|{'path':'tests/test_caption.py'}])
        candidate = evolution.plan(self.registry,'caption',suggested['id'],self.edits)['candidate']
        built = evolution.build(self.registry,candidate)
        self.assertEqual(built['status'],'validated',built)
        self.assertEqual(built['baseline_tests']['exit'],1)
        self.assertEqual(built['candidate_tests']['exit'],0)
        self.assertIn('+    return [line for line in lines if line.strip()]',Path(built['diff']).read_text())
        self.assertEqual(evolution.build(self.registry,candidate),built)
        self.assertEqual(self.git('status','--porcelain'),'')
        with ZipFile(built['archive']) as archive:
            self.assertEqual(upgrade.verify({p:archive.read(p) for p in archive.namelist()})[1],built['manifest'])
        previous = self.root/'previous'
        evolution.materialize(previous,self.files)
        manifest = upgrade.make_manifest(self.files,'caption-plugin','1.0.0')
        (previous/upgrade.MARKER).write_text(encode(manifest))
        prior = upgrade.stage(self.registry,previous,'caption')
        self.approvals(self.scope,prior['manifest'])
        upgrade.activate(self.registry,'caption',prior['manifest'],self.scope)
        version = built['scope']
        self.f.add_scope(version,'-v')
        with self.assertRaisesRegex(ValueError,'approve_upgrade'):
            evolution.activate(self.registry,candidate)
        self.approvals(version,built['manifest'],'-v')
        self.assertEqual(evolution.activate(self.registry,candidate)['version'],'1.0.1')
        with self.registry.connection() as db:
            disposition = {x['lesson']:x['disposition'] for x in evolution.inheritance(db,candidate)}
        self.assertEqual(disposition,{lesson:'INTEGRATED',stable:'ACTIVE',affected:'REVALIDATION_REQUIRED'})
        guidance = learning.guidance(self.registry,version,task_family='pipeline',environment='local',
                                     facts=['unit_metadata'],basis='controlled')['guidance']
        self.assertEqual([(x['lesson'],x['inherited']) for x in guidance],[(stable,True)])
        with self.assertRaisesRegex(ValueError,'does not match'):
            evolution.adopt(self.registry,candidate,self.commit)
        for path in built['changed_paths']:
            (self.repo/path).write_bytes((Path(built['package'])/path).read_bytes())
        self.git('add','.')
        self.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','verified caption baseline')
        next_commit = self.git('rev-parse','HEAD').strip()
        self.assertEqual(evolution.adopt(self.registry,candidate,next_commit)['scope'],version)
        restored = evolution.rollback(self.registry,candidate)
        self.assertEqual(restored['active']['version'],'1.0.0')
        self.assertFalse(learning.guidance(self.registry,version,task_family='pipeline',environment='local',
                                          facts=['unit_metadata'],basis='controlled')['guidance'])
        with self.registry.connection() as db:
            self.assertEqual(len(evolution.inheritance(db,candidate)),3)
            self.assertEqual(db.execute('SELECT count(*) FROM lessons').fetchone()[0],3)
            self.assertEqual(targets.status(db,'caption')['descriptor']['scope'],self.scope)

    def test_stale_change_has_no_promotable_package(self):
        targets.change(self.registry,'caption','mode','evolve')
        lesson,evidence = self.lesson('caption-integrity')
        improvement = self.improvement(lesson,evidence)
        with self.registry.connection() as db:
            self.assertEqual([row['lesson'] for row in evolution.opportunities(db,'caption')],[lesson])
        plan = evolution.plan(self.registry,'caption',improvement,[self.edits[0]|{'before':'not-current'}])
        receipt = evolution.build(self.registry,plan['candidate'])
        self.assertEqual(receipt['status'],'failed')
        self.assertFalse((self.registry.directory/'skill-candidates'/plan['candidate']).exists())
        self.assertEqual(evolution.build(self.registry,plan['candidate']),receipt)

    def test_cro_edit_artifact_requires_separate_trusted_execution_receipt(self):
        from hashlib import sha256
        lesson, evidence = self.lesson('caption-method')
        improvement = self.improvement(lesson,evidence)
        targets.change(self.registry,'caption','mode','evolve')
        settings = {'model':'gpt-6.2-sol','reasoning':'medium'}
        with self.assertRaisesRegex(ValueError,'CRO-selected Sol'):
            cee_evolution_cro.request(self.registry,'caption',improvement,['normalize.py'],settings|{'model':'gpt-6.3-astra'})
        request = cee_evolution_cro.request(self.registry,'caption',improvement,['normalize.py'],settings)
        changes = self.root/'bounded-edits.json'
        changes.touch(mode=0o600)
        changes.write_text(encode(self.edits))
        receipt = {'intent':request['id'],'artifact':sha256(changes.read_bytes()).hexdigest(),
                   'settings':settings,'execution':'fixture-host-call','status':'COMPLETED'}
        with self.assertRaisesRegex(ValueError,'host execution'):
            cee_evolution_cro.accept(self.registry,request,changes,receipt,host_verify=lambda *_: False)
        result = cee_evolution_cro.accept(self.registry,request,changes,receipt,
                                          host_verify=lambda intent,item: intent==request and item==receipt)
        self.assertEqual(result['status'],'planned')
        self.assertIsNone(result['actual_model_calls'])
