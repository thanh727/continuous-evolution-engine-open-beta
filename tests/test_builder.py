import os
from pathlib import Path
import secrets
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from cee import builder, builder_research, builder_release, targets, trust
from cee.registry import Registry
from cee.store import now


CHECK = '''import csv
import sys

with open(sys.argv[1], newline='', encoding='utf-8') as stream:
    rows = csv.reader(stream, strict=True)
    head = next(rows, [])
    bad = [str(n) for n, row in enumerate(rows, 2) if len(row) != len(head)]
    print(','.join(bad))
'''
REPORT = '''import json
import subprocess
import sys
from pathlib import Path

checker = Path(__file__).resolve().parents[2] / 'table-check/scripts/check.py'
result = subprocess.check_output([sys.executable, str(checker), sys.argv[1]], text=True).strip()
print(json.dumps({'status': 'invalid' if result else 'valid', 'rows': result.split(',') if result else []}))
'''
ACCEPT = '''import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

class ExportTest(unittest.TestCase):
    def test_column_count(self):
        sample = Path(os.environ['TMPDIR']) / 'table.csv'
        sample.write_text('name,team\\nAlice,"North, East"\\nBob\\n')
        root = Path(os.environ.get("CEE_BUILDER_TEST_ROOT", str(Path.cwd())))
        checker = root / 'skills/table-check/scripts/check.py'
        actual = subprocess.check_output([sys.executable,str(checker),str(sample)],text=True)
        self.assertEqual('3', actual.strip())
        report = root / 'skills/import-report/scripts/report.py'
        if report.is_file():
            output = subprocess.check_output([sys.executable,str(report),str(sample)],text=True)
            self.assertEqual({'status':'invalid','rows':['3']}, json.loads(output))
'''


class BuilderFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory(prefix='cee-builder-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.work = self.root / 'project'
        self.work.mkdir()
        self.state = Registry(self.root / 'state')
        self.raw = self.work / 'raw'
        self.product = self.work / 'product'
        self.out = self.work / 'out'
        self.out.mkdir()
        self.tests = self.work / 'independent-checks'
        self.write(self.tests,'test_csv.py',ACCEPT)
        self.credential = self.root / 'reviewer.key'
        self.credential.write_bytes(secrets.token_bytes(32))
        self.credential.chmod(0o600)
        self.sequence = 0

    def write(self, root, path, data):
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(data)
        return file

    def create(self, plugin=False):
        self.plugin = plugin
        self.spec = {'kind':'plugin' if plugin else 'skill','package':'csv-intake','scope':'synthetic',
                     'workspace':str(self.work),'project':'csv-project','producer':'foreground-builder',
                     'objective':'Verify synthetic CSV column consistency before import.',
                     'requirements':{'column-count':'Report rows with the wrong field count.'}}
        if plugin:
            self.spec['requirements']['import-report'] = 'Summarize validation output as stable JSON.'
        else:
            self.spec |= {'topics':['fixture-topic'], 'coverage':'visible-only', 'trajectories':[
                {'reference':'fixture-correction','objective':'Import tabular exports','attempt':'Split on commas',
                 'problem':'A quoted comma was counted as a delimiter','correction':'Use a CSV parser',
                 'outcome':'A quoted field is kept intact','reusable':'Use parser before checking field count'}]}
        info = builder.begin(self.state,self.spec)
        self.run_id = info['run']
        self.scope = builder.review_scope(info['spec'],self.run_id)
        trust.enroll(self.state,'independent-review','reviewer',self.scope,['controlled'],self.credential)
        for directory, code in ((self.raw,CHECK),(self.product,CHECK.replace('enumerate(rows, 2)','enumerate(rows, 1)'))):
            self.write(directory,'skills/table-check/SKILL.md','---\nname: table-check\ndescription: Check field counts in a CSV export.\n---\n\nRun the local `scripts/check.py` on an approved input.\n')
            self.write(directory,'skills/table-check/scripts/check.py',code)
            self.write(directory,'tests/test_csv.py',ACCEPT)
            if plugin:
                self.write(directory,'skills/import-report/SKILL.md','---\nname: import-report\ndescription: Report CSV import readiness.\n---\n\nRun `scripts/report.py` on an approved input, then review rejected rows.\n')
                self.write(directory,'skills/import-report/scripts/report.py',REPORT)
                self.write(directory,'shared/schema.md','Output fields are `status` and `rows`. Both skills use physical row numbering beginning at 1.\n')
        return info

    def step(self, operation, payload):
        return builder.advance(Registry(self.state.directory),self.run_id,operation,payload)

    def review(self, stage, info, *, findings=(), closes=(), evidence=None, revision=None):
        self.sequence += 1
        criteria = dict.fromkeys(builder.QUALITY,True)
        revision = revision or (info['architecture_id'] if stage == 'architecture' else info['implementation']['revision'])
        msg = {'schema':'cee.evidence.v2','actor':'independent-review','basis':'controlled','kind':'artifact_review',
               'id':f'review-{self.sequence}','scope':self.scope,'at':now(),
               'payload':{'checkpoint':stage,'revision':revision,'evidence':evidence or f'check-{self.sequence}',
                          'criteria':criteria,'findings':list(findings),'closes':list(closes)}}
        return self.step('review',{'envelope':msg,'signature':trust.sign(msg,self.credential),'credential':str(self.credential)})

    def design(self):
        self.step('raw',{'directory':str(self.raw)})
        self.step('research',{'sources':[
            {'id':'python-csv','channel':'domain','status':'recorded','source':'https://docs.python.org/3/library/csv.html',
             'evidence':'csv.reader with newline and strict format handling','finding':'Use stdlib parser with no extra dependency.'},
            {'id':'codex-sample','channel':'github','status':'recorded','source':'https://github.com/openai/codex/blob/main/codex-rs/skills/src/assets/samples/skill-creator/SKILL.md',
             'evidence':'Skill layout examples','finding':'Package the checked script beside its discoverable SKILL.md.'},
            {'id':'openai-package','channel':'external','status':'recorded','source':'https://developers.openai.com/plugins/build/plugins',
             'evidence':'Local marketplace compatibility manifest','finding':'Use the native local marketplace layout.'},
            {'id':'local-checker','channel':'local','status':'recorded','source':'fixture:raw/table-check',
             'evidence':'Pinned raw fixture retained in CEE','finding':'Reuse the locally owned CSV checker and its tests.'}],
            'capabilities':{k:{'action':'REUSE' if k=='column-count' else 'DEVELOP',
                               'sources':['python-csv','local-checker'] if k=='column-count' else ['openai-package'],
                               'rationale':'Share parser and preserve tested data semantics.',
                               'reuse_permission':'Python standard library runtime; fixture code locally owned'}
                            for k in self.spec['requirements']}})
        parts = {'table-check':{'needs':[],'inputs':'CSV file','outputs':'Bad row numbers','requirements':['column-count']}}
        if self.plugin:
            parts['import-report'] = {'needs':['table-check'],'inputs':'Checker results','outputs':'JSON report',
                                      'requirements':['import-report']}
        return self.step('design',{'components':parts,'level':5 if self.plugin else 2,
            'roles':['requirements-analyst','software-developer','functional-test-expert','final-quality-reviewer'],
            'trigger':'Check export before import','non_trigger':'Do not modify original data','recovery':'Retain the source file',
            'resource':'Local Python standard library','maintenance':'Preserve versioned regression checks'})

    def acceptance_input(self):
        return {'test_directory':str(self.tests),'requirements':dict.fromkeys(self.spec['requirements'],['test_csv.py'])}

    def correction(self, artifact):
        origin = artifact['implementation']['revision']
        finding = {'id':'row-number-offset','severity':'major','component':'table-check',
                   'paths':['skills/table-check/scripts/check.py'],'correction':'Number rows starting after the header.',
                   'observation':'The first malformed record is reported as row 2 rather than row 3.',
                   'acceptance':'An independent check must report row 3 for this exact fixture.'}
        rejected = self.review('implementation',artifact,findings=[finding])
        self.assertFalse(rejected['reviews']['implementation']['passed'])
        self.assertFalse(self.review('implementation',rejected)['reviews']['implementation']['passed'])
        self.write(self.product,'skills/table-check/scripts/check.py',CHECK)
        current = self.step('implement',{'directory':str(self.product)})
        self.assertNotEqual(current['implementation']['revision'],origin)
        if self.plugin:
            filename = 'skills/import-report/scripts/report.py'
            self.assertEqual(current['implementation']['files'][filename],artifact['implementation']['files'][filename])
        with self.assertRaisesRegex(ValueError,'current exact revision'):
            self.review('implementation',current,revision=origin)
        return current, origin

    @staticmethod
    def closure(info,origin,verification,mode='corrected'):
        finding = info['findings']['row-number-offset']
        return {'id':'row-number-offset','origin':origin,'mode':mode,'verification':verification,
                'assignment':finding['assignment']['id'],'submission':finding.get('submissions',[{}])[-1].get('id'),
                'checks':'Run the independent CSV export contract and packaged regression.',
                'observation':'Observed row 3 for the malformed record in the quoted field fixture.'}

    def test_checkpoint_resume_and_open_findings(self):
        info = self.create(plugin=True)
        self.assertEqual('requirement',info['spec']['mode'])
        with self.assertRaisesRegex(ValueError,'unavailable'):
            self.step('test',{})
        designed = self.design()
        self.assertEqual(['table-check','import-report'],designed['architecture']['order'])
        self.review('architecture',designed)
        implementation = self.step('implement',{'directory':str(self.product)})
        revised,origin = self.correction(implementation)
        with self.assertRaisesRegex(ValueError,'checkpoints'):
            self.step('package',{'output':str(self.out/'invalid.zip')})
        with self.assertRaisesRegex(ValueError,'independent exact-revision evidence'):
            self.review('implementation',revised,closes=[self.closure(revised,origin,'unexecuted-old-acceptance')])
        with self.assertRaisesRegex(ValueError,'functional verification'):
            self.review('final',revised)

    def test_owner_deferral_and_unrelated_changes_cannot_satisfy_a_finding(self):
        self.create(plugin=True)
        designed = self.design()
        self.review('architecture',designed)
        implementation = self.step('implement',{'directory':str(self.product)})
        finding = {'id':'wrong-row','severity':'major','component':'table-check',
                   'paths':['skills/table-check/scripts/check.py'],'correction':'Correct row offset.',
                   'observation':'Output names a different row from the fixture.','acceptance':'Report row 3.'}
        reviewed = self.review('implementation',implementation,findings=[finding])
        assigned = reviewed['findings']['wrong-row']['assignment']['id']
        self.write(self.product,'skills/import-report/scripts/report.py',REPORT+'\n# unrelated\n')
        with self.assertRaisesRegex(ValueError,'preserve unrelated files'):
            self.step('implement',{'directory':str(self.product)})
        secret = self.root/'owner.key'
        secret.write_bytes(secrets.token_bytes(32))
        secret.chmod(0o600)
        trust.enroll(self.state,'fixture-owner','owner',self.scope,['controlled'],secret)
        record = {'schema':'cee.evidence.v2','actor':'fixture-owner','id':'deferral-one','kind':'artifact_feedback',
                  'scope':self.scope,'basis':'controlled','at':now(),'payload':{'id':'wrong-row',
                  'assignment':assigned,'gate':'first-release','specialist':'foreground-builder',
                  'required_verification':'Run exact CSV fixture again.'}}
        deferred = self.step('defer',{'envelope':record,'signature':trust.sign(record,secret),'credential':str(secret)})
        self.assertEqual(assigned,deferred['findings']['wrong-row']['deferral']['assignment'])
        self.assertFalse(deferred['reviews']['implementation']['passed'])
        with self.assertRaisesRegex(ValueError,'checkpoints'):
            self.step('package',{'output':str(self.out/'blocked.zip')})

    def test_research_and_context_limitations(self):
        info = self.create()
        self.assertEqual('experience',info['spec']['mode'])
        self.assertEqual('visible-only',info['spec']['coverage'])
        self.step('raw',{'directory':str(self.raw)})
        state = self.step('research',{'sources':[{'id':'no-network','channel':'github','status':'unavailable',
                         'finding':'No public research connector available.'}],
                         'capabilities':{'column-count':{'action':'DEVELOP','sources':[],'rationale':'Local handling.'}}})
        self.assertEqual(['unavailable'],state['research']['coverage']['github'])
        self.assertEqual('raw',state['journal'][0]['operation'])
        with patch.dict(os.environ,{'CEE_BUILDER_CRO':'off'}):
            self.assertEqual('disabled',builder_research.cro_plan({})['reason'])

    def test_project_source_is_pinned_and_changed_input_is_rejected(self):
        self.create()
        seed = self.write(self.work/'input','checked.csv','a,b\n1,2\n')
        spec = self.spec | {'topics':[],'coverage':'requirements','sources':{
                            'project':{'directory':str(seed.parent),'files':[seed.name]}}}
        info = builder.begin(self.state,spec)
        self.assertEqual('project',info['spec']['mode'])
        self.run_id = info['run']
        seed.write_text('changed')
        with self.assertRaisesRegex(ValueError,'source changed'):
            self.step('raw',{'directory':str(self.raw)})

    def test_privacy_and_dependency_cycle(self):
        self.create()
        self.write(self.raw,'skills/table-check/transcript/raw.md','explicit test content')
        with self.assertRaisesRegex(ValueError,'not eligible'):
            self.step('raw',{'directory':str(self.raw)})
        with self.assertRaisesRegex(ValueError,'cycle'):
            builder_research.topological({'a':['b'],'b':['a']})

    @unittest.skipUnless(os.environ.get('CEE_BUILDER_NATIVE') == '1','requires installed native runtimes and offline sandbox')
    def test_first_release_on_both_native_runtimes(self):
        self.real_release(plugin=False)

    @unittest.skipUnless(os.environ.get('CEE_BUILDER_NATIVE') == '1','requires installed native runtimes and offline sandbox')
    def test_plugin_release_and_failure_recovery(self):
        self.real_release(plugin=True, inject=True)

    @unittest.skipUnless(os.environ.get('CEE_BUILDER_NATIVE') == '1','requires installed native runtimes and offline sandbox')
    def test_multi_skill_release_on_both_native_runtimes(self):
        self.real_release(plugin=True)

    def real_release(self,plugin, inject=False):
        self.create(plugin)
        designed = self.design()
        self.review('architecture',designed)
        implementation = self.step('implement',{'directory':str(self.product)})
        failed = self.step('test',self.acceptance_input())['acceptance']
        self.assertEqual(1,failed['tests'],failed['log_tail'])
        self.assertIn("'3' != '2'",failed['log_tail'])
        self.assertFalse(failed['all_passed'])
        revised,origin = self.correction(implementation)
        accepted = self.step('test',self.acceptance_input())
        self.assertTrue(accepted['acceptance']['all_passed'],accepted['acceptance']['log_tail'])
        self.review('implementation',revised,closes=[self.closure(revised,origin,accepted['acceptance']['receipt'])])
        self.review('final',accepted)
        output = str(self.out/'csv-intake.zip')
        package = self.step('package',{'output':output})['package']
        self.assertEqual(package,self.step('package',{'output':output})['package'])
        home = self.root/'codex-home'
        home.mkdir(mode=0o700)
        config = home/'config.toml'
        original = b'[features]\nremote_plugin = false\nplugin_discovery_prefetch = false\n'
        config.write_bytes(original)
        config.chmod(0o600)
        data = {'home':str(home),'approved_home':str(home),'approved_manifest':package['manifest'],
                'repository':str(self.out/'source')}
        if inject:
            with patch('cee.native_release.inspect',side_effect=ValueError('injected isolated discovery failure')):
                with self.assertRaisesRegex(ValueError,'injected isolated discovery failure'):
                    builder_release.install(self.state,self.run_id,data)
            self.assertEqual(original,config.read_bytes())
            self.assertEqual('removed',builder.status(self.state,self.run_id)['phase'])
            with self.state.connection() as db:
                self.assertEqual([],targets.list_targets(db))
            return
        result = builder_release.install(self.state,self.run_id,data)
        self.assertEqual('registered',result['phase'])
        self.assertEqual(4 if plugin else 2,len(result['install']['receipts']))
        with self.state.connection() as db:
            row = targets.list_targets(db)
            self.assertEqual(2 if plugin else 1,len(row))
            self.assertTrue(all(item['effective_mode'] == 'evolve' for item in row))
            self.assertEqual(package['manifest'],row[0]['descriptor']['scope']['source_digest'])
        recovered = builder_release.recover(self.state,self.run_id)
        self.assertEqual('removed',recovered['phase'])
        self.assertEqual(original,config.read_bytes())
        with self.state.connection() as db:
            self.assertTrue(targets.list_targets(db)[0]['removed'])
