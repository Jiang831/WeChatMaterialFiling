import sys,tempfile,unittest,hashlib,json
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message,Page,Result
from configured_pilot import ConfiguredCollector,run_configured,resolve_saved_rule,rule_fingerprint
from collection_core import CoreError
from collection_pilot import pending,PilotCollector
from rule_store import RuleStore
import configured_cli,foundation as f

class ConfiguredTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.base=Path(self.tmp.name);self.root=self.base/'runtime';self.store=RuleStore(self.root)
        self.r=self.store.create(dict(account='private-a',chat='private-g@chatroom',display_name='设计素材群',destination=r'C:\User\Private\Archives',by_sender=True))
        self.path=self.root/'work'/'configured-pilot';self.c=ConfiguredCollector(self.path,self.r,'private-wxid');self.addCleanup(lambda:self.c.close())
        self.m=Message(self.r.account,self.r.chat,'shard',1,1,'file','sender',1767225600)
        self.calls=0
    def extract(self,m,stage,data=b'fixture',name='原始资料.zip'):
        self.calls+=1;p=stage/'technical.zip';p.write_bytes(data)
        return Result('message_metadata_verified','attachment_message_md5_size',str(p),hashlib.sha256(data).hexdigest(),len(data),original_name=name)
    def runpage(self,*msgs,extract=None):return run_configured(self.c,self.r,Page(msgs,'SHORT_PAGE'),extract or self.extract)
    def test_persisted_rule_named_archive_replay(self):
        a=self.runpage(self.m);self.assertEqual(a['counts'],{'archived':1});p=next((self.path/'archive').rglob('*.zip'))
        self.assertIn('设计素材群',str(p));self.assertIn('文件',p.parts);self.assertIn('2026-01-01',p.parts);self.assertIn('原始资料__',p.name);self.assertNotIn('technical',p.name)
        self.c.close();self.r=RuleStore(self.root).list()[0];self.c=ConfiguredCollector(self.path,self.r,'private-wxid');b=self.runpage(self.m)
        self.assertEqual(b['counts'],{'already_archived':1});self.assertEqual(self.calls,1);self.assertEqual(b['state']['files'],1);self.assertFalse(b['cursor_committed']);self.assertNotIn('private',json.dumps(b))
    def test_changed_path_blocks(self):
        with self.assertRaisesRegex(CoreError,'MIGRATION_REQUIRED'):ConfiguredCollector(self.path,replace(self.r,destination=r'D:\Other\Archive',revision=2),'private-wxid')
    def test_changed_account_wxid_blocks(self):
        with self.assertRaisesRegex(CoreError,'MIGRATION_REQUIRED'):ConfiguredCollector(self.path,self.r,'changed')
    def test_disabled_rule_blocks(self):
        with self.assertRaisesRegex(CoreError,'RULE_DISABLED'):ConfiguredCollector(self.path,replace(self.r,enabled=False),'private-wxid')
    def test_revision_only_same_layout(self):
        self.assertEqual(rule_fingerprint(self.r),rule_fingerprint(replace(self.r,revision=9)))
        c=ConfiguredCollector(self.path,replace(self.r,revision=9),'private-wxid');c.close()
    def test_two_same_names_different_content(self):
        other=replace(self.m,local_id=2,sort_seq=2)
        result=self.runpage(self.m,other,extract=lambda m,s:self.extract(m,s,str(m.local_id).encode()))
        self.assertEqual(result['counts'],{'archived':2});self.assertEqual(len(list((self.path/'archive').rglob('*.zip'))),2)
    def test_same_content_different_name(self):
        other=replace(self.m,local_id=2,sort_seq=2)
        result=self.runpage(self.m,other,extract=lambda m,s:self.extract(m,s,name=f'{m.local_id}.zip'))
        self.assertEqual(result['counts'],{'archived':1,'duplicate':1});self.assertEqual(result['state']['files'],1)
    def test_recovery_named_path(self):
        old=self.c._item
        def fail(r,m,state,*a,**kw):
            if state=='archived':raise CoreError('TEST_CRASH')
            return old(r,m,state,*a,**kw)
        with patch.object(self.c,'_item',side_effect=fail):self.assertEqual(self.runpage(self.m)['counts'],{'failed':1})
        self.assertEqual(self.runpage(self.m)['counts'],{'recovered':1});self.assertEqual(len(list((self.path/'archive').rglob('*.zip'))),1)
    def test_unknown_date_and_unsafe_name(self):
        result=self.runpage(replace(self.m,create_time=None),extract=lambda m,s:self.extract(m,s,name=r'..\CON.zip'))
        p=next((self.path/'archive').rglob('*.zip'));self.assertIn('日期未知',p.parts);self.assertTrue(p.name.startswith('_CON__') or p.name.startswith('CON__'));self.assertEqual(result['counts'],{'archived':1})
    def test_mixed_pending(self):
        im=replace(self.m,local_id=2,sort_seq=2,kind='image');vi=replace(self.m,local_id=3,sort_seq=3,kind='video')
        a=self.runpage(self.m,im,vi,extract=lambda m,s:self.extract(m,s) if m.kind=='file' else pending('IMAGE_ORIGINAL_UNCONFIRMED' if m.kind=='image' else 'VIDEO_HIGH_QUALITY_UNCONFIRMED'))
        self.assertEqual(a['counts'],{'archived':1,'pending':2});self.assertEqual(a['state']['files'],1)
    def test_missing_name_never_archives(self):
        a=self.runpage(self.m,extract=lambda m,s:replace(self.extract(m,s),original_name=None));self.assertEqual(a['counts'],{'pending':1})
    def test_saved_account(self):
        self.assertEqual(resolve_saved_rule(self.r,[{'account':self.r.account,'wxid':'x'}])['wxid'],'x')
        with self.assertRaisesRegex(CoreError,'SAVED_ACCOUNT_UNAVAILABLE'):resolve_saved_rule(self.r,[])
    def test_distinct_pilot_root(self):
        with self.assertRaises(CoreError):PilotCollector(self.path)
    def test_name_private_in_public(self):
        r=Result('pending',original_name='private-file');self.assertNotIn('original_name',r.public())
    def test_report_new_name_and_version(self):
        with patch.object(sys,'argv',['configured','--child','--root',str(self.root)]),patch.object(configured_cli,'child',side_effect=f.Blocked('TEST')):
            self.assertEqual(configured_cli.main(),2)
        r=f.load(self.root/'logs'/configured_cli.FILENAME);self.assertEqual(r['version'],f.VERSION);self.assertEqual(r['reason'],'TEST');self.assertFalse(r['cursor_committed'])
