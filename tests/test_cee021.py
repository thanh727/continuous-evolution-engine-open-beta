"""Scoped discovery and an evidence-bound prerelease component candidate."""

import json
from pathlib import Path
from unittest import TestCase
from zipfile import ZipFile

from cee import discovery, evolution, plugin_events, service, targets, topics, upgrade
from cee.store import digest, scope_key
from cee.trust import enroll, sign
import test_cee020_evolution as fixtures


class ProductionEvolutionTests(TestCase):
    def setUp(self):
        self.fixture=fixtures.ExecutableEvolutionTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_large_prerelease_source_bundle_keeps_the_target_release_gate(self):
        f=self.fixture
        manifest='.codex-plugin/plugin.json'
        f.files[manifest]=b'{"name":"caption-plugin","version":"0.7.0-rc.12"}\n'
        (f.repo/manifest).write_bytes(f.files[manifest])
        folder=f.repo/'substantial-history'
        folder.mkdir()
        for n in range(260):
            name=f'{n}.txt'
            data=f'historical source record {n}\n'.encode()
            (folder/name).write_bytes(data)
            f.files[f'substantial-history/{name}']=data
        f.git('add','.')
        f.git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','large prerelease')
        scope=f.scope | {'version':'0.7.0-rc.12',
                        'source_digest':digest(upgrade.make_manifest(f.files,'caption-plugin','0.7.0-rc.12'))}
        state=f.root/'large-state'
        state.mkdir()
        f.f=fixtures.Fixture(state,scope)
        f.registry=f.f.registry
        f.scope=scope
        spec=f.spec | {'scope':scope,'mode':'evolve',
                       'source':f.spec['source'] | {'commit':f.git('rev-parse','HEAD').strip()}}
        targets.add(f.registry,spec)
        lesson,_=f.lesson('blank-cues')
        propose=evolution.propose(f.registry,'caption',lesson)
        self.assertEqual(propose['version'],'0.7.0-rc.13')
        identity=evolution.plan(f.registry,'caption',propose['id'],f.edits)['candidate']
        receipt=evolution.build(f.registry,identity)
        self.assertEqual(receipt['status'],'validated',receipt)
        self.assertEqual(receipt['release_strategy'],'owner_workflow')
        self.assertEqual(receipt['candidate_tests']['tests'],2)
        with ZipFile(receipt['archive']) as package:
            self.assertEqual(len(package.namelist()),4)
            self.assertIn(b'line.strip()',package.read('source/normalize.py'))
        with self.assertRaisesRegex(ValueError,'existing package release'):
            evolution.activate(f.registry,identity)
        self.assertEqual(f.git('status','--porcelain'),'')
        self.assertEqual(evolution.next_release('v1.0.0b2'),'v1.0.0b3')
        self.assertLess(evolution.version('1.0.0-dev.3'),evolution.version('1.0.0-alpha.1'))
        self.assertLess(evolution.version('1.0.0-rc.9'),evolution.version('1.0.0'))

    def test_history_discovery_requires_exact_account_project_and_participation(self):
        f=self.fixture
        project=fixtures.PROJECT
        fixtures.enroll(f.f)
        service.tick(f.registry)
        home=f.root/'codex'
        home.mkdir(mode=0o700)
        (home/'config.toml').write_text('[plugins."caption-plugin@fixture"]\nenabled=true\n')
        workspace=str(f.repo)
        discovery.configure(f.registry,'caption',workspace,'fixture',home)
        scope=scope_key(f.scope)
        source=('caption',workspace,scope,'fixture',str(home),1,None)
        row={'id':'stored-fork','sessionId':'native-session','cwd':workspace,'updatedAt':12,'forkedFromId':'prior'}
        thread={'id':'turn-one','status':'completed','itemsView':'full','items':[
            {'type':'userMessage','id':'user','content':[
                {'type':'text','text':'Fix the blank cue in `caption.srt`.'},
                {'type':'skill','name':'caption-review','path':str(home/'plugins/cache/fixture/caption-plugin/1.0.0/skills/caption-review/SKILL.md')}]},
            {'type':'commandExecution','id':'executed','pluginId':'caption-plugin@fixture','command':'test','exitCode':1}]}
        test=self

        class Native:
            def call(self,method,params):
                if method=='thread/list':
                    test.assertTrue(params['currentAccountOnly'])
                    test.assertTrue(params['useStateDbOnly'])
                    test.assertTrue(params['archived'])
                    test.assertEqual(params['cwd'],workspace)
                    return {'data':[row],'nextCursor':None}
                test.assertEqual(method,'thread/turns/list')
                return {'data':[thread],'nextCursor':None}

        self.assertEqual(discovery.discover(f.registry,Native(),source,11),1)
        job=('stored-fork','native-session',12,1,0,'{}')
        self.assertEqual(discovery.process_job(f.registry,Native(),source,job,13),'attributed')
        with f.registry.connection() as db:
            result=topics.status(db,'caption','native-'+digest('stored-fork'),'fork')
            self.assertEqual(result['history']['coverage'],'full_accessible')
            self.assertEqual(result['history']['leads'][0]['validation'],'independent_evidence_required')
            self.assertEqual(db.execute('SELECT count(*) FROM lessons').fetchone()[0],0)
        self.assertFalse(discovery.confirms(thread,home,f.scope | {'version':'1.0.1'},'fixture'))
        self.assertFalse(discovery.confirms(thread | {'items':thread['items'][:1]},home,f.scope,'fixture'))

        message=fixtures.envelope('usage',fixtures.event(details=fixtures.assessment(),session='native-session'),
                                  'observer',f.scope,175)
        secret=f.root/'observed-test-key'
        secret.write_bytes(b'G'*32)
        secret.chmod(0o600)
        from datetime import datetime, timedelta, timezone
        expires=(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()
        enroll(f.registry,'native-observer','observer',f.scope,['observed'],secret,expires=expires)
        plugin_events.grant(f.registry,'native-observer',f.scope,project,expires,['usage'])
        message.update(actor='native-observer',basis='observed')
        plugin_events.submit(f.registry,message,sign(message,secret),secret)
        config={'registry':str(f.registry.directory)}
        with f.registry.connection() as db:
            turn=db.execute('SELECT turn FROM plugin_checkpoints').fetchone()[0]
        request={'session_id':'native-session','turn_id':turn,'stop_hook_active':False}
        self.assertEqual(discovery.finalize(config,f.root,request),{})
        self.assertEqual(discovery.finalize(config,f.repo,request),{'systemMessage':'CEE-LAST is activated.'})
        self.assertEqual(discovery.finalize(config,f.repo,request),{})
