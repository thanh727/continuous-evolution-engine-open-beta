"""Topic selection, semantic receipts and native foreground boundary regression."""

from hashlib import sha256
import json
from unittest import TestCase
from unittest.mock import patch

from cee import discovery, evolution, orchestration, runtime, semantic, service, targets
import test_cee020_evolution as fixture


class NativeFixture:
    def __init__(self, cwd):
        self.cwd=str(cwd)
        self.thread='topic-1'
        self.session='session-1'
        self.turns={}
        self.opens=[]

    def append(self,turn,*items,active=False):
        self.turns[turn]=('inProgress' if active else 'completed',list(items))

    def __enter__(self):
        return self

    def __exit__(self,*_):
        return False

    def call(self,method,params=None):
        if method in ('initialize','initialized'):
            return {}
        if method=='thread/list':
            assert params['currentAccountOnly'] is True and params['includedThreadIds']==[self.thread]
            return {'data':[{'cwd':self.cwd,'id':self.thread,'sessionId':self.session}],'nextCursor':None}
        assert params['threadId']==self.thread
        if method=='thread/turns/list':
            assert params['itemsView']=='notLoaded'
            return {'data':[{'id':key,'status':val[0]} for key,val in reversed(self.turns.items())],'nextCursor':None}
        assert method=='thread/items/list'
        turn=params['turnId']
        bucket=list(self.turns[turn][1])
        if params['sortDirection']=='desc':
            bucket.reverse()
        if params.get('cursor'):
            found=next(index for index,value in enumerate(bucket) if value['id']==params['cursor']['itemId'])
            bucket=bucket[found+1:]
        if bucket:
            self.opens.append(bucket[0]['id'])
        return {'data':[{'turnId':turn,'item':value} for value in bucket[:1]],'nextCursor':'more' if len(bucket)>1 else None}


def message(identity,text):
    return {'id':identity,'type':'userMessage','content':[{'type':'text','text':text}]}


