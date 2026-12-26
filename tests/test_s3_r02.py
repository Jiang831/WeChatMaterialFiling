import sys, pathlib, tempfile, unittest, hashlib, threading, json
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from rule_store import RuleStore,GroupRule,CoreError
from collection_runner import execute_fixture
from collection_core import FixtureCollector,Rule
from adapter import Message,Result,Page
from live_validation import validate_samples,pick
import foundation as f

class RuleTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.store=RuleStore(pathlib.Path(self.tmp.name)/'root')
        self.values=dict(account='a',chat='g@chatroom',display_name='group',destination=r'D:\media\group')
    def test_create(self):
        r=self.store.create(self.values);self.assertEqual(self.store.list(),[r]);self.assertEqual(r.revision,1)
    def test_edit(self):
        r=self.store.create(self.values);n=self.store.edit(r.rule_id,1,{'enabled':False,'display_name':'new'});self.assertEqual(n.revision,2);self.assertFalse(n.enabled)
    def test_stale(self):
        r=self.store.create(self.values);self.store.edit(r.rule_id,1,{'enabled':False});self.assertRaisesRegex(CoreError,'REVISION_CONFLICT',self.store.edit,r.rule_id,1,{'enabled':True})
    def test_identity(self):
        r=self.store.create(self.values);self.assertRaises(CoreError,self.store.edit,r.rule_id,1,{'chat':'other@chatroom'})
    def test_delete(self):
        r=self.store.create(self.values);n=self.store.delete(r.rule_id,1);self.assertTrue(n.deleted);self.assertFalse(n.enabled);self.assertEqual(self.store.list(),[]);self.assertEqual(self.store.list(True),[n])
    def test_revision_history(self):
        r=self.store.create(self.values);self.store.delete(r.rule_id,1)
        with f.database(self.store.root) as c:self.assertEqual(c.execute('select count(*) from group_rule_history').fetchone()[0],2)
    def test_invalid_date(self):self.assertRaises(CoreError,self.store.create,dict(self.values,start_date='2026-12-01',end_date='2026-11-01'))
    def test_unc(self):self.assertEqual(self.store.create(dict(self.values,destination=r'\\NAS\share\media')).destination,r'\\NAS\share\media')
    def test_relative(self):self.assertRaises(CoreError,self.store.create,dict(self.values,destination='relative'))
    def test_ads(self):self.assertRaises(CoreError,self.store.create,dict(self.values,destination=r'D:\media:ads'))
    def test_traversal(self):self.assertRaises(CoreError,self.store.create,dict(self.values,destination=r'D:\media\..\test'))
    def test_duplicate_types(self):self.assertRaises(CoreError,self.store.create,dict(self.values,kinds=['file','file']))
    def test_restart(self):
        r=self.store.create(self.values);self.assertEqual(RuleStore(self.store.root).list(),[r])
    def test_does_not_create_destination(self):
        r=self.store.create(self.values); self.assertFalse((self.store.root/r.destination).exists())

class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.c=FixtureCollector(pathlib.Path(self.tmp.name)/'fixture');self.addCleanup(self.c.close)
        self.r=Rule('r','a','g@chatroom');self.ms=[Message('a','g@chatroom','s',i,i,'image',None) for i in range(1,4)]
        p=self.c.root/'staging'/'f.jpg';p.write_bytes(b'test');self.ok=Result('sample_verified','original_verified',str(p),hashlib.sha256(b'test').hexdigest(),4)
    def test_closed_loop(self):
        x=execute_fixture(self.c,self.r,self.ms,lambda m:self.ok);self.assertEqual(x['counts'],{'archived':1,'duplicate':2});self.assertFalse(x['cursor_committed'])
        y=execute_fixture(self.c,self.r,self.ms,lambda m:self.ok);self.assertEqual(y['counts'],{'already_archived':3})
    def test_cancel_resume(self):
        event=threading.Event(); x=execute_fixture(self.c,self.r,self.ms,lambda m:self.ok,event,lambda p:event.set());self.assertEqual(x['status'],'CANCELLED');self.assertEqual(x['processed'],1)
        y=execute_fixture(self.c,self.r,self.ms,lambda m:self.ok);self.assertEqual(y['counts']['already_archived'],1)
    def test_pending_retry(self):
        x=execute_fixture(self.c,self.r,self.ms,lambda m:Result('pending'));self.assertEqual(x['status'],'COMPLETED_WITH_PENDING');self.assertEqual(x['counts']['pending'],3)
        y=execute_fixture(self.c,self.r,self.ms,lambda m:self.ok);self.assertEqual(y['status'],'COMPLETED')
    def test_duplicate_batch(self):self.assertRaises(CoreError,execute_fixture,self.c,self.r,[self.ms[0]]*2,lambda m:self.ok)
    def test_wrong_group(self):self.assertRaises(CoreError,execute_fixture,self.c,self.r,[Message('a','x@chatroom','s',1,1,'image',None)],lambda m:self.ok)
    def test_disabled_no_extract(self):self.assertEqual(execute_fixture(self.c,Rule('r','a','g@chatroom',False),self.ms,lambda m:self.fail('called'))['counts'],{'skipped':3})

class SampleTests(unittest.TestCase):
    def test_report_redacted(self):
        with tempfile.TemporaryDirectory() as t:
            root=pathlib.Path(t);(root/'work/staging').mkdir(parents=True);ref=root/'private.jpg';ref.write_bytes(b'abc')
            class Fake:
                def history_sample(self,*a,**kw):return Page((Message('private-account','private-chat','private-shard',1,1,'image',None),),'SHORT_PAGE','BOUNDED_RECHECK_NOT_SNAPSHOT')
                def sample_label(self,m): return "private label"
                def extract_sample(self,m,stage,h,policy,**kwargs):
                    if h!=hashlib.sha256(b'abc').hexdigest():raise AssertionError()
                    return Result('sample_verified','original_verified',str(ref),h,3)
            answers=iter(['1',str(ref)]);r=validate_samples(Fake(),'private-chat',root,lambda _:next(answers),lambda _:None);self.assertFalse(r['all_three_reference_verified']);self.assertEqual(r['samples']['image']['status'],'sample_verified');self.assertNotIn('private',json.dumps(r));self.assertFalse(r['cursor_committed'])
    def test_invalid_selection(self):self.assertRaises(f.Blocked,pick,[1],str,'?',lambda _: '2',lambda _:None)
    def test_cancel_selection(self):self.assertRaisesRegex(f.Blocked,'USER_CANCELLED',pick,[1],str,'?',lambda _: '',lambda _:None)

class FilesystemTests(unittest.TestCase):
    def test_probe_local(self):
        from filesystem_probe import probe
        with tempfile.TemporaryDirectory() as t:
            p=pathlib.Path(t);(p/'existing.txt').write_text('untouched')
            r=probe(p);self.assertEqual(r['status'],'SUPPORTED_SAMPLE');self.assertEqual([x.name for x in p.iterdir()],['existing.txt'])
    def test_unsupported_hardlink(self):
        from filesystem_probe import probe
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as t,patch('filesystem_probe.os.link',side_effect=OSError('unsupported')):
            r=probe(pathlib.Path(t));self.assertEqual(r['status'],'PUBLICATION_UNSUPPORTED');self.assertTrue(r['cleanup'])
    def test_invalid(self):
        from filesystem_probe import probe
        self.assertEqual(probe(pathlib.Path('relative'))['status'],'INVALID_DIRECTORY')
