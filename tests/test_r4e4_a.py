"""E4-A behavioral evidence. Portable fixtures, not Windows/WeChat GUI evidence."""
import hashlib, json, os, subprocess, sys, tempfile, threading, unittest, uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from contextlib import closing
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Adapter, Message, Page, Result
from collection_core import CoreError
from collection_pilot import pending
from full_media import MediaPolicy, IMAGE_QUALITIES
from r4d_archive import validate_options, publication
from r4e4_events import Journal, run_dir, captured_logs, LOG_LIMIT
from scan_recovery import scan, execute_scan, RecoveryCollector
from rule_store import RuleStore
from target_publish import publish
from product_service import Store, scope, handle
import foundation as f

class E4A(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);base=Path(t.name)
        self.root=f.initialize(base/'runtime');self.pilot=self.root/'work/configured-pilot';self.rs=RuleStore(self.root)
        self.rule=self.rs.create(dict(account='private-account',chat='private@chatroom',display_name='私有群名',destination=r'C:\Private\Target',layout=validate_options({})))
        self.store=Store(self.root,base/'control');self.rid=uuid.uuid4().hex
        self.path=run_dir(self.root,self.rid);self.target=base/'target';self.target.mkdir()
    def test_normal_scan_does_not_request_image_upgrade(self):
        from product_plan import validate_plan
        normal,body,plan=scope(self.root)
        forced,retry,retry_plan=scope(self.root,True)
        self.assertNotEqual(normal,forced)
        for review,request,expected in ((body,plan,False),(retry,retry_plan,True)):
            self.assertIs(review['upgrade'],expected)
            self.assertEqual(validate_plan(self.rs,request)[2:],(review['max_pages'],expected,expected))
        self.assertEqual(body['max_pages'],retry['max_pages'])
    def test_history_scope_is_single_rule_and_one_time(self):
        other=self.rs.create(dict(account='second',chat='second@chatroom',display_name=self.rule.display_name,destination=r'C:\Archive\Second'))
        key,_,_=scope(self.root)
        self.store.grant(key)
        req={'command':'review_history','rule_id':self.rule.rule_id}
        review=handle(self.store,req)
        self.assertFalse(review['approved'])
        self.assertEqual([r['rule_id'] for r in review['scope']['rules']],[self.rule.rule_id])
        run=dict(command='collect_history',rule_id=self.rule.rule_id,run_id=self.rid,
                 scope_digest=review['scope_digest'],challenge_id=review['challenge_id'])
        with patch.object(self.store,'run_legacy',return_value=('partial','TRIAL_ONLY')) as worker:
            with self.assertRaisesRegex(CoreError,'NEED_APPROVAL'):handle(self.store,run|{'challenge_id':None})
            with self.assertRaisesRegex(CoreError,'SCOPE_CHANGED'):handle(self.store,run|{'rule_id':other.rule_id})
            worker.assert_not_called()
            task=handle(self.store,run)
            self.assertEqual(task['snapshot']['mode'],'history')
            plan=worker.call_args.args[1]
            self.assertEqual(plan['max_pages'],200)
            self.assertFalse(plan['upgrade'] or plan['force'])
            self.assertEqual([r['rule_id'] for r in plan['rules']],[self.rule.rule_id])
            with self.assertRaisesRegex(CoreError,'CHALLENGE_INVALID'):handle(self.store,run|{'run_id':uuid.uuid4().hex})
            worker.assert_called_once()
        self.assertFalse(handle(self.store,req)['approved'])
        self.assertEqual(scope(self.root)[2]['max_pages'],20)

    def test_history_invalid_scope_and_revocation(self):
        for value in (None,False,'','unknown'):
            with self.assertRaises(CoreError):handle(self.store,dict(command='review_history',rule_id=value))
        review=self.store.review(False,self.rule.rule_id)
        self.store.revoke()
        with self.assertRaisesRegex(CoreError,'CHALLENGE_INVALID'):
            self.store.collect(self.rid,review['scope_digest'],False,True,challenge=review['challenge_id'],history_rule=self.rule.rule_id)

    def test_single_rule_retry_scope_no_upgrade_or_approval_reuse(self):
        from product_plan import validate_plan
        other=self.rs.create(dict(account='second',chat='second@chatroom',display_name=self.rule.display_name,destination=r'C:\Archive\Second'))
        self.store.grant(scope(self.root)[0])
        req=dict(command='review_rule_retry',rule_id=self.rule.rule_id)
        review=handle(self.store,req)
        self.assertFalse(review['approved'])
        self.assertEqual(review['scope']['mode'],'rule_retry')
        run=dict(command='collect_rule_retry',rule_id=self.rule.rule_id,run_id=self.rid,
                 scope_digest=review['scope_digest'],challenge_id=review['challenge_id'])
        with patch.object(self.store,'run_legacy',return_value=('partial','TRIAL_ONLY')) as worker:
            for bad in ({'rule_id':other.rule_id},{'command':'collect_history'},{'challenge_id':None}):
                with self.assertRaises(CoreError):handle(self.store,run|bad)
            worker.assert_not_called()
            handle(self.store,run)
            plan=worker.call_args.args[1]
            self.assertEqual(validate_plan(self.rs,plan)[2:],(20,False,True))
            self.assertEqual([x['rule_id'] for x in plan['rules']],[self.rule.rule_id])
            with self.assertRaises(CoreError):validate_plan(self.rs,plan|{'max_pages':200})
            with self.assertRaises(CoreError):validate_plan(self.rs,plan|{'rules':scope(self.root)[2]['rules']})
            with self.assertRaisesRegex(CoreError,'CHALLENGE_INVALID'):
                handle(self.store,run|{'run_id':uuid.uuid4().hex})
            worker.assert_called_once()

    def test_selected_history_binds_the_exact_enabled_set(self):
        from product_plan import validate_plan
        other=self.rs.create(dict(account='private-account',chat='second@chatroom',
            display_name='第二群',destination=r'C:\Private\Other',layout=validate_options({})))
        ids=[self.rule.rule_id,other.rule_id]
        for invalid in ([],ids*2,ids+['unknown']):
            with self.assertRaises(CoreError):
                handle(self.store,dict(command='review_selected_history',rule_ids=invalid))
        review=handle(self.store,dict(command='review_selected_history',rule_ids=ids))
        self.assertFalse(review['approved'])
        run=dict(command='collect_selected_history',rule_ids=ids,run_id=self.rid,
                 scope_digest=review['scope_digest'],challenge_id=review['challenge_id'])
        with patch.object(self.store,'run_legacy',return_value=('partial','TRIAL_ONLY')) as worker:
            with self.assertRaisesRegex(CoreError,'SCOPE_CHANGED'):
                handle(self.store,run|{'rule_ids':ids[:1]})
            worker.assert_not_called()
            handle(self.store,run)
            plan=worker.call_args.args[1]
            self.assertEqual(validate_plan(self.rs,plan)[2:],('all_local',False,False))
            self.assertEqual(set(ids),{r['rule_id'] for r in plan['rules']})
            with self.assertRaisesRegex(CoreError,'CHALLENGE_INVALID'):
                handle(self.store,run|{'run_id':uuid.uuid4().hex})
            worker.assert_called_once()

    def test_all_local_history_requires_separate_single_use_review(self):
        from product_plan import validate_plan
        rid=self.rule.rule_id
        self.store.grant(scope(self.root)[0])
        old=handle(self.store,dict(command='review_history',rule_id=rid))
        review=handle(self.store,dict(command='review_all_history',rule_id=rid))
        self.assertFalse(review['approved'])
        self.assertNotEqual(old['scope_digest'],review['scope_digest'])
        run=dict(command='collect_all_history',rule_id=rid,run_id=self.rid,
                 scope_digest=review['scope_digest'],challenge_id=review['challenge_id'])
        with patch.object(self.store,'run_legacy',return_value=('partial','TRIAL_ONLY')) as worker:
            with self.assertRaisesRegex(CoreError,'SCOPE_CHANGED'):
                handle(self.store,run|{'scope_digest':old['scope_digest']})
            with self.assertRaisesRegex(CoreError,'CHALLENGE_INVALID'):
                handle(self.store,run|{'challenge_id':old['challenge_id']})
            worker.assert_not_called()
            task=handle(self.store,run)
            self.assertEqual(task['snapshot']['mode'],'all_history')
            plan=worker.call_args.args[1]
            self.assertEqual(validate_plan(self.rs,plan)[2:],('all_local',False,False))
            for change in ({'upgrade':True},{'force':True},{'rules':plan['rules']*2},{'max_pages':None}):
                with self.assertRaises(CoreError):validate_plan(self.rs,plan|change)
            with self.assertRaisesRegex(CoreError,'CHALLENGE_INVALID'):
                handle(self.store,run|{'run_id':uuid.uuid4().hex})
            worker.assert_called_once()
        with self.assertRaises(CoreError):scope(self.root,all_local=True)

    def make_run(self):
        self.path.mkdir(parents=True);return Journal(self.path,self.rid)
    def test_snapshot_immutable_after_rename_delete_and_reopen(self):
        key,body,_=scope(self.root);r2=self.rs.create(dict(account='another',chat='second@chatroom',display_name='第二群',destination=r'C:\Archive\Second'))
        key,body,_=scope(self.root);r=self.store.collect(self.rid,key,False,True,runner=lambda *_:('partial','TRIAL_ONLY'))
        self.assertEqual([x['rule_id'] for x in r['snapshot']['rules']],[x['rule_id'] for x in body['rules']]);self.assertEqual(r['snapshot']['mode'],'normal')
        self.rs.edit(self.rule.rule_id,1,{'display_name':'new'});self.rs.delete(r2.rule_id,1)
        reopened=Store(self.root,self.store.private);self.assertEqual(reopened.snapshot(self.rid)['snapshot'],r['snapshot']);self.assertEqual({x['account_alias'] for x in r['snapshot']['rules']},{'账号 1','账号 2'});self.assertTrue(all(x['account_alias_source']=='local_label' for x in r['snapshot']['rules']))
    def test_legacy_unknown_no_invented_name(self):
        self.store.create(self.rid,'old');self.assertIsNone(self.store.snapshot(self.rid)['snapshot']);self.assertFalse(self.store.progress(self.rid,0)['available'])
    def test_journal_paged_resume_and_terminal(self):
        j=self.make_run()
        for i in range(103):j.emit('scan',rule_index=1,scanned=i,total=None)
        j.emit('terminal',terminal=True,state='partial');j.emit('scan',scanned=999)
        a=j.read();b=Journal(self.path,self.rid).read(a['next_seq']);self.assertTrue(a['more']);self.assertEqual([e['seq'] for e in a['events']+b['events']],list(range(1,105)));self.assertTrue(b['latest']['terminal']);self.assertFalse(b['more']);self.assertIsNone(a['events'][0]['total'])
    def test_separate_runs_and_cursor_validation(self):
        j=self.make_run();j.emit('scan',scanned=1);rid=uuid.uuid4().hex;p=run_dir(self.root,rid);p.mkdir();other=Journal(p,rid);other.emit('scan',scanned=2)
        self.assertEqual(j.read()['latest']['run_id'],self.rid);self.assertEqual(other.read()['latest']['scanned'],2)
        for bad in (-1,True,'1'):
            with self.assertRaises(CoreError):j.read(bad)
        with self.assertRaises(CoreError):run_dir(self.root,'../other')
    def test_empty_scan_and_real_multipage_counts(self):
        j=self.make_run();rows=[dict(shard='s',local_id=i,sort_seq=i,type='图片',sender_username='x',create_time=1767225600) for i in range(205,0,-1)]
        for idx,source in ((1,rows),(2,[])):
            a=Adapter('private-account',SimpleNamespace(get_messages=lambda chat,limit,offset:source[offset:offset+limit]))
            p,c=scan(a,self.rule.chat,progress=lambda phase,i,n:j.emit('scan' if phase=='read' else 'scan_recheck',rule_index=idx,page=i,scanned=n,total=None))
            j.emit('scan_complete',rule_index=idx,scanned=c['messages']);self.assertEqual(len(p.messages),len(source))
        self.assertEqual([x['scanned'] for x in j.read()['rules'] if x['stage']=='scan_complete'],[205,0]);self.assertFalse(c['coverage_proven'])
    def test_slow_item_visible_before_extract_completes_and_cross_batch_counts(self):
        j=self.make_run();started=threading.Event();resume=threading.Event();out={}
        def worker():
            with closing(RecoveryCollector(self.pilot,self.rule,'wx')) as c:
                c.save_policy(MediaPolicy('local_high','prefer_high'));c.r4d_ledger=True
                ms=[Message(self.rule.account,self.rule.chat,'s',i,i,'image',None,1767225600) for i in range(1,64)]
                def extract(m,stage):
                    if m.local_id==1:started.set();resume.wait(5)
                    if m.local_id==63:return pending('MEDIA_NOT_AVAILABLE')
                    p=stage/'image.jpg';data=str(m.local_id).encode();p.write_bytes(data);return Result('local_media_verified',IMAGE_QUALITIES['mid'],str(p),hashlib.sha256(data).hexdigest(),len(data),original_name='generated.jpg')
                a=SimpleNamespace(account=self.rule.account,db=SimpleNamespace(get_message_row=lambda *_a,**_kw:None))
                out['report']=execute_scan(c,self.rule,a,Page(tuple(ms),'SHORT_PAGE'),extract,upgrade=False,event=lambda stage,**kw:j.emit(stage,rule_index=1,rule_count=1,**kw))
        t=threading.Thread(target=worker);t.start()
        try:
            self.assertTrue(started.wait(15));e=j.read()['latest'];self.assertEqual(e['stage'],'item');self.assertEqual(e['material_index'],1);self.assertEqual(e['material_type'],'image');self.assertFalse(e['terminal'])
        finally:resume.set();t.join(30)
        self.assertFalse(t.is_alive());r=out['report'];last=j.read()['latest'];self.assertEqual(r['counts'],{'archived':62,'pending':1});self.assertEqual(last['counts'],r['counts']);self.assertEqual(last['processed'],63);self.assertEqual(last['total'],63);self.assertFalse(r['cursor_committed'])
    def test_actual_publish_path_after_db_commit_repeat_no_new_save(self):
        j=self.make_run()
        with closing(RecoveryCollector(self.pilot,self.rule,'wx')) as c:
            c.save_policy(MediaPolicy('local_high','prefer_high'));c.r4d_ledger=True
            m=Message(self.rule.account,self.rule.chat,'s',1,1,'image',None,1767225600)
            def extract(m,stage):
                p=stage/'image.jpg';p.write_bytes(b'data');return Result('local_media_verified',IMAGE_QUALITIES['mid'],str(p),hashlib.sha256(b'data').hexdigest(),4,original_name='generated.jpg')
            execute_scan(c,self.rule,SimpleNamespace(account=self.rule.account),Page((m,),'SHORT_PAGE'),extract,upgrade=False,retry=False)
            def saved(path):
                self.assertEqual(publication(c.db,self.rule.rule_id,hashlib.sha256(b'data').hexdigest())[3],'saved');self.assertEqual(path.read_bytes(),b'data');j.emit('saved_directory',rule_index=1,saved_directory=str(path.parent))
            r=publish(self.root,self.pilot,self.rule,destination=self.target,approved=True,ledger=True,on_saved=saved,progress=lambda i,n,counts:j.emit('publication',rule_index=1,processed=i,total=n,counts=counts));self.assertEqual(r['counts']['published'],1)
            self.assertEqual(j.read()['directories'],[str(self.target/self.rule.display_name)])
            r2=publish(self.root,self.pilot,self.rule,destination=self.target,approved=True,ledger=True,on_saved=lambda p:self.fail('duplicate save'));self.assertEqual(r2['counts']['history_skipped'],1)
    def test_worker_failure_cancel_and_interruption(self):
        j=self.make_run();key,body,_=scope(self.root)
        def runner(rid,plan):
            j.emit('scan',rule_index=1,scanned=42,total=None);self.store.cancel(rid);self.assertEqual(self.store.snapshot(rid)['state'],'cancel_requested');return 'cancelled','SAFE_RULE_BOUNDARY'
        self.store.collect(self.rid,key,False,True,runner=runner);self.assertEqual(j.read()['latest']['state'],'cancelled')
        rid=uuid.uuid4().hex;p=run_dir(self.root,rid);p.mkdir();j2=Journal(p,rid);self.store.create(rid,key,body);self.store.transition(rid,'running');j2.emit('item',rule_index=1,material_type='image');self.store.recover();self.assertEqual(j2.read()['latest']['state'],'interrupted')
        rid=uuid.uuid4().hex;p=run_dir(self.root,rid);p.mkdir();j3=Journal(p,rid)
        def fail(*args):raise OSError('private')
        self.store.collect(rid,key,False,True,runner=fail);self.assertEqual(j3.read()['latest']['state'],'failed')
    def test_redacted_projection_not_raw_paths_or_names(self):
        j=self.make_run();key,body,_=scope(self.root);self.store.create(self.rid,key,body);j.emit('publication',rule_index=1,counts={'published':3,'private-account':99},saved_directory='private-path',reason='private-error');out=json.dumps(handle(self.store,{'command':'diagnostic_summary','run_id':self.rid}),ensure_ascii=False)
        for value in ('private-account','private-path','private-error','私有群名',self.rid):self.assertNotIn(value,out)
        self.assertIn('published',out)
    def test_pipe_drain_large_output_is_bounded_and_separate(self):
        self.make_run()
        with captured_logs(self.path) as (out,err):
            p=subprocess.run([sys.executable,'-c',f'import sys;sys.stdout.buffer.write(b"A"*{LOG_LIMIT+100});sys.stderr.buffer.write(b"B"*{LOG_LIMIT+100})'],stdout=out,stderr=err,timeout=10)
        self.assertEqual(p.returncode,0)
        for name,ch in (('stdout',b'A'),('stderr',b'B')):
            files=list(self.path.glob(name+'*.log'));self.assertEqual(len(files),2);self.assertTrue(all(x.stat().st_size<=LOG_LIMIT for x in files));self.assertTrue(all(set(x.read_bytes())==set(ch) for x in files))
    def test_journal_write_failure_does_not_raise_into_business(self):
        j=self.make_run()
        with patch('r4e4_events.sqlite3.connect',side_effect=OSError('offline')):j.emit('collection',rule_index=1,counts={'archived':1})
        self.assertTrue(j.failed);self.assertFalse(j.read()['available'])