class TopicDriven(TestCase):
    def setUp(self):
        self.example=fixture.ExecutableEvolutionTests()
        self.example.setUp()
        self.addCleanup(self.example.doCleanups)
        f=self.example
        self.registry=f.registry
        fixture.enroll(f.f)
        self.work=f.repo
        self.home=f.root/'codex'
        self.home.mkdir(mode=0o700)
        (self.home/'config.toml').write_text('[plugins."caption-plugin@fixture"]\nenabled=true\n')
        discovery.configure(self.registry,'caption',str(self.work),'fixture',self.home)
        self.app=NativeFixture(self.work)
        wire=patch.object(semantic,'native',return_value=self.app)
        wire.start()
        self.addCleanup(wire.stop)

    def begin(self,**options):
        return semantic.start(self.registry,self.work,self.app.thread,**options)

    def commit(self,run,batch,findings=(),summary='The work addressed scoped caption behavior.'):
        return semantic.record(self.registry,run,{'schema':'cee.semantic.v1','batch':batch['batch'],
                                                 'summary':summary,'findings':list(findings)})

    def test_first_retrospective_and_incremental_do_not_reread_previous_text(self):
        self.app.append('old-turn',message('old-item','The first attempt left invalid caption cues.'))
        self.app.append('recent-turn',message('fixed-item','Complete correction of blank cues.'))
        run=self.begin()
        self.assertEqual(run['mode'],'retrospective')
        window=semantic.window(self.registry,run['run'])
        self.assertEqual(len(window['items']),2)
        self.assertTrue(window['terminal'])
        self.assertEqual(self.commit(run['run'],window)['status'],'complete')
        self.app.opens.clear()
        self.app.append('later-turn',message('new-item','Use the same method on the next deliverable.'))
        run=self.begin()
        self.assertEqual(run['mode'],'incremental')
        next_window=semantic.window(self.registry,run['run'])
        self.assertEqual(self.app.opens,['new-item'])
        self.assertIn('scoped caption',next_window['prior'])
        self.assertEqual(self.commit(run['run'],next_window)['status'],'complete')

    def test_interruption_keeps_prior_checkpoint_and_rejects_forged_references(self):
        self.app.append('old-turn',message('item','Review scope.'))
        run=self.begin()['run']
        batch=semantic.window(self.registry,run)
        finding={'target':'caption','confidence':'possible','category':'review_gap','disposition':'INSUFFICIENT_EVIDENCE',
                 'trajectory':'This candidate needs independent evidence.','evidence':['outside-topic'],
                 'current_source':None,'source_anchor':None,'lesson':None}
        with self.assertRaisesRegex(ValueError,'native references'):
            self.commit(run,batch,[finding])
        self.assertEqual(self.begin()['status'],'resumed')
        with self.registry.connection() as db:
            self.assertEqual(db.execute('SELECT anchor,analyzed_at FROM semantic_topics').fetchone(),(None,None))
        semantic.abandon(self.registry,run)
        with self.registry.connection() as db:
            self.assertEqual(db.execute('SELECT anchor,pending FROM semantic_topics').fetchone(),(None,None))

    def test_multi_skill_observation_and_exact_source_reconciliation(self):
        f=self.example
        twin=f.scope | {'skill':'another-caption-skill'}
        f.f.add_scope(twin,'-other')
        fixture.enroll(f.f,twin,'-other')
        targets.add(self.registry,f.spec | {'id':'other-caption','scope':twin})
        discovery.configure(self.registry,'other-caption',str(self.work),'fixture',self.home)
        self.app.append('old-turn',message('item','Review the corrective method across both skills.'))
        run=self.begin()['run']
        window=semantic.window(self.registry,run)
        self.assertEqual(set(window['targets']),{'caption','other-caption'})
        reference=window['items'][0]['reference']
        source={'path':'normalize.py','sha256':sha256((self.work/'normalize.py').read_bytes()).hexdigest()}
        finding={'target':'caption','confidence':'supported','category':'caption_method','disposition':'ALREADY_INTEGRATED',
                 'trajectory':'An independent current check can reuse the existing filtering method.',
                 'evidence':[reference],'current_source':f.scope['source_digest'],'source_anchor':source,'lesson':None}
        other=finding | {'target':'other-caption','category':'scoped_preference','disposition':'PROJECT_SPECIFIC',
                         'current_source':None,'source_anchor':None}
        self.assertEqual(self.commit(run,window,[finding,other])['findings'],2)
        self.assertEqual(self.commit(run,window,[finding,other])['status'],'duplicate')
        with self.registry.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_target_checkpoints').fetchone()[0],2)
            self.assertEqual(db.execute('SELECT count(*) FROM evolution_opportunities').fetchone()[0],0)

    def test_ordinary_native_boundary_freezes_active_prefix_and_signals_once(self):
        with patch.object(discovery,'step',side_effect=AssertionError('collector scanned unrelated topics')):
            self.assertEqual(service.tick(self.registry)['history_discovery'],{'stage':'targeted_only'})
        config={'registry':str(self.registry.directory),'projects':{}}
        payload={'cwd':str(self.work),'hook_event_name':'UserPromptSubmit','session_id':self.app.session,'turn_id':'live-turn',
                 'prompt':'Resolve formatting of the current production captions.'}
        self.app.append('live-turn',message('meaningful-result','The revised package is ready for review.'),active=True)
        self.assertIn('hookSpecificOutput',runtime.handle(self.example.root,config,payload,self.work))
        self.assertEqual(runtime.handle(self.example.root,config,payload,self.work),{})
        stop=payload | {'hook_event_name':'Stop','stop_hook_active':False}
        self.assertEqual(runtime.handle(self.example.root,config,stop,self.work),{})
        run=self.begin(foreground=True,work='deliverable')['run']
        self.app.turns['live-turn'][1].append(message('after-cutoff','Another message after the selected completion boundary.'))
        window=semantic.window(self.registry,run)
        self.assertEqual(self.app.opens[-1],'meaningful-result')
        self.assertTrue(window['terminal'])
        self.assertEqual(self.commit(run,window)['status'],'complete')
        self.assertEqual(runtime.handle(self.example.root,config,stop,self.work),{'systemMessage':'CEE-LAST is activated.'})
        self.assertEqual(runtime.handle(self.example.root,config,stop,self.work),{})
        with self.registry.connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_findings').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM native_topic_jobs').fetchone()[0],0)

    def test_targeted_pass_does_not_mark_another_skill_as_analyzed(self):
        f=self.example
        twin=f.scope | {'skill':'other-caption-review'}
        f.f.add_scope(twin,'-second')
        fixture.enroll(f.f,twin,'-second')
        targets.add(self.registry,f.spec | {'id':'other-caption','scope':twin})
        discovery.configure(self.registry,'other-caption',str(self.work),'fixture',self.home)
        self.app.append('first-turn',message('item-1','Initial user objective and another skill.'))
        first=self.begin(target='caption')
        self.commit(first['run'],semantic.window(self.registry,first['run']))
        self.app.append('later-turn',message('item-2','Later result.'))
        next_run=self.begin()
        self.assertEqual(next_run['mode'],'retrospective')
        window=semantic.window(self.registry,next_run['run'])
        self.assertEqual(list(window['targets']),['other-caption'])
        self.assertIn('Initial user objective',window['items'][0]['content'])
        self.commit(next_run['run'],window)
        left=self.begin()
        self.assertEqual(left['mode'],'incremental')
        new_window=semantic.window(self.registry,left['run'])
        self.assertEqual(list(new_window['targets']),['caption'])
        self.assertEqual(len(new_window['items']),1)
        self.assertIn('Later result',new_window['items'][0]['content'])

    def test_unindexed_native_foreground_can_evaluate_only_visible_work(self):
        self.app.session=self.app.thread
        original=self.app.call
        def unavailable(method,params=None):
            if method=='thread/list':
                return {'data':[],'nextCursor':None}
            self.assertIn(method,('initialize','initialized'))
            return original(method,params)
        self.app.call=unavailable
        service.tick(self.registry)
        config={'registry':str(self.registry.directory),'projects':{}}
        request={'cwd':str(self.work),'hook_event_name':'UserPromptSubmit','session_id':self.app.thread,'turn_id':'live-turn'}
        runtime.handle(self.example.root,config,request,self.work)
        with patch.dict('os.environ',{'CODEX_THREAD_ID':self.app.thread}):
            run=self.begin(foreground=True,work='review')
            self.assertEqual(run['mode'],'visible')
            batch=semantic.window(self.registry,run['run'])
            self.assertEqual(batch['items'][0]['type'],'visible_current_work')
            self.assertEqual(self.commit(run['run'],batch)['status'],'visible_complete')
            with self.assertRaisesRegex(ValueError,'unavailable'):
                self.begin(full=True)
        with self.registry.connection() as db:
            self.assertEqual(db.execute('SELECT anchor,analyzed_at FROM semantic_topics').fetchone(),(None,None))
            self.assertEqual(db.execute('SELECT count(*) FROM semantic_target_checkpoints').fetchone()[0],0)
        stop=request | {'hook_event_name':'Stop','stop_hook_active':False}
        self.assertEqual(runtime.handle(self.example.root,config,stop,self.work),{'systemMessage':'CEE-LAST is activated.'})

    def test_current_validated_experience_reuses_only_authorized_evolution_queue(self):
        f=self.example
        targets.change(self.registry,'caption','mode','evolve')
        lesson,_=f.lesson('meaningful-fix')
        with self.registry.connection() as db:
            db.execute('DELETE FROM evolution_opportunities')
        self.app.append('historic-turn',message('item','Document the reusable correction to the blank-cue behavior.'))
        run=self.begin()['run']
        window=semantic.window(self.registry,run)
        learned={'target':'caption','confidence':'supported','category':'verified_fix','disposition':'IMPROVEMENT_REQUIRED',
                 'trajectory':'Use this correction for the same current defect.',
                 'evidence':[window['items'][0]['reference']],'current_source':f.scope['source_digest'],
                 'source_anchor':{'path':'normalize.py','sha256':sha256((self.work/'normalize.py').read_bytes()).hexdigest()},
                 'lesson':lesson}
        receipt=self.commit(run,window,[learned])
        self.assertEqual(receipt['validated_links'],1)
        with self.registry.connection() as db:
            self.assertEqual(evolution.opportunities(db,'caption')[0]['lesson'],lesson)
        orchestration.configure(self.registry,'caption',{'schema':'cee.evolution.policy.v1','lesson':lesson,
            'revision':1,'benefit':'remove-blank-cues','execution':'deterministic','edits':f.edits,'release':'candidate'})
        built=orchestration.step(self.registry)
        self.assertEqual(built['stage'],'candidate_validated')
        with self.registry.connection() as db:
            result=evolution.load_plan(db,built['candidate'])[-1]
        self.assertIn('line.strip()',fixture.Path(result['diff']).read_text())
        self.assertTrue(result['candidate_tests']['all_passed'])
