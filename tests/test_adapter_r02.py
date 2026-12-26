import sys,pathlib,unittest,tempfile,hashlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from adapter import Adapter,Message,AdapterError
from test_adapter import DB,Media,row
class Tests(unittest.TestCase):
    def setUp(self):
        self.db=DB();self.media=Media();self.a=Adapter('account',self.db,self.media);self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=pathlib.Path(self.tmp.name);self.h=hashlib.sha256(self.media.value).hexdigest()
    def extract(self,kind='图片',raw_type=None,policy='original_only'):
        r=row(kind=kind)
        m=Message.parse('account','x@chatroom',r)
        if raw_type is not None:r['local_type']=raw_type
        r.pop('type');self.db.rows=[r]
        return self.a.extract_sample(m,self.root,self.h,image_policy=policy)
    def test_account_inventory(self):self.assertEqual(self.a.accounts(lambda:[{'account':'wxid_abcd','wxid':'wxid','path':'private'}]),[{'account':'wxid_abcd','wxid':'wxid'}])
    def test_duplicate_account(self):self.assertRaises(AdapterError,self.a.accounts,lambda:[{'account':'a','wxid':'a'}]*2)
    def test_wrong_account(self):self.assertRaises(AdapterError,self.a.verify_account,'different')
    def test_bind(self):self.a.verify_account('a')
    def test_group_union(self):
        self.db.list_message_chats=lambda:[{'username':'c@chatroom','name':'历史群'}];self.db.get_nickname=lambda u:u
        self.assertEqual(len(self.a.discover_groups()['groups']),3)
    def test_raw_image(self):self.assertEqual(self.extract().status,'sample_verified')
    def test_raw_wrong_type(self):self.assertEqual(self.extract(raw_type=43).reason,'RAW_TYPE_NOT_CONFIRMED');self.assertFalse(self.media.calls)
    def test_file_candidate(self):self.assertEqual(self.extract('文件/链接/卡片').status,'sample_verified')
    def test_link_candidate_rejected(self):self.assertEqual(self.extract('文件/链接/卡片',raw_type=(5<<32)|49).status,'pending');self.assertFalse(self.media.calls)
    def test_mid(self):
        self.media.state={'available':False,'reason':'mid_only','tiers':{'mid':100}}
        self.assertEqual(self.extract(policy='local_high').quality,'mid_reference_verified');self.assertIn(('tier','mid'),self.media.calls)
    def test_thumb(self):
        self.media.state={'available':False,'reason':'only_thumbnail','tiers':{'thumb':100}}
        self.assertEqual(self.extract(policy='all').quality,'thumb_reference_verified')
    def test_no_thumb_local_high(self):
        self.media.state={'available':False,'reason':'only_thumbnail','tiers':{'thumb':100}}
        self.assertEqual(self.extract(policy='local_high').status,'quality_insufficient')
    def test_stderr(self):
        def f(*a,**k):print('private diagnostic',file=sys.stderr);return []
        self.db.get_messages=f;self.assertRaisesRegex(AdapterError,'UPSTREAM_WARNING',self.a.history,'x')
