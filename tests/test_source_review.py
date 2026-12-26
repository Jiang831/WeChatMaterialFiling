import pathlib,sys,tempfile,unittest,zipfile,json,hashlib
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from adapter.source_review import export
import foundation as f
class SourceTests(unittest.TestCase):
 def setUp(self):
    t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=pathlib.Path(t.name);self.w=self.root/'sample.whl';self.out=self.root/'source.zip'
 def wheel(self,extra=None):
    with zipfile.ZipFile(self.w,'w') as z:
      z.writestr('wechatauto/db.py','class DB: pass');z.writestr('wechatauto/media.py','class Media: pass');z.writestr('private.txt','not source')
      if extra:z.writestr(extra,'bad')
    return {'version':'fixture','sha256':f.sha(self.w)}
 def test_export(self):
    entry=self.wheel();self.assertEqual(export(self.w,self.out,entry)['python_files'],2)
    with zipfile.ZipFile(self.out) as z:
      self.assertNotIn('private.txt',z.namelist());self.assertFalse(json.loads(z.read('manifest.json'))['semantic_verified'])
 def test_bad_hash(self):
    e=self.wheel();e['sha256']='0'*64;self.assertRaises(f.Blocked,export,self.w,self.out,e);self.assertFalse(self.out.exists())
 def test_traversal(self): self.assertRaises(f.Blocked,export,self.w,self.out,self.wheel('wechatauto/../escape.py'))
