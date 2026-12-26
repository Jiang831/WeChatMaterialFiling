import sys,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
from datetime import timezone,datetime
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
import foundation as f, live_validation as lv
from adapter import Message,Page
from collection_plan import plan
from collection_core import CoreError
from rule_store import GroupRule
from readiness import summarize

class A7(unittest.TestCase):
    def setUp(self):
        self.r=GroupRule('r','a','g@chatroom','g',r'C:\\test',start_date='2026-11-24',end_date='2026-11-24')
    def msg(self,i,when=None,kind='file',chat='g@chatroom'):
        return Message('a',chat,'s',i,i,kind,None,when)
    def test_plan_dates_and_missing(self):
        t=int(datetime(2026,11,24,tzinfo=timezone.utc).timestamp())
        ms=(self.msg(1,t),self.msg(2,t-1),self.msg(3),self.msg(4,t,'other'))
        selected,r=plan(self.r,Page(ms,'SHORT_PAGE'),zone=timezone.utc)
        self.assertEqual(selected,ms[:1]);self.assertEqual(r['counts'],{'eligible':1,'outside_date_range':1,'date_unknown':1,'skipped':1});self.assertFalse(r['cursor_committed'])
    def test_plan_duplicate(self):
        m=self.msg(1)
        with self.assertRaisesRegex(CoreError,'DUPLICATE'):plan(self.r,Page((m,m),'SHORT_PAGE'),zone=timezone.utc)
    def test_plan_other_chat(self):
        with self.assertRaisesRegex(CoreError,'IDENTITY'):plan(self.r,Page((self.msg(1,chat='x@chatroom'),),'SHORT_PAGE'),zone=timezone.utc)
    def test_video_only_skips_other_kinds(self):
        from types import SimpleNamespace
        a=SimpleNamespace(history_sample=lambda *a,**k:Page((self.msg(1,kind='image'),self.msg(2,kind='file')),'SHORT_PAGE'))
        r=lv.validate_samples(a,'g@chatroom',None,lambda _:self.fail('unexpected prompt'),lambda _:None,video_only=True)
        self.assertEqual(r['samples']['image']['status'],'SKIPPED_VIDEO_ONLY');self.assertEqual(r['samples']['file']['status'],'SKIPPED_VIDEO_ONLY');self.assertEqual(r['samples']['video']['status'],'NO_CANDIDATE')
    def test_new_report_on_child_error(self):
        with tempfile.TemporaryDirectory() as t:
            root=f.initialize(Path(t)/'root'); old=root/'logs/WMF_S2R03_Media_Report.json';old.write_text('old')
            with patch.object(sys,'argv',['live','--child','--root',str(root),'--video-only']),patch.object(lv,'child',side_effect=f.Blocked('TEST')):
                self.assertEqual(lv.main(),2)
            r=f.load(root/'logs/WMF_A7_Video_Report.json'); self.assertEqual(r['batch'],'A7_VIDEO_ONLY');self.assertEqual(r['version'],f.VERSION);self.assertEqual(len(r['run_id']),32);self.assertEqual(old.read_text(),'old')
    def test_stale_parent_report_replaced(self):
        with tempfile.TemporaryDirectory() as t:
            root=f.initialize(Path(t)/'root'); f.atomic_json(root/'logs/WMF_A7_Video_Report.json',{'run_id':'old','version':f.VERSION})
            from contextlib import nullcontext
            with patch.object(sys,'argv',['live','--root',str(root),'--video-only']),patch.object(lv.rm,'require_windows'),patch.object(lv.rm,'mutex',return_value=nullcontext(root)),patch.object(lv.rm,'pointer',return_value={'active':'a'}),patch.object(lv.rm,'ready'),patch.object(lv.rm,'candidate_path',return_value=root),patch.object(lv.rm,'python_at',return_value=Path(sys.executable)),patch('subprocess.call',return_value=2):
                self.assertEqual(lv.main(),2)
            r=f.load(root/'logs/WMF_A7_Video_Report.json');self.assertEqual(r['reason'],'CHILD_REPORT_MISSING_OR_STALE');self.assertNotEqual(r['run_id'],'old')
    def test_readiness_never_enables(self):
        a={'anchor':f.ANCHOR,'batch':'A6_MEDIA_CONTENT_EQUIVALENCE','status':'DIAGNOSTIC_COLLECTED','jpeg_pixels':{'rgb_byte_hash_equal':True},'jpeg_structure':{'metadata_only_difference':True}}
        b={'anchor':f.ANCHOR,'status':'SAMPLE_COLLECTED','upstream':'1.3.0.1','version':'A4'}
        r=summarize(a,b);self.assertTrue(r['image_first_frame_rgb_equal']);self.assertFalse(r['image_byte_exact']);self.assertFalse(r['image_orientation_verified']);self.assertFalse(r['a6_live_candidate_evidence']);self.assertEqual(r['production_gate'],'BLOCKED')
        with self.assertRaisesRegex(ValueError,'ANCHOR'):summarize(a,{})
