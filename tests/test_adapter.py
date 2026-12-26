import sys, pathlib, tempfile, unittest, hashlib, warnings, logging
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from adapter import Adapter, AdapterError, Message

def row(i=1,q=1,s='a',kind='图片',sender='u'):
    return dict(local_id=i,sort_seq=q,shard=s,type=kind,sender_username=sender,local_type={'图片':3,'视频':43,'文件':49,'文件/链接/卡片':(6<<32)|49}.get(kind,1))
class DB:
    def __init__(self): self.rows=[row(2,2),row()]; self.calls=[]
    def get_self_info(self): return {'username':'a'}
    def get_sessions(self,limit): return [{'username':'a@chatroom','nickname':'同名'},{'username':'b@chatroom','nickname':'同名'},{'username':'filehelper'}]
    def get_messages(self,user,limit,offset): return self.rows[offset:offset+limit]
    def get_new_messages(self,user,since_seq,limit): return sorted([r for r in self.rows if r['sort_seq']>since_seq],key=lambda r:r['sort_seq'])[:limit]
    def get_message_row(self,user,local_id,shard):
        self.calls.append((user,local_id,shard)); return next((r for r in self.rows if r['local_id']==local_id and r['shard']==shard),None)
class Media:
    def __init__(self): self.calls=[]; self.state={'available':True,'reason':'ok'}; self.value=b'known sample'
    def image_status(self,user,local_id,verify,shard): self.calls.append(('status',verify,shard)); return self.state
    def write(self,kind,user,local_id,save_dir,shard):
        self.calls.append((kind,shard)); p=pathlib.Path(save_dir)/'sample.bin';p.write_bytes(self.value);return str(p)
    def download_image(self,user,local_id,save_dir,shard,tier):
        self.calls.append(('tier',tier));return self.write('image',user,local_id,save_dir,shard)
    def download_video(self,*a,**kw): return self.write('video',*a,**kw)
    def download_file(self,*a,**kw): return self.write('file',*a,**kw)
    def download_image_original(self,*a,**kw): raise AssertionError('GUI path forbidden')
