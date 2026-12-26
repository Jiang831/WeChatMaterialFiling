import pathlib, sys, tempfile, unittest, zipfile, hashlib, json
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
import foundation as f
import runtime_manager as m
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.root=pathlib.Path(self.tmp.name); self.folder=self.root/'wheels'; self.folder.mkdir(); self.p=self.root/'ptr';self.p.mkdir()
        self.top=self.wheel('wechatauto_replica','1.3.0.1'); self.entry={'version':'1.3.0.1','filename':self.top.name,'sha256':f.sha(self.top)}
    def tearDown(self): self.tmp.cleanup()
    def wheel(self,name,ver):
        path=self.folder/f'{name}-{ver}-py3-none-any.whl'
        with zipfile.ZipFile(path,'w') as z:z.writestr(f'{name}-{ver}.dist-info/METADATA',f'Name: {name}\nVersion: {ver}\n')
        return path
    def test_complete_lock(self):
        self.wheel('fixture_dep','2.0');lock=m.lock_wheels(self.folder,self.entry);self.assertEqual(len(lock['wheels']),2);self.assertEqual(m.validate_lock(lock,self.folder,self.entry),m.digest(lock))
    def test_tamper(self):
        dep=self.wheel('dep','1');lock=m.lock_wheels(self.folder,self.entry);dep.write_bytes(b'bad');self.assertRaises((f.Blocked,zipfile.BadZipFile),m.validate_lock,lock,self.folder,self.entry)
    def test_direct_url_dependency_blocked(self):
        path=self.folder/'direct-1-py3-none-any.whl'
        with zipfile.ZipFile(path,'w') as z:z.writestr('direct-1.dist-info/METADATA','Name: direct\nVersion: 1\nRequires-Dist: x @ https://example.invalid/x.whl\n')
        self.assertRaises(f.Blocked,m.lock_wheels,self.folder,self.entry)
    def test_wrong_top(self):
        self.entry['sha256']='0'*64;self.assertRaises(f.Blocked,m.lock_wheels,self.folder,self.entry)
    def test_extra_file(self):
        lock=m.lock_wheels(self.folder,self.entry);(self.folder/'note.txt').write_text('x');self.assertRaises(f.Blocked,m.validate_lock,lock,self.folder,self.entry)
    def test_duplicate_package(self):
        self.wheel('dep','1');self.wheel('dep','2');self.assertRaises(f.Blocked,m.lock_wheels,self.folder,self.entry)
    def test_target_mismatch(self):
        lock=m.lock_wheels(self.folder,self.entry,{'system':'Windows'});self.assertRaises(f.Blocked,m.validate_lock,lock,self.folder,self.entry,{'system':'Linux'})
    def test_bootstrap_pip_not_overwritten(self):
        self.wheel('pip','1');self.assertRaises(f.Blocked,m.lock_wheels,self.folder,self.entry)
    def test_select_and_rollback(self):
        a,b='a'*64,'b'*64;check=lambda p,k:{'id':k};m.select(self.p,a,check=check);m.select(self.p,b,check=check);self.assertEqual(m.pointer(self.p),{'active':b,'previous':a});m.select(self.p,rollback=True,check=check);self.assertEqual(m.pointer(self.p),{'active':a,'previous':b})
    def test_selection_failure_preserves_pointer(self):
        a,b='a'*64,'b'*64;m.select(self.p,a,check=lambda p,k:{});before=(self.p/'selection.json').read_bytes()
        def fail(*args):raise f.Blocked('BAD')
        self.assertRaises(f.Blocked,m.select,self.p,b,check=fail);self.assertEqual(before,(self.p/'selection.json').read_bytes())
    def test_no_rollback(self):self.assertRaises(f.Blocked,m.select,self.p,rollback=True)
    def test_path_traversal(self):self.assertRaises(f.Blocked,m.candidate_path,self.p,'../../other')
    def test_pointer_invalid(self):
        f.atomic_json(self.p/'selection.json',{'active':'bad','previous':None});self.assertRaises(f.Blocked,m.pointer,self.p)
    def test_pip_env_isolation(self):
        with patch.dict('os.environ',{'PIP_INDEX_URL':'http://bad','PYTHONPATH':'bad'}):
            e=m.safe_env();self.assertNotIn('PIP_INDEX_URL',e);self.assertNotIn('PYTHONPATH',e)
    def test_platform_gate(self):
        with patch.object(m.os,'name','posix'):self.assertRaises(f.Blocked,m.require_windows)
    def test_ready_missing(self):self.assertRaises(f.Blocked,m.ready,self.p,'a'*64)
    def test_collection_never_enabled(self):self.assertFalse(m.select(self.p,'a'*64,check=lambda p,k:{})['collection_enabled'])
if __name__=='__main__': unittest.main()

class ProviderStatusTests(unittest.TestCase):
    def test_selected_is_not_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp)
            key='c'*64
            self.assertIsNone(m.installed_version(root,key))
            folder=m.candidate_path(root,key)
            py=m.python_at(folder)
            py.parent.mkdir(parents=True)
            py.touch()
            site=folder/'venv'/'Lib'/'site-packages'
            meta=site/'wechatauto_replica-8.0.dist-info'
            meta.mkdir(parents=True)
            (meta/'METADATA').write_text('Name: wechatauto-replica\nVersion: 8.0\n',encoding='utf8')
            self.assertEqual(m.installed_version(root,key),'8.0')
            self.assertIsNone(m.installed_version(root,None))

    def test_unreviewed_provider_is_not_loaded(self):
        with patch.dict(f.PROVIDER,adapter='unknown'):
            self.assertRaises(f.Blocked,m.provider_api)

    def test_no_tool_does_not_invent_version(self):
        with patch('shutil.which',return_value=None):
            self.assertIsNone(f.tool_version('ffprobe'))
