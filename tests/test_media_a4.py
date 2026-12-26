import pathlib, tempfile, hashlib, unittest, json
import test_media_a3
from adapter import Result
from live_validation import verify_wechat_video

class PartialOriginalTests(unittest.TestCase):
    def setUp(self):
        self.fixture=test_media_a3.A3Tests(); self.fixture.setUp(); self.addCleanup(self.fixture.doCleanups)
        self.fixture.media.state={'available':False,'reason':'original_partial','tiers':{'original':10963245,'mid':61274,'thumb':5740}}
    def test_partial_original_exact(self):
        t=self.fixture; r=t.extract(reference_mid=True)
        self.assertEqual(r.status,'sample_verified'); self.assertEqual(r.quality,'original_reference_verified_from_partial'); self.assertEqual(t.e['attempted_image_tier'],'original'); self.assertNotIn(('tier','mid'),t.media.calls)
    def test_partial_original_mismatch_not_success(self):
        t=self.fixture; r=t.extract(h='0'*64,reference_mid=True)
        self.assertEqual(r.reason,'REFERENCE_HASH_MISMATCH'); self.assertEqual(r.quality,'unknown');self.assertTrue(t.e['original_partial_probe'])
    def test_partial_without_reference_probe_remains_blocked(self):
        t=self.fixture; self.assertEqual(t.extract().reason,'ORIGINAL_NOT_CONFIRMED');self.assertNotIn(('tier','original'),t.media.calls)
    def test_partial_unavailable_no_fallback(self):
        t=self.fixture;t.media.download_image=lambda *a,**k:None;self.assertEqual(t.extract(reference_mid=True).reason,'MEDIA_NOT_AVAILABLE')
    def test_partial_thumbnail_never_selected(self):
        t=self.fixture;t.media.state={'available':False,'reason':'original_partial','tiers':{'thumb':12}};self.assertEqual(t.extract(reference_mid=True).reason,'ORIGINAL_NOT_CONFIRMED')

class VideoCopyTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);p=pathlib.Path(temp.name)
        self.a=p/'source.mp4';self.b=p/'copy.mp4';self.c=p/'extracted.mp4';self.a.write_bytes(b'original');self.b.write_bytes(b'wechat');self.c.write_bytes(b'wechat')
        self.r=Result('failed',path=str(self.c),sha256=hashlib.sha256(b'wechat').hexdigest(),size_bytes=6,retryable=True,reason='REFERENCE_HASH_MISMATCH');self.e={'extracted_format':'mp4_family','reference_sha256_match':False}
    def compare(self,p=None,yes=True):return verify_wechat_video(self.r,self.a,p or self.b,self.e,yes)
    def test_independent_wechat_copy_match(self):
        r=self.compare();self.assertEqual(r.status,'wechat_copy_verified');self.assertFalse(self.e['reference_sha256_match']);self.assertTrue(self.e['wechat_copy_sha256_match']);self.assertNotIn('path',r.public());self.assertNotIn('sha256',r.public());self.assertNotIn('copy.mp4',json.dumps(self.e))
    def test_wrong_copy(self): self.b.write_bytes(b'other');self.assertEqual(self.compare().status,'failed')
    def test_same_original(self):self.assertEqual(self.compare(self.a).status,'failed')
    def test_same_extracted(self):self.assertEqual(self.compare(self.c).status,'failed')
    def test_no_confirmation(self):self.assertEqual(self.compare(yes=False).status,'failed')
    def test_changed_extracted(self):self.c.write_bytes(b'changed');self.assertEqual(self.compare().status,'failed')
    def test_bad_format(self):self.e['extracted_format']='other';self.assertEqual(self.compare().status,'failed')
    def test_missing_copy(self):self.b.unlink();self.assertEqual(self.compare().status,'failed')

class VideoWorkflowTests(unittest.TestCase):
    def test_live_video_second_reference(self):
        from live_validation import validate_samples
        from test_adapter import DB,Media,row
        from adapter import Adapter
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); (root/'work/staging').mkdir(parents=True)
            db=DB(); db.rows=[row(kind='视频')]; media=Media(); media.value=b'\x00\x00\x00\x18ftypmp42'+b'wechat'
            reference=root/'private-original.mp4'; reference.write_bytes(b'original')
            independent=root/'private-wechat.mp4'; independent.write_bytes(media.value)
            answers=iter(['1',str(reference),str(independent),'YES'])
            report=validate_samples(Adapter('a',db,media),'g@chatroom',root,lambda _:next(answers),lambda _:None)
            self.assertTrue(report['wechat_media_sample_verified']['video']); self.assertFalse(report['all_three_reference_verified']); self.assertFalse(report['cursor_committed']); self.assertNotIn('private',json.dumps(report))
    def test_no_reuse_of_work_evidence(self):
        from live_validation import validate_samples
        from test_adapter import DB,Media,row
        from adapter import Adapter
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp); (root/'work/staging').mkdir(parents=True)
            db=DB(); db.rows=[row(kind='视频')]; media=Media(); media.value=b'\x00\x00\x00\x18ftypmp42'
            reference=root/'original.mp4'; reference.write_bytes(b'original')
            independent=root/'work/old-extract.mp4'; independent.write_bytes(media.value)
            answers=iter(['1',str(reference),str(independent),''])
            report=validate_samples(Adapter('a',db,media),'g@chatroom',root,lambda _:next(answers),lambda _:None)
            self.assertEqual(report['samples']['video']['evidence']['wechat_copy_check'],'REFERENCE_NOT_INDEPENDENT'); self.assertFalse(report['wechat_media_sample_verified']['video'])
