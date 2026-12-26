import sys,tempfile,unittest,copy,io,json
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import foundation as f, product_bridge as b, closure_cli as cli
from product_plan import validate_plan
from rule_store import RuleStore
from full_media import FullMediaCollector,MediaPolicy
from collection_core import CoreError

class ProfileCacheTests(unittest.TestCase):
    def test_four_profiles_and_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            (root/'work').mkdir()
            rows=[dict(account=str(i),wxid='id'+str(i)) for i in range(4)]
            self.assertTrue(all('cached_name' not in r for r in b.inventory_profiles(root,rows)))
            names=['甲','','乙','甲']
            for row,name in zip(rows,names):
                self.assertTrue(b.remember_profile(root,row,name))
            def restart():
                return b.inventory_profiles(root,copy.deepcopy(rows))
            self.assertEqual([r['cached_name'] for r in restart()],names)
            self.assertTrue(b.remember_profile(root,rows[0],''))
            self.assertEqual(restart()[0]['cached_name'],'甲')
            self.assertTrue(b.remember_profile(root,rows[1],'新昵称'))
            self.assertEqual(restart()[1]['cached_name'],'新昵称')
            self.assertNotIn('cached_name',b.inventory_profiles(root,[dict(account='0',wxid='other')])[0])
            (root/'work/account-names.previous.sqlite3').replace(root/'work/account-names.sqlite3')
            self.assertEqual([r['cached_name'] for r in restart()],names)

    def test_profile_cache_requires_consent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'runtime'
            RuleStore(root)
            for cmd in ('accounts','account_profile'):
                with self.assertRaisesRegex(CoreError,'APPROVAL'):
                    b.dispatch(root,dict(command=cmd,profiles=True,cache=True,automatic=True),child=True)
            self.assertFalse((root/'work/account-names.sqlite3').exists())

class ProductTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)/'runtime';self.store=RuleStore(self.root)
        self.rule=self.store.create(dict(account='a',chat='g@chatroom',display_name='test',destination=r'D:\Archive\Test'))
        self.pilot=self.root/'work/configured-pilot'
        self.req={'approved':True,'rules':[{'rule_id':self.rule.rule_id,'revision':1,'destination':self.rule.destination,'copy':True,'media_policy':{'image':'original_only','video':'confirmed_high_only'}}],'max_pages':20,'upgrade':True,'force':False}
    def command(self,command,**kw):return b.dispatch(self.root,dict(command=command,**kw))
    def test_library_presence_distinguishes_offline(self):
        folder=self.root/'work'/'sample'
        folder.mkdir(parents=True)
        path=folder/'example.txt'
        self.assertEqual(b.library_presence([folder],path),'missing')
        self.assertEqual(b.library_presence([folder/'offline'],folder/'offline'/'a'),'unavailable')
        path.write_text('ok')
        self.assertEqual(b.library_presence([folder],path),'present')
        self.assertEqual(b.library_presence([folder],self.root/'outside'),'unavailable')

    def test_plan_valid(self):
        selected,approved,pages,upgrade,force=validate_plan(self.store,self.req);self.assertEqual(selected,[self.rule]);self.assertEqual(approved,{self.rule.rule_id});self.assertEqual(pages,20);self.assertTrue(upgrade);self.assertFalse(force)
    def test_plan_no_approval(self):
        self.req['approved']=False
        with self.assertRaisesRegex(CoreError,'APPROVAL'):validate_plan(self.store,self.req)
    def test_plan_no_copy(self):
        self.req['rules'][0]['copy']=False;self.assertEqual(validate_plan(self.store,self.req)[1],set())
    def test_plan_revision(self):
        self.store.edit(self.rule.rule_id,1,{'enabled':False})
        with self.assertRaisesRegex(CoreError,'REVISION'):validate_plan(self.store,self.req)
    def test_plan_destination(self):
        self.req['rules'][0]['destination']=r'D:\Other'
        with self.assertRaisesRegex(CoreError,'REVISION'):validate_plan(self.store,self.req)
    def test_plan_duplicate(self):
        self.req['rules']*=2
        with self.assertRaisesRegex(CoreError,'REVISION'):validate_plan(self.store,self.req)
    def test_plan_budget(self):
        self.req['max_pages']=201
        with self.assertRaisesRegex(CoreError,'INVALID_SCAN_PLAN'):validate_plan(self.store,self.req)
    def test_plan_policy_change(self):
        c=FullMediaCollector(self.pilot,self.rule,'wx');c.save_policy(MediaPolicy('local_high','prefer_high'));c.close()
        with self.assertRaisesRegex(CoreError,'MEDIA_POLICY_CHANGED'):validate_plan(self.store,self.req)
        self.req['rules'][0]['media_policy']={'image':'local_high','video':'prefer_high'};self.assertEqual(validate_plan(self.store,self.req)[0],[self.rule])
    def test_list_uses_existing_policy(self):
        c=FullMediaCollector(self.pilot,self.rule,'wx');c.save_policy(MediaPolicy('local_high','prefer_high'));c.close();r=self.command('list')[0];self.assertEqual(r['media_policy'],{'image':'local_high','video':'prefer_high'});self.assertEqual(r['rule_id'],self.rule.rule_id)
    def test_toggle(self):
        r=self.command('toggle',rule_id=self.rule.rule_id,revision=1,enabled=False);self.assertFalse(r['enabled']);self.assertEqual(r['revision'],2)
    def test_stale_toggle(self):
        with self.assertRaisesRegex(CoreError,'REVISION'):self.command('toggle',rule_id=self.rule.rule_id,revision=0,enabled=False)
    def test_delete_requires_approval(self):
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.command('delete',rule_id=self.rule.rule_id,revision=1)
    def test_delete_no_files_removed(self):
        c=FullMediaCollector(self.pilot,self.rule,'wx');c.close();p=self.pilot/'archive'/'sentinel';p.write_text('keep');self.command('delete',rule_id=self.rule.rule_id,revision=1,approved=True);self.assertTrue(p.exists());self.assertEqual(self.command('list'),[])
    def test_live_requires_approval(self):
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.command('accounts')
    def test_child_local_not_permitted(self):
        with self.assertRaisesRegex(CoreError,'INVALID_CHILD'):b.dispatch(self.root,{'command':'delete'},True)
    def test_report_separate(self):
        old=self.root/'logs'/cli.FILENAME;old.write_text('old')
        with patch.object(sys,'argv',['closure','--child','--root',str(self.root),'--plan-stdin']),patch.object(sys,'stdin',io.StringIO(json.dumps(self.req))),patch.object(cli,'child',side_effect=f.Blocked('TEST')):self.assertEqual(cli.main(),2)
        d=f.load(self.root/'logs'/cli.PRODUCT_FILENAME);self.assertEqual(d['batch'],'S4_PRODUCT_COLLECTION');self.assertEqual(d['production_gate'],'BLOCKED');self.assertFalse(d['cursor_committed']);self.assertEqual(old.read_text(),'old')
    def test_upstream_check_mock(self):
        from unittest.mock import MagicMock
        resp=MagicMock();resp.__enter__.return_value.read.return_value=b'{"info":{"version":"9.9.9"}}'
        with patch.object(b.urllib.request,'build_opener') as o:
            o.return_value.open.return_value=resp;d=self.command('upstream_status')
        self.assertTrue(d['different']);self.assertFalse(d['activation_allowed'])