class Tests(unittest.TestCase):
    def test_self_profile_native_field(self):
        db=DB()
        db.get_self_info=lambda:{'username':'a','nick_name':' 本人昵称 ','remark':'备注'}
        db.get_nickname=lambda user:self.fail('unexpected fallback')
        adapter=Adapter('local',db)
        self.assertEqual(adapter.account_nickname('a'),'本人昵称')
        with self.assertRaises(AdapterError):adapter.account_nickname('b')
    def test_local_account_nickname(self):
        db=DB();adapter=Adapter('local',db)
        db.get_nickname=lambda user:user
        self.assertEqual(adapter.account_nickname('a'),'')
        db.get_nickname=lambda user:'联系人昵称'
        self.assertEqual(adapter.account_nickname('a'),'联系人昵称')
        db.get_self_info=lambda:{'username':'a','nickname':' 我的昵称 '}
        self.assertEqual(adapter.account_nickname('a'),'我的昵称')
        with self.assertRaises(AdapterError):adapter.account_nickname('another')
    def setUp(self): self.db=DB();self.media=Media();self.a=Adapter('a',self.db,self.media);self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.path=pathlib.Path(self.tmp.name);self.hash=hashlib.sha256(self.media.value).hexdigest()
    def m(self,**kwargs): return Message.parse('a','a@chatroom',row(**kwargs))
    def extract(self,m=None,h='default'): return self.a.extract_sample(m or self.m(),self.path,self.hash if h=='default' else h)
    def test_groups(self):
        g=self.a.groups(); self.assertEqual(len(g['groups']),2);self.assertNotEqual(g['groups'][0]['chat'],g['groups'][1]['chat']);self.assertFalse(g['complete'])
    def test_account(self): self.assertEqual(self.a.self_info()['username'],'a')
    def test_group_missing_identity(self): self.db.get_sessions=lambda **k:[{}];self.assertRaises(AdapterError,self.a.groups)
    def test_no_sender_guess(self): self.assertIsNone(self.m(sender=2).sender)
    def test_shard_collision(self): self.assertNotEqual(self.m().key,self.m(s='b').key)
    def test_account_isolation(self): self.assertNotEqual(self.m().key,Message.parse('b','a@chatroom',row()).key)
    def test_missing_shard(self): self.assertRaises(AdapterError,self.m,s='')
    def test_bool_id(self): self.assertRaises(AdapterError,self.m,i=True)
    def test_history(self): self.assertEqual([m.sort_seq for m in self.a.history('a').messages],[2,1])
    def test_incremental(self): self.assertEqual([m.sort_seq for m in self.a.incremental('a',1).messages],[2])
    def test_no_commit_short(self): self.assertFalse(self.a.history('a').can_commit)
    def test_no_commit_empty(self): self.assertFalse(self.a.incremental('a',9).can_commit)
    def test_no_commit_full(self): self.assertFalse(self.a.history('a',2).can_commit)
    def test_duplicate(self): self.db.rows=[row(),row()];self.assertRaises(AdapterError,self.a.history,'a')
    def test_unordered(self): self.db.rows.reverse();self.assertRaises(AdapterError,self.a.history,'a')
    def test_watermark(self): self.db.get_new_messages=lambda *a,**k:[row()];self.assertRaises(AdapterError,self.a.incremental,'a',1)
    def test_ties(self): self.db.rows=[row(),row(s='b')];p=self.a.history_sample('a',1);self.assertEqual(p.diagnostic,'EQUAL_SEQUENCES');self.assertFalse(p.can_commit)
    def test_cross_overlap(self): self.db.get_messages=lambda *a,**k:[row()];self.assertRaises(AdapterError,self.a.history_sample,'a',1)
    def test_mutation(self):
        calls=iter([[row()],[row(i=2)]]);self.db.get_messages=lambda *a,**k:next(calls);self.assertRaises(AdapterError,self.a.history_sample,'a',2)
    def test_recheck(self): self.assertEqual(len(self.a.history_sample('a',1).messages),2)
    def test_warning(self):
        def fn(*a,**k): warnings.warn('private');return []
        self.db.get_messages=fn;self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING',self.a.history,'a')
    def test_log_warning(self):
        def fn(*a,**k): logging.getLogger('fixture').warning('test');return []
        self.db.get_messages=fn;self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING',self.a.history,'a')
    def test_exception_redacted(self):
        def fn(*a,**k): raise RuntimeError('secret')
        self.db.get_messages=fn;self.assertRaisesRegex(AdapterError,'^UPSTREAM_CALL_FAILED$',self.a.history,'a')
    def test_original(self):
        r=self.extract();self.assertEqual(r.status,'sample_verified');self.assertEqual(r.quality,'original_verified');self.assertIn(('tier','original'),self.media.calls);self.assertIn(('status',True,'a'),self.media.calls)
    def test_preview(self): self.media.state={'available':False,'reason':'only_thumbnail'};self.assertEqual(self.extract().status,'quality_insufficient');self.assertEqual(len(self.media.calls),1)
    def test_no_reference(self): self.assertEqual(self.extract(h=None).reason,'REFERENCE_REQUIRED')
    def test_wrong_hash(self): self.assertEqual(self.extract(h='0'*64).reason,'REFERENCE_HASH_MISMATCH')
    def test_missing_source(self): self.assertEqual(self.extract(self.m(s='z')).reason,'SOURCE_MISSING')
    def test_wrong_shard(self): self.db.get_message_row=lambda *a,**k:row(s='b');self.assertEqual(self.extract().reason,'SOURCE_IDENTITY_MISMATCH');self.assertFalse(self.media.calls)
    def test_video(self): self.db.rows=[row(kind='视频')];self.assertEqual(self.extract(self.m(kind='视频')).status,'sample_verified');self.assertIn(('video','a'),self.media.calls)
    def test_file(self): self.db.rows=[row(kind='文件')];self.assertEqual(self.extract(self.m(kind='文件')).status,'sample_verified');self.assertIn(('file','a'),self.media.calls)
    def test_outside_path(self): self.media.download_image=lambda *a,**k:__file__;self.assertEqual(self.extract().reason,'UNSAFE_ARTIFACT_PATH')
    def test_nonempty_staging(self): (self.path/'x').write_text('x');self.assertRaises(AdapterError,self.extract)
    def test_empty_artifact(self): self.media.value=b'';self.assertEqual(self.extract().reason,'EMPTY_ARTIFACT')
    def test_missing_media(self): self.media.download_image=lambda *a,**k:None;self.assertEqual(self.extract().status,'pending')
    def test_report_redaction(self): r=self.extract().public();self.assertNotIn('path',r);self.assertNotIn('sha256',r)
if __name__=='__main__': unittest.main()
