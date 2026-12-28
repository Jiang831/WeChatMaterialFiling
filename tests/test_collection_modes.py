import json,sys,tempfile,unittest,uuid
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message,Page
from collection_core import CoreError
from collection_pilot import pending
from full_media import MediaPolicy
from rule_store import RuleStore
from manual_intake import intake
from product_service import Store,handle,scope
from product_plan import validate_plan
from scan_recovery import RecoveryCollector,execute_scan,PauseGate
from PIL import Image

class WorkflowTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base=Path(temp.name)
        self.root=self.base/'runtime'
        self.target=self.base/'分类'
        self.target.mkdir()
        self.store=RuleStore(self.root)
        self.rule=self.store.create(dict(account='a',chat='g@chatroom',display_name='群',destination=str(self.target)))
        self.pilot=self.root/'work'/'configured-pilot'
        self.c=RecoveryCollector(self.pilot,self.rule,'wx')
        self.c.r4d_ledger=True
        self.addCleanup(self.c.close)
        self.c.save_policy(MediaPolicy('local_high','prefer_high'))
        self.msg=lambda i:Message('a','g@chatroom','s',i,i,'image','sender',1767225600+i)
        self.file=self.base/'wrong-name.dat'
        Image.new('RGB',(12,13),'blue').save(self.file,format='PNG')
        self.trace=[]

    def scan(self,mode,ids):
        def extract(m,stage):
            self.trace.append(m.local_id)
            return pending('MEDIA_NOT_AVAILABLE')
        return execute_scan(self.c,self.rule,SimpleNamespace(account='a'),
            Page(tuple(map(self.msg,ids)),'SHORT_PAGE'),extract,upgrade=False,
            collection_mode=mode)

    def manual(self,command='manual_list',**kwargs):
        return intake(self.root,self.pilot,self.rule,dict(command=command,**kwargs))

    def test_batch_video_handling_is_atomic(self):
        from manual_intake import mark_expired_videos
        from product_bridge import local,library_counts
        from r4d_archive import list_records
        from product_service import read_rules
        from full_media import VIDEO_EXPIRED
        import sqlite3,contextlib
        self.msg=lambda i:Message('a','g@chatroom','s',i,i,'video','sender',1767225600+i)
        self.scan('incremental',[1,2])
        q=dict(command='set_video_handled',approved=True,handled=True,rule_id=self.rule.rule_id,
               revision=self.rule.revision,account='a',shard='s',local_id='1',seq='1',reason=VIDEO_EXPIRED)
        def apply(**overrides):return local(self.root,self.pilot,q|overrides)
        def count():
            rows=read_rules(self.root)
            library_counts(self.root,self.pilot,rows)
            return rows[0]['pending_count']
        with self.assertRaises(CoreError):apply()
        mark_expired_videos(self.pilot,self.rule,{row['token'] for row in self.manual()})
        pair=[q,dict(q,local_id='2',seq='2')]
        for invalid in ([],[q,q],[q]*101,[q,dict(pair[1],seq='7')],[q,dict(pair[1],reason='OTHER')]):
            with self.assertRaises(CoreError):apply(items=invalid)
            self.assertEqual(count(),2)
        with patch('manual_intake.tempfile.NamedTemporaryFile',side_effect=OSError):
            with self.assertRaisesRegex(CoreError,'PENDING_BACKUP_FAILED'):apply(items=pair)
        self.assertEqual(count(),2)
        self.assertEqual(apply(items=pair)['count'],2)
        self.assertEqual(count(),0)
        self.assertEqual(apply(items=pair)['count'],0)
        self.assertEqual(len(list(self.pilot.parent.glob('pre-pending-*.sqlite3'))),1)
        self.assertEqual(apply(items=pair,handled=False)['count'],2)
        self.assertEqual(count(),2)

    def test_handled_expired_video_scope_backup_and_restore(self):
        from manual_intake import mark_expired_videos
        from product_bridge import local,library_counts
        from r4d_archive import list_records
        from product_service import read_rules
        from full_media import VIDEO_EXPIRED
        import sqlite3,contextlib
        self.msg=lambda i:Message('a','g@chatroom','s',i,i,'video','sender',1767225600+i)
        self.scan('incremental',[1,2])
        q=dict(command='set_video_handled',approved=True,handled=True,rule_id=self.rule.rule_id,
               revision=self.rule.revision,account='a',shard='s',local_id='1',seq='1',reason=VIDEO_EXPIRED)
        def apply(**overrides):return local(self.root,self.pilot,q|overrides)
        def count():
            rows=read_rules(self.root)
            library_counts(self.root,self.pilot,rows)
            return rows[0]['pending_count']
        with self.assertRaises(CoreError):apply()
        mark_expired_videos(self.pilot,self.rule,{row['token'] for row in self.manual()})
        for bad in (dict(approved=False),dict(seq='2'),dict(account='other'),dict(revision=8),dict(reason='PUBLISH_INTENT'),dict(handled=1)):
            with self.assertRaises(CoreError):apply(**bad)
        self.assertEqual(count(),2)
        with patch('manual_intake.tempfile.NamedTemporaryFile',side_effect=OSError):
            with self.assertRaisesRegex(CoreError,'PENDING_BACKUP_FAILED'):apply()
        self.assertEqual(count(),2)
        self.assertTrue(apply()['changed'])
        self.assertFalse(apply()['changed'])
        backup,=self.pilot.parent.glob('pre-pending-*.sqlite3')
        with contextlib.closing(sqlite3.connect(backup)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM items WHERE state='pending'").fetchone()[0],2)
        self.assertEqual(count(),1)
        self.assertEqual([x['number'] for x in self.manual()],['2'])
        rows=list_records(self.pilot,self.rule,publication_filter='handled')['rows']
        self.assertEqual([(x['local_id'],x['pending_reason']) for x in rows],[('1',VIDEO_EXPIRED)])
        self.assertTrue(apply(local_id='2',seq='2')['changed'])
        self.trace.clear()
        with patch('scan_recovery.imported_video_available',return_value=True):
            for mode in ('incremental','fill','history'):
                result=self.scan(mode,[1,2])
                self.assertEqual(result['state']['items'],{'handled':2})
                self.assertEqual(result['retry_outcome']['previous'],0)
            self.assertEqual(self.trace,[])
            self.assertEqual(count(),0)
            self.assertTrue(apply(handled=False)['changed'])
            self.assertFalse(apply(handled=False)['changed'])
            self.assertEqual(count(),1)
            self.scan('fill',[1,2])
            self.assertEqual(self.trace,[1])

    def test_expiry_survives_fill_and_failed_phone_import(self):
        from manual_intake import mark_expired_videos
        from full_media import VIDEO_EXPIRED
        from unittest.mock import patch
        self.msg=lambda i:Message('a','g@chatroom','s',i,i,'video','sender',1767225600+i)
        self.scan('incremental',[1])
        for _ in range(2):mark_expired_videos(self.pilot,self.rule,{self.manual()[0]['token']})
        self.trace.clear()
        activity=self.scan('fill',[1])['retry_activity']
        self.assertEqual(activity,{'attempted':0,'skipped_expired':1})
        from product_bridge import pending_target
        q=dict(account='a',digest='',shard='s',local_id='1',seq='1')
        self.assertEqual(pending_target(self.pilot,self.rule,q)[0],('s',1,1))
        for key in ('seq','account','digest','local_id','shard'):
            with self.assertRaises(CoreError):pending_target(self.pilot,self.rule,q|{key:'2'})
        self.scan('incremental',[1])
        self.assertEqual(self.trace,[])
        with patch('scan_recovery.imported_video_available',return_value=True):
            self.assertEqual(self.scan('fill',[1])['retry_activity'],{'attempted':1,'skipped_expired':0})
        self.assertEqual(self.trace,[1])
        self.assertEqual(self.manual()[0]['reason'],VIDEO_EXPIRED)

    def choice(self):
        self.scan('incremental',[1])
        return dict(token=self.manual()[0]['token'],path=str(self.file))

    def test_incremental_pending_order_and_no_new_foreground(self):
        self.scan('incremental',[1,2,3])
        self.trace.clear()
        self.scan('incremental',[1,2,3,4])
        self.assertEqual(self.trace,[4])
        self.trace.clear()
        self.scan('fill',[2,1,4,3,5])
        self.assertEqual(self.trace,[4,3,2,1])
        self.assertEqual(len(self.manual()),4)

    def test_old_archive_preview_and_recheck(self):
        import sqlite3
        from manual_intake import backup_intake
        from collection_core import digest
        self.choice()
        old=self.base/'configured.db'
        with sqlite3.connect(self.pilot/'configured.db') as db,sqlite3.connect(old) as copy:
            db.backup(copy)
            copy.execute("UPDATE items SET state='archived',digest=?",(digest(self.file),))
            copy.execute("CREATE TABLE IF NOT EXISTS r4d_publications(rule_id,digest,path,size,state)")
            copy.execute("INSERT INTO r4d_publications(rule_id,digest,path,size,state) VALUES(?,?,?,?,'saved')",
                         (self.rule.rule_id,digest(self.file),str(self.file),self.file.stat().st_size))
        db.close();copy.close()
        def run(cmd,**kw):
            return backup_intake(self.root,self.pilot,self.rule,dict(command=cmd,database=str(old),folder=str(self.base/'old'),**kw))
        folder=self.base/'old';folder.mkdir()
        moved=self.file.rename(folder/self.file.name)
        plan=run('backup_preview')
        self.assertEqual(plan['count'],1)
        self.assertEqual(self.manual()[0]['state'],'pending')
        with self.assertRaises(CoreError):run('backup_apply',plan=plan['plan'])
        data=moved.read_bytes()
        moved.write_bytes(bytes(len(data)))
        with self.assertRaises(CoreError):run('backup_apply',approved=True,plan=plan['plan'])
        moved.write_bytes(data)
        self.assertEqual(run('backup_apply',approved=True,plan=plan['plan'])['saved'],1)
        self.assertEqual(run('backup_preview')['count'],0)

    def test_untrusted_name_same_content_idempotent(self):
        item=self.choice()
        preview=self.manual('manual_preview',**item)
        self.assertEqual(preview['extension'],'.png')
        args=dict(**item,approved=True,sha256=preview['sha256'])
        result=self.manual('manual_apply',**args)
        self.assertEqual(result['state'],'saved')
        dest=Path(result['path'])
        self.assertNotIn('wrong-name',dest.name)
        self.assertEqual(dest.read_bytes(),self.file.read_bytes())
        self.assertEqual(self.manual('manual_apply',**args),result)
        self.trace.clear()
        self.scan('fill',[1])
        self.assertFalse(self.trace)
        self.assertEqual(self.manual()[0]['quality'],'manual_image')
        self.assertEqual(len(list(self.target.rglob('*.png'))),1)

    def test_changed_and_unapproved_files(self):
        item=self.choice()
        h=self.manual('manual_preview',**item)['sha256']
        with self.assertRaisesRegex(CoreError,'NEED_APPROVAL'):
            self.manual('manual_apply',**item,sha256=h)
        Image.new('RGB',(12,13),'red').save(self.file,format='PNG')
        with self.assertRaisesRegex(CoreError,'MANUAL_FILE_CHANGED'):
            self.manual('manual_apply',**item,approved=True,sha256=h)
        self.assertEqual(self.manual()[0]['state'],'pending')
        self.assertFalse(list(self.target.iterdir()))

    def test_bad_data_and_wrong_binding(self):
        item=self.choice()
        self.file.write_bytes(b'no')
        with self.assertRaises(CoreError):self.manual('manual_preview',**item)
        with self.assertRaisesRegex(CoreError,'MESSAGE_IDENTITY_CHANGED'):
            self.manual('manual_preview',path=str(self.file),token='wrong')

    def test_publication_failure_is_visible_and_resumable(self):
        item=self.choice()
        h=self.manual('manual_preview',**item)['sha256']
        with patch('manual_intake.publish',return_value={'status':'PARTIAL'}):
            result=self.manual('manual_apply',**item,approved=True,sha256=h)
        self.assertEqual(result['state'],'unpublished')
        self.file.unlink()
        self.assertEqual(self.manual('manual_apply',**item,approved=True,sha256=h)['state'],'saved')

    def test_strict_quality_never_promoted(self):
        item=self.choice()
        self.c.save_policy(MediaPolicy('original_only','prefer_high'))
        with self.assertRaisesRegex(CoreError,'QUALITY_POLICY'):
            self.manual('manual_apply',**item,approved=True,sha256=self.manual('manual_preview',**item)['sha256'])
        self.assertEqual(self.manual()[0]['state'],'pending')

    def test_pause_resume_stop(self):
        gate=PauseGate(self.base/'cancel.request')
        gate.pause.touch()
        with patch('time.sleep',side_effect=lambda _:gate.pause.unlink()) as sleep:
            self.assertFalse(gate.is_file())
            sleep.assert_called_once()
        gate.pause.touch()
        gate.path.touch()
        self.assertTrue(gate.is_file())

    def test_checked_groups_bind_review_worker_and_challenge(self):
        other=self.store.create(dict(account='a',chat='other@chatroom',display_name='群',destination=str(self.target)))
        store=Store(self.root,self.base/'private')
        for fill,force in ((False,False),(True,False),(False,True)):
            opts={} if fill else {'force':force}
            suffix='_fill' if fill else ''
            one=[other.rule_id]
            review=handle(store,dict(command='review'+suffix,rule_ids=one,**opts))
            self.assertEqual([r['rule_id'] for r in review['scope']['rules']],one)
            req=dict(command='collect'+suffix,rule_ids=one,scope_digest=review['scope_digest'],
                     challenge_id=review['challenge_id'],run_id=uuid.uuid4().hex,**opts)
            with patch.object(store,'run_legacy',return_value=('partial','TRIAL_ONLY')) as worker:
                for bad in ([],None,['unknown'],one+one,[self.rule.rule_id],one+[self.rule.rule_id]):
                    with self.assertRaises(CoreError):handle(store,req|{'rule_ids':bad})
                worker.assert_not_called()
                handle(store,req)
                plan=worker.call_args.args[1]
                self.assertEqual([r.rule_id for r in validate_plan(self.store,plan)[0]],one)
                self.assertEqual(bool(plan.get('pending_only')),fill)
                self.assertEqual(plan['upgrade'],force)
            self.assertFalse(handle(store,dict(command='review',force=False))['approved'])

    def test_foreground_grant_is_separate(self):
        store=Store(self.root,self.base/'private')
        store.grant(scope(self.root)[0])
        review=handle(store,{'command':'review_fill'})
        self.assertFalse(review['approved'])
        request=dict(command='collect_fill',run_id=uuid.uuid4().hex,scope_digest=review['scope_digest'],challenge_id=None)
        with self.assertRaises(CoreError):handle(store,request)
        with patch.object(store,'run_legacy',return_value=('partial','TRIAL_ONLY')) as worker:
            handle(store,request|dict(challenge_id=review['challenge_id']))
            plan=worker.call_args.args[1]
            self.assertTrue(plan['pending_only'])
            validate_plan(self.store,plan)
            with self.assertRaises(CoreError):validate_plan(self.store,plan|dict(force=True))
        self.assertFalse(handle(store,{'command':'review_fill'})['approved'])

    def test_silent_backend_has_no_viewer_or_peer_reader(self):
        import scan_cli as cli
        page=Page((self.msg(1),),'SHORT_PAGE')
        adapter=SimpleNamespace(account='a',db=None,verify_account=lambda _:None,
            discover_groups=lambda:{'groups':[{'chat':self.rule.chat}]})
        class Local:
            def __init__(self,*args,**kw):pass
        with patch.object(cli,'Adapter',return_value=adapter), \
             patch.object(cli,'verified_scan',return_value=(page,dict(observed_end=True,budget_exhausted=False,messages=1))), \
             patch.object(cli,'OriginalFetch',side_effect=AssertionError('foreground')), \
             patch.object(cli,'forward_peer',return_value=None) as peer, \
             patch.object(cli,'extract_media',return_value=pending('MEDIA_NOT_AVAILABLE')) as extract:
            def run(mode):
                return cli.run_rule(self.root,self.pilot,self.rule,[{'account':'a','wxid':'wx'}],
                    {},20,False,False,lambda **kwargs:None,Local,ledger=True,collection_mode=mode)
            run('incremental')
            self.assertIsNone(extract.call_args.kwargs['fetch_original'])
            self.assertIsNone(peer.call_args.kwargs['reader'])
            run('incremental')
            self.assertEqual(extract.call_count,1)
            run('history')
            self.assertEqual(extract.call_count,2)

    def test_pause_is_bound_to_running_foreground_task(self):
        store=Store(self.root,self.base/'private')
        for fill in (True,False):
            rid=uuid.uuid4().hex
            key,body,_=scope(self.root,fill=fill)
            store.create(rid,key,body)
            store.transition(rid,'running')
            folder=self.root/'logs'/'runs'/rid
            folder.mkdir(parents=True,exist_ok=True)
            req=dict(command='fill_pause',run_id=rid,paused=True)
            if fill:
                self.assertTrue(handle(store,req)['paused'])
                self.assertFalse(handle(store,req|dict(paused=False))['paused'])
            else:
                with self.assertRaises(CoreError):handle(store,req)
            store.transition(rid,'partial')
            with self.assertRaises(CoreError):handle(store,req)

    def test_incremental_auto_recovers_local_ready_regular_image_and_throttles_corrupt(self):
        from retry_schedule import RetrySchedule
        from adapter import Result
        from full_media import IMAGE_QUALITIES
        import hashlib
        tiers_map={10:{'original':False,'mid':False,'thumb':True},11:{'original':False,'mid':True,'thumb':True}}
        adapter=SimpleNamespace(
            account='a',
            db=SimpleNamespace(get_message_row=lambda chat,i,**kw:dict(shard='s',local_id=i,sort_seq=i,local_type=3,sender_username='sender',create_time=1767225600+i)),
            media=SimpleNamespace(image_status=lambda chat,lid,verify=False,shard=None:{'tiers':tiers_map[lid]}),
        )
        m10,m11=self.msg(10),self.msg(11)
        page=Page((m10,m11),'SHORT_PAGE')
        calls=[]
        def extract(m,stage):
            calls.append(m.local_id)
            if m.local_id==10 and tiers_map[10]['original']:
                p=stage/'ok.png'
                p.write_bytes(self.file.read_bytes())
                return Result('local_media_verified',IMAGE_QUALITIES['original'],str(p),hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_size,original_name='ok.png')
            return pending('MEDIA_NOT_AVAILABLE')
        # Run 1 (now=100): both fail MEDIA_NOT_AVAILABLE
        execute_scan(self.c,self.rule,adapter,page,extract,upgrade=False,schedule=RetrySchedule(self.c,now=100),collection_mode='incremental')
        self.assertEqual(calls,[10,11])
        # Run 2 (now=110): m10 still not on disk (skipped); m11 has mid=True so tries once and fails -> -local-failed
        calls.clear()
        execute_scan(self.c,self.rule,adapter,page,extract,upgrade=False,schedule=RetrySchedule(self.c,now=110),collection_mode='incremental')
        self.assertEqual(calls,[11])
        # Run 3 (now=120): m10 downloaded locally -> bypasses stale 1h no-file cooldown and archives; m11 throttled by -local-failed
        tiers_map[10]['original']=True
        calls.clear()
        r3=execute_scan(self.c,self.rule,adapter,page,extract,upgrade=False,schedule=RetrySchedule(self.c,now=120),collection_mode='incremental')
        self.assertEqual(calls,[10])
        self.assertEqual(r3['counts'],{'archived':1})
        self.assertEqual(r3['deferred'],{'pending':1})
        # Run 4 (now=3720): after 1 hour m11 may retry again
        calls.clear()
        execute_scan(self.c,self.rule,adapter,page,extract,upgrade=False,schedule=RetrySchedule(self.c,now=3720),collection_mode='incremental')
        self.assertEqual(calls,[11])
