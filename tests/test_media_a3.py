import sys, pathlib, tempfile, unittest, hashlib, json
from unittest.mock import patch
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from adapter import Adapter, Message, AdapterError, Result
from test_adapter import DB, Media, row
from live_validation import validate_samples, keep_sample
import foundation as f

class A3Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name);self.stage=self.root/'stage';self.stage.mkdir()
        self.db=DB();self.media=Media();self.a=Adapter('a',self.db,self.media)
        self.h=hashlib.sha256(self.media.value).hexdigest();self.e={}
    def m(self,kind='图片'):
        r=row(kind=kind);self.db.rows=[r];return Message.parse('a','g@chatroom',r)
    def mid(self): self.media.state={'available':False,'reason':'mid_only','tiers':{'mid':123,'thumb':5}}
    def extract(self,kind='图片',h=None,**kw):return self.a.extract_sample(self.m(kind),self.stage,h or self.h,evidence=self.e,**kw)
    def test_mid_exact_reference(self):
        self.mid();r=self.extract(reference_mid=True);self.assertEqual(r.quality,'original_reference_verified_from_mid');self.assertEqual(r.status,'sample_verified');self.assertEqual(self.e['attempted_image_tier'],'mid')
    def test_mid_mismatch_is_not_original(self):
        self.mid();r=self.extract(h='0'*64,reference_mid=True);self.assertEqual(r.status,'failed');self.assertFalse(self.e['reference_sha256_match']);self.assertEqual(r.quality,'unknown')
    def test_strict_default_unchanged(self):
        self.mid();self.assertEqual(self.extract().reason,'ORIGINAL_NOT_CONFIRMED');self.assertNotIn(('tier','mid'),self.media.calls)
    def test_mid_requires_reference(self):
        self.mid();self.assertRaises(AdapterError,self.a.extract_sample,self.m(),self.stage,None,evidence=self.e,reference_mid=True)
    def test_thumb_not_used(self):
        self.media.state={'available':False,'reason':'only_thumbnail','tiers':{'thumb':42}};self.assertEqual(self.extract(reference_mid=True).status,'quality_insufficient');self.assertEqual(self.e['image_tiers_bytes'],{'thumb':42})
    def test_video_mismatch_keeps_size(self):
        self.media.value=b'\x00\x00\x00\x18ftypmp42';r=self.extract('视频',h='0'*64);self.assertEqual(r.size_bytes,len(self.media.value));self.assertEqual(self.e['extracted_format'],'mp4_family');self.assertFalse(self.e['reference_sha256_match']);self.assertNotIn('path',r.public());self.assertNotIn('sha256',r.public())
    def test_file_matches_message_not_reference(self):
        md5=hashlib.md5(self.media.value).hexdigest();self.media._file_info=lambda raw:('private.zip',len(self.media.value),md5)
        r=self.extract('文件',h='0'*64,reference_md5='0'*32);self.assertEqual(r.reason,'REFERENCE_HASH_MISMATCH');self.assertTrue(self.e['extracted_matches_message_md5']);self.assertFalse(self.e['reference_matches_message_md5']);self.assertNotIn('private',json.dumps(self.e));self.assertNotIn(md5,json.dumps(self.e))
    def test_file_metadata_conflict(self):
        self.media._file_info=lambda raw:('private.zip',len(self.media.value),'0'*32);r=self.extract('文件');self.assertEqual(r.reason,'MESSAGE_METADATA_MISMATCH')
    def test_local_label_only(self):
        m=self.m('文件');self.media._file_info=lambda raw:('private.zip',10,None);self.assertIn('private.zip',self.a.sample_label(m))
    def test_keep_no_overwrite(self):
        p=self.stage/'source.zip';p.write_bytes(b'fixture');h=f.sha(p);r=Result('failed',path=str(p),sha256=h)
        (self.root/'work').mkdir();a=keep_sample(self.root,'file',r);b=keep_sample(self.root,'file',r);self.assertNotEqual(a,b);self.assertEqual(a.read_bytes(),b.read_bytes())
    def test_keep_detects_changed_bytes(self):
        p=self.stage/'source.zip';p.write_bytes(b'fixture');(self.root/'work').mkdir();r=Result('failed',path=str(p),sha256='0'*64);self.assertRaises(f.Blocked,keep_sample,self.root,'file',r);self.assertFalse(any((self.root/'work/validation-results').iterdir()))
    def test_end_to_end_report_redaction(self):
        (self.root/'work/staging').mkdir(parents=True);ref=self.root/'private-reference.zip';ref.write_bytes(b'wrong');self.m('文件');self.media._file_info=lambda raw:('private-name.zip',len(self.media.value),hashlib.md5(self.media.value).hexdigest());answers=iter(['1',str(ref),'KEEP'])
        report=validate_samples(self.a,'g@chatroom',self.root,lambda _:next(answers),lambda _:None);e=report['samples']['file']['evidence'];self.assertTrue(e['local_comparison_saved']);self.assertEqual(e['reference_size_bytes'],5);self.assertNotIn('private',json.dumps(report));self.assertFalse(report['all_three_reference_verified']);self.assertFalse(report['cursor_committed'])
