import sys,tempfile,unittest,hashlib,json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from threading import Event
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message,Page,Result
from collection_pilot import PilotCollector,make_rule,execute,attachment,pending
from collection_core import CoreError,FixtureCollector
import foundation as f
import pilot_cli

class PilotTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)/'pilot';self.c=PilotCollector(self.root);self.addCleanup(self.c.close)
        self.rule=make_rule('private-a','private-g@chatroom','private group',r'C:\WMF\pilot')
        self.file=Message(self.rule.account,self.rule.chat,'private-shard',1,1,'file_candidate',None)
        self.image=Message(self.rule.account,self.rule.chat,'private-shard',2,2,'image',None)
        self.video=Message(self.rule.account,self.rule.chat,'private-shard',3,3,'video',None)
        self.data=b'known payload';self.calls=0
        self.raw=dict(shard=self.file.shard,local_id=1,sort_seq=1,local_type=(6<<32)|49)
        self.info=('private.zip',len(self.data),hashlib.md5(self.data,usedforsecurity=False).hexdigest())
        self.adapter=SimpleNamespace(account=self.rule.account,db=SimpleNamespace(get_message_row=lambda *a,**k:self.raw),media=SimpleNamespace(_file_info=lambda row:self.info,download_file=self.download))
    def download(self,*a,**kw):
        self.calls+=1;p=Path(kw['save_dir'])/'private.zip';p.write_bytes(self.data);return str(p)
    def extract(self,m,stage):return attachment(self.adapter,m,stage)
    def runpage(self,*msgs,**kw):return execute(self.c,self.rule,Page(msgs,'SHORT_PAGE'),self.extract,**kw)
    def test_reader_past_default_timeout_does_not_repeat_extraction(self):
        import sqlite3,threading
        from contextlib import closing
        with closing(sqlite3.connect(self.root/self.c.db_name,check_same_thread=False)) as reader:
            def hold(*args):
                reader.execute('BEGIN')
                reader.execute('SELECT count(*) FROM pilot_runs').fetchone()
                timer=threading.Timer(6.5,reader.rollback)
                timer.start()
                self.addCleanup(timer.join)
            report=self.runpage(self.file,item_progress=lambda stage,*args:hold() if stage=='verify' else None)
            self.assertEqual(report['counts'],{'archived':1})
            self.assertEqual(self.calls,1)
    def test_sql_error_closes_run_without_replaying_committed_file(self):
        import sqlite3
        def fail(*args):
            self.c.db.execute('SELECT * FROM private_unavailable_table')
        with self.assertRaises(sqlite3.OperationalError):
            self.runpage(self.file,progress=fail)
        status,finished,body=self.c.db.execute('SELECT status,finished,summary FROM pilot_runs').fetchone()
        self.assertEqual(status,'ERROR')
        self.assertTrue(finished)
        self.assertNotIn('private',body)
        info=json.loads(body)
        self.assertEqual(info['sqlite_errorcode'],sqlite3.SQLITE_ERROR)
        self.assertFalse(info['cursor_committed'])
        self.assertEqual(self.runpage(self.file)['counts'],{'already_archived':1})
        self.assertEqual(self.calls,1)
    def test_summary_failure_does_not_leave_running_batch(self):
        with patch.object(self.c,'rule_summary',side_effect=RuntimeError('private')):
            with self.assertRaises(RuntimeError):self.runpage(self.image)
        self.assertEqual(self.c.db.execute("SELECT count(*) FROM pilot_runs WHERE status='ERROR' AND finished IS NOT NULL").fetchone()[0],1)
    def test_mixed_and_replay(self):
        a=self.runpage(self.file,self.image,self.video);self.assertEqual(a['counts'],{'archived':1,'pending':2});self.assertEqual(a['status'],'PARTIAL');self.assertFalse(a['cursor_committed']);self.assertEqual(a['state']['pending_reasons'],{'IMAGE_ORIGINAL_UNCONFIRMED':1,'VIDEO_HIGH_QUALITY_UNCONFIRMED':1})
        b=self.runpage(self.file,self.image,self.video);self.assertEqual(b['counts'],{'already_archived':1,'pending':2});self.assertEqual(self.calls,1);self.assertEqual(b['state']['files'],1);self.assertNotIn('private',json.dumps(b));self.assertEqual(self.c.db.execute('select count(*) from pilot_runs').fetchone()[0],2)
    def test_missing_metadata(self):
        self.info=('x.zip',len(self.data),None);a=self.runpage(self.file);self.assertEqual(a['pending_reasons'],{'ATTACHMENT_METADATA_MISSING':1});self.assertEqual(self.calls,0)
    def test_mismatch(self):
        self.info=('x.zip',len(self.data),'0'*32);a=self.runpage(self.file);self.assertEqual(a['pending_reasons'],{'MESSAGE_METADATA_MISMATCH':1});self.assertEqual(a['state']['files'],0)
    def test_missing_then_retry(self):
        self.raw=None;self.assertEqual(self.runpage(self.file)['counts'],{'pending':1});self.raw=dict(shard=self.file.shard,local_id=1,sort_seq=1,local_type=49);self.assertEqual(self.runpage(self.file)['counts'],{'archived':1})
    def test_identity(self):
        self.raw['sort_seq']=99;self.assertEqual(self.runpage(self.file)['pending_reasons'],{'SOURCE_IDENTITY_MISMATCH':1});self.assertEqual(self.calls,0)
    def test_wrong_type(self):
        self.raw['local_type']=3;self.assertEqual(self.runpage(self.file)['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1});self.assertEqual(self.calls,0)
    def test_wrong_group(self):
        with self.assertRaises(CoreError):self.runpage(Message(self.rule.account,'other@chatroom','s',1,1,'file',None))
    def test_no_overwrite_tamper(self):
        self.runpage(self.file);p=next((self.root/'archive').rglob('*.zip'));p.write_bytes(b'changed');r=self.runpage(self.file);self.assertEqual(r['counts'],{'failed':1});self.assertEqual(p.read_bytes(),b'changed');self.assertEqual(self.calls,1)
    def test_cancel(self):
        e=Event();a=self.runpage(self.file,self.image,cancel=e,progress=lambda *a:e.set());self.assertEqual(a['status'],'CANCELLED');self.assertEqual(a['processed'],1)
    def test_separate_marker(self):
        with self.assertRaises(CoreError):FixtureCollector(self.root)
    def test_outside_staging(self):
        p=Path(self.tmp.name)/'outside.zip';p.write_bytes(self.data);self.adapter.media.download_file=lambda *a,**k:str(p);self.assertEqual(self.runpage(self.file)['pending_reasons'],{'UNSAFE_ARTIFACT_PATH':1})
    def test_max_page(self):
        ms=tuple(Message(self.rule.account,self.rule.chat,'s',i,i,'image',None) for i in range(61))
        with self.assertRaisesRegex(CoreError,'PILOT_PAGE_LIMIT'):self.runpage(*ms)
    def test_no_quality_promotion(self):
        a=execute(self.c,self.rule,Page((self.image,),'SHORT_PAGE'),lambda *a:Result('sample_verified','original_verified'));self.assertEqual(a['state']['files'],0);self.assertEqual(a['counts'],{'pending':1})
    def test_durable_restart(self):
        self.runpage(self.file,self.image);c=PilotCollector(self.root)
        try:
            a=execute(c,self.rule,Page((self.file,self.image),'SHORT_PAGE'),self.extract);self.assertEqual(a['counts'],{'already_archived':1,'pending':1});self.assertEqual(self.calls,1)
        finally:c.close()
    def test_content_dedup_distinct_shards(self):
        other=Message(self.rule.account,self.rule.chat,'other-shard',1,2,'file',None)
        def extract(m,stage):
            self.raw=dict(shard=m.shard,local_id=m.local_id,sort_seq=m.sort_seq,local_type=49)
            return self.extract(m,stage)
        r=execute(self.c,self.rule,Page((self.file,other),'SHORT_PAGE'),extract)
        self.assertEqual(r['counts'],{'archived':1,'duplicate':1});self.assertEqual(r['state']['files'],1)
    def test_publish_intent_retry(self):
        from unittest.mock import patch
        old=self.c._item
        def fail(r,m,state,*a,**kw):
            if state=='archived': raise CoreError('SIMULATED_COMMIT_FAILURE')
            return old(r,m,state,*a,**kw)
        with patch.object(self.c,'_item',side_effect=fail):
            first=self.runpage(self.file)
        self.assertEqual(first['counts'],{'failed':1});self.assertEqual(first['state']['pending_reasons'],{'PUBLISH_INTENT':1})
        self.assertEqual(self.runpage(self.file)['counts'],{'recovered':1})
    def test_child_error_report(self):
        root=f.initialize(Path(self.tmp.name)/'root')
        with patch.object(sys,'argv',['pilot','--child','--root',str(root)]),patch.object(pilot_cli,'child',side_effect=f.Blocked('TEST')):
            self.assertEqual(pilot_cli.main(),2)
        a=f.load(root/'logs'/pilot_cli.FILENAME);self.assertEqual(a['reason'],'TEST');self.assertEqual(a['production_gate'],'BLOCKED');self.assertEqual(a['version'],f.VERSION)
