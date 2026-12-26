"""Cross-release contract on the actual CRO scheduler and worker transport."""

import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cee import builder, builder_orchestration
from cee.registry import Registry
from cee.store import digest

SOURCE = os.environ.get('SCIRIC_CRO_SOURCE')


class BuilderOrchestration(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name).resolve()
        self.workspace = root/'workspace'
        self.workspace.mkdir()
        self.registry = Registry(root/'state')
        self.fixture = root/'loopback'
        if SOURCE:
            source = Path(SOURCE)
            sys.path.insert(0,str(source/'plugins/cro/tools'))
            self.addCleanup(sys.path.pop,0)
            import cro_plugin_workflow
            import cro_context_index
            import cro_workflow_host
            self.scheduler,self.context,self.host = cro_plugin_workflow,cro_context_index,cro_workflow_host
            self.fixture.write_text(f'#!{sys.executable}\n'+(source/'tests/fixtures/public-worker-loopback.py').read_text())
            self.fixture.chmod(0o700)

    def test_accepts_only_the_active_matching_local_cro_release(self):
        home = self.workspace/'fake-home'
        receipt = home/'.local/share/cro-observe/workflow-release.json'
        receipt.parent.mkdir(parents=True)
        for version in ('0.2.2','0.2.3','0.2.4','0.2.5'):
            release = home/'.local/share/cro-releases'/f'CRO-{version}'
            plugin = release/'plugins/cro'
            tools = plugin/'tools'
            tools.mkdir(parents=True)
            manifest = plugin/'.codex-plugin/plugin.json'
            manifest.parent.mkdir()
            manifest.write_text(json.dumps({'name':'cro','version':version}))
            for module in builder_orchestration.CRO_MODULES:
                (tools/(module+'.py')).touch()
            active = {'phase':'active','version':version,'path':str(release)}
            receipt.write_text(json.dumps(active))
            receipt.chmod(0o600)
            self.assertEqual(tools,builder_orchestration.active_cro_tools(home))
            receipt.write_text(json.dumps(active|{'phase':'pending'}))
            with self.assertRaisesRegex(ValueError,'inactive'):
                builder_orchestration.active_cro_tools(home)
            receipt.write_text(json.dumps(active))
            manifest.write_text(json.dumps({'name':'cro','version':'0.2.1'}))
            with self.assertRaisesRegex(ValueError,'manifest disagrees'):
                builder_orchestration.active_cro_tools(home)
        receipt.write_text(json.dumps(active|{'path':str(self.workspace)}))
        with self.assertRaisesRegex(ValueError,'outside'):
            builder_orchestration.active_cro_tools(home)

    def begin(self,kind):
        return builder.begin(self.registry,{'kind':kind,'producer':'builder','package':f'csv-{kind}',
            'project':'sample','scope':'local-fixture','workspace':str(self.workspace),
            'objective':'Verify the synthetic export','requirements':{'csv':'Reject invalid CSV'}})['run']

    def options(self,kind):
        skills = {'skills/verify-csv/SKILL.md':'---\nname: verify-csv\ndescription: Check CSV inputs.\n---\n\nCheck the input.\n'}
        if kind=='plugin':
            skills['skills/report-csv/SKILL.md'] = '---\nname: report-csv\ndescription: Report CSV results.\n---\n\nSummarize the check.\n'
        packet = {'prompt':json.dumps({'files':skills}), 'public_transfer':True, 'inputs':[]}
        return {'public_packets':{'raw':packet|{'sha256':digest(packet)}}}

    def coordinate(self,key,options):
        dispatch = self.host.public_worker
        with patch.object(self.host,'public_worker',side_effect=lambda *args,**fields:dispatch(
                *args,**fields,clients=(self.fixture,),simulated=True)):
            return builder_orchestration.coordinate(self.registry,key,options,self.scheduler,self.host,self.context)

    @unittest.skipUnless(SOURCE,'requires paired exact CRO source')
    def test_both_builders_use_native_wire_once_and_resume_at_next_stage(self):
        for kind in ('skill','plugin'):
            key = self.begin(kind)
            options = self.options(kind)
            result = self.coordinate(key,options)
            self.assertEqual(['analysis','raw','discovery'],result['completed'])
            self.assertEqual('HOLD',result['status'])
            self.assertEqual(1,result['resources']['simulated_turns'])
            self.assertEqual(0,result['resources']['native_turns'])
            self.assertEqual('raw',builder.status(self.registry,key)['phase'])
            again = self.coordinate(key,options)
            self.assertEqual(1,again['resources']['dispatches']['model'])
            self.assertEqual('research',again['last_dispatch'])

    @unittest.skipUnless(SOURCE,'requires paired exact CRO source')
    def test_stale_public_context_holds_before_worker_reservation(self):
        key = self.begin('skill')
        options = self.options('skill')
        path = self.workspace/'synthetic-input.txt'
        path.write_text('changed after selection')
        packet = options['public_packets']['raw']
        packet['inputs'] = [{'id':'public-example','path':path.name,'sha256':'a'*64}]
        packet['sha256'] = digest({k:v for k,v in packet.items() if k!='sha256'})
        result = self.coordinate(key,options)
        self.assertEqual('HOLD',result['status'])
        self.assertEqual(0,result['resources']['dispatches']['model'])
        self.assertEqual(['analysis'],result['completed'])
        self.assertIn('context',result['reason'])

    @unittest.skipUnless(SOURCE,'requires paired exact CRO source')
    def test_cancellation_does_not_consume_or_duplicate_the_model_attempt(self):
        key = self.begin('skill')
        options = self.options('skill')
        first = self.coordinate(key,{})
        self.assertEqual(['analysis'],first['completed'])
        self.assertEqual('cancel-requested',builder_orchestration.cancel(self.registry,key)['status'])
        cancelled = self.coordinate(key,options)
        self.assertIn('cancelled',cancelled['reason'])
        self.assertEqual(0,cancelled['resources']['simulated_turns'])
        resumed = self.coordinate(key,options|{'resume':True})
        self.assertEqual(1,resumed['resources']['simulated_turns'])
        self.assertEqual(['analysis','raw','discovery'],resumed['completed'])

    def test_unavailable_and_child_paths_have_no_implicit_foreground_dispatch(self):
        key = self.begin('plugin')
        with patch.dict(os.environ,{'CEE_BUILDER_CRO':'off'}):
            self.assertEqual('unavailable',builder_orchestration.run(self.registry,key,{})['mode'])
        with patch.dict(os.environ,{'CEE_CRO_WORKER':'1'}):
            self.assertEqual('worker-child',builder_orchestration.run(self.registry,key,{})['mode'])
        self.assertEqual('analyzed',builder.status(self.registry,key)['phase'])
