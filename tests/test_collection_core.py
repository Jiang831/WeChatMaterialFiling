import sys, pathlib, tempfile, unittest, hashlib, sqlite3
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from collection_core import FixtureCollector, Rule, CoreError, safe_name
from adapter import Message, Result
class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)/'fixture';self.c=FixtureCollector(self.root);self.addCleanup(lambda:self.c.close())
        self.r=Rule('r1','account','group@chatroom');self.m=Message('account','group@chatroom','s1',1,1,'image','sender')
        self.p=self.root/'staging'/'image.jpg';self.p.write_bytes(b'synthetic image bytes');self.h=hashlib.sha256(self.p.read_bytes()).hexdigest()
        self.result=Result('sample_verified','original_verified',str(self.p),self.h,self.p.stat().st_size)
    def process(self,r=None,m=None,result=None): return self.c.process(r or self.r,m or self.m,result or self.result)
    def other(self,shard='s2',sender='sender'):return Message('account','group@chatroom',shard,1,2,'image',sender)
    def test_archive(self):
        self.assertEqual(self.process(),'archived'); self.assertEqual(self.c.summary()['files'],1)
        self.assertEqual(next((self.root/'archive').rglob('*.jpg')).read_bytes(),self.p.read_bytes())
    def test_repeat(self):self.process(); self.assertEqual(self.process(),'already_archived')
    def test_shard_content_dedup(self):self.process();self.assertEqual(self.process(m=self.other()),'duplicate');self.assertEqual(self.c.summary()['items'],{'archived':2})
    def test_cross_rule(self):self.process();self.assertEqual(self.process(r=Rule('r2','account','group@chatroom')),'archived');self.assertEqual(self.c.summary()['files'],2)
    def test_pending_retry(self):self.assertEqual(self.process(result=Result('pending')),'pending');self.assertEqual(self.process(),'archived');self.assertEqual(self.c.summary()['items'],{'archived':1})
    def test_pending_no_cursor(self):self.process(result=Result('pending'));self.assertFalse(self.c.summary()['cursor_committed'])
    def test_disabled(self):self.assertEqual(self.process(r=Rule('r1','account','group@chatroom',enabled=False)),'skipped');self.assertEqual(self.c.summary()['files'],0)
    def test_type_filter(self):self.assertEqual(self.process(r=Rule('r1','account','group@chatroom',kinds=('file',))),'skipped')
    def test_group_mismatch(self):self.assertRaises(CoreError,self.process,r=Rule('r1','account','other@chatroom'))
    def test_invalid_rule(self):self.assertRaises(CoreError,self.process,r=Rule('../bad','account','group@chatroom'))
    def test_policy(self):
        mid=Result('sample_verified','mid_reference_verified',str(self.p),self.h,self.p.stat().st_size)
        self.assertEqual(self.process(result=mid),'pending')
        self.assertEqual(self.process(r=Rule('r2','account','group@chatroom',image_policy='local_high'),result=mid),'archived')
    def test_tamper_source(self):self.p.write_bytes(b'wrong');self.assertRaisesRegex(CoreError,'STAGING_MISMATCH',self.process)
    def test_outside_source(self):
        p=pathlib.Path(self.tmp.name)/'outside';p.write_bytes(self.p.read_bytes());r=Result('sample_verified','original_verified',str(p),self.h,p.stat().st_size);self.assertRaises(CoreError,self.process,result=r)
    def test_tamper_archive(self):self.process();next((self.root/'archive').rglob('*.jpg')).write_bytes(b'changed');self.assertRaisesRegex(CoreError,'ARCHIVE_MISSING_OR_CHANGED',self.process)
    def test_no_overwrite(self):
        folder=self.root/'archive'/'r1'/'image';folder.mkdir(parents=True);p=folder/(self.h+'.jpg');p.write_bytes(b'foreign');self.assertRaises(CoreError,self.process);self.assertEqual(p.read_bytes(),b'foreign')
    def test_recover_published(self):
        folder=self.root/'archive'/'r1'/'image';folder.mkdir(parents=True);(folder/(self.h+'.jpg')).write_bytes(self.p.read_bytes());self.assertEqual(self.process(),'recovered')
    def test_publish_failure_retry(self):
        with patch('collection_core.os.link',side_effect=OSError('fixture failure')):self.assertRaises(OSError,self.process)
        self.assertEqual(self.c.summary()['items'],{'pending':1});self.assertEqual(self.process(),'archived')
    def test_rule_changed(self):self.process();self.assertRaisesRegex(CoreError,'RULE_CHANGED',self.process,r=Rule('r1','account','group@chatroom',by_sender=True))
    def test_sender_safety(self):
        self.assertEqual(safe_name('CON'),'_CON');self.assertNotIn('/',safe_name('../../a'))
        self.assertEqual(self.process(r=Rule('r1','account','group@chatroom',by_sender=True),m=self.other(sender='../../a')),'archived')
    def test_persist(self):self.process();self.c.close();self.c=FixtureCollector(self.root);self.assertEqual(self.process(),'already_archived')
    def test_refuse_nonempty_root(self):
        p=pathlib.Path(self.tmp.name)/'old';p.mkdir();(p/'legacy').touch();self.assertRaises(CoreError,FixtureCollector,p)
    def test_sequence_change(self):self.process();self.assertRaises(CoreError,self.process,m=Message('account','group@chatroom','s1',1,8,'image','sender'))
    def test_production_disabled(self):self.assertFalse(self.c.summary()['production_enabled'])
    def test_publish_then_db_failure(self):
        original=self.c._item
        def crash(r,m,state,*a):
            if state=='archived':raise RuntimeError('simulated database failure after publish')
            return original(r,m,state,*a)
        with patch.object(self.c,'_item',side_effect=crash): self.assertRaises(RuntimeError,self.process)
        self.assertEqual(self.c.summary()['items'],{'pending':1}); self.assertEqual(self.c.summary()['files'],0)
        self.assertEqual(self.process(),'recovered');self.assertEqual(self.c.summary()['files'],1)
    def test_adapter_to_archive(self):
        from adapter import Adapter
        from test_adapter import DB,Media,row
        db=DB(); db.rows=[row(s='s1')]; media=Media(); a=Adapter('account',db,media)
        m=a.history('group@chatroom').messages[0];stage=self.root/'staging'/'fresh';stage.mkdir()
        result=a.extract_sample(m,stage,hashlib.sha256(media.value).hexdigest())
        self.assertEqual(self.c.process(self.r,m,result),'archived');self.assertEqual(self.c.process(self.r,m,result),'already_archived')
