import sys,tempfile,unittest,shutil,subprocess
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from media_equivalence import jpeg_layout,jpeg_compare,pixel_compare,rotate,frame_compare,rotation_probe,decode_video,frame

class A6(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)
    def file(self,n,b):p=self.root/n;p.write_bytes(b);return p
    def jpeg(self,app=b'ABCD',scan=b'\x01\x02\xff\x00\x03',tail=b''):
        return b'\xff\xd8\xff\xe1\x00\x06'+app+b'\xff\xda\x00\x02'+scan+b'\xff\xd9'+tail
    def test_metadata(self):
        a=self.file('a.jpg',self.jpeg(tail=b'x'*100));b=self.file('b.jpg',self.jpeg(b'WXYZ',tail=b'x'*100));r=jpeg_compare(a,b);self.assertTrue(r['metadata_only_difference']);self.assertEqual(r['reference_trailing_bytes'],100);self.assertEqual(r['changed_metadata_segments'][0]['marker'],'APP1')
    def test_scan_change(self):
        a=self.file('a.jpg',self.jpeg());b=self.file('b.jpg',self.jpeg(b'WXYZ',scan=b'\x02\x02\xff\x00\x03'));self.assertFalse(jpeg_compare(a,b)['metadata_only_difference'])
    def test_tail_change(self):
        a=self.file('a.jpg',self.jpeg(tail=b'x'));b=self.file('b.jpg',self.jpeg(b'WXYZ',tail=b'y'));self.assertFalse(jpeg_compare(a,b)['metadata_only_difference'])
    def test_missing_eoi(self):
        with self.assertRaisesRegex(ValueError,'NO_EOI'):jpeg_layout(self.jpeg()[:-2])
    def test_bad_bounds(self):
        with self.assertRaisesRegex(ValueError,'SEGMENT_BOUNDS'):jpeg_layout(b'\xff\xd8\xff\xe1\xff\xff')
    def test_identical(self):
        a=self.file('a.jpg',self.jpeg());self.assertFalse(jpeg_compare(a,a)['metadata_only_difference'])
    def test_rotated(self):
        a=bytes((i*7+i//32)%256 for i in range(1024));b=rotate(a,1);r=frame_compare([a,a],[b,b]);self.assertEqual(r['best_extra_rotation_degrees'],270);self.assertEqual(r['mean_normalized_luma_error'],0)
    def test_different(self):
        r=frame_compare([bytes(1024)],[bytes([255])*1024]);self.assertEqual(r['mean_normalized_luma_error'],1)
    def test_missing(self):self.assertEqual(frame_compare([None],[bytes(1024)])['status'],'FRAME_SAMPLE_UNAVAILABLE')
    def test_tools_absent(self):
        self.assertEqual(pixel_compare('a','b')['status'],'FFMPEG_NOT_AVAILABLE');self.assertEqual(rotation_probe('a',None)['status'],'FFPROBE_NOT_AVAILABLE');self.assertEqual(decode_video('a',None),'FFMPEG_NOT_AVAILABLE')
    @unittest.skipUnless(shutil.which('ffmpeg') and shutil.which('ffprobe'),'FFmpeg tools unavailable')
    def test_real_decode(self):
        ff=shutil.which('ffmpeg');fp=shutil.which('ffprobe');a=self.root/'a.jpg';v=self.root/'v.mp4'
        subprocess.run([ff,'-v','error','-f','lavfi','-i','color=red:s=64x48','-frames:v','1','-threads','1',str(a)],check=True,capture_output=True)
        b=self.file('b.jpg',a.read_bytes());self.assertTrue(pixel_compare(a,b,ff)['rgb_byte_hash_equal'])
        subprocess.run([ff,'-v','error','-f','lavfi','-i','testsrc2=size=64x48:rate=5','-t','2','-c:v','mpeg4','-threads','1',str(v)],check=True,capture_output=True)
        self.assertEqual(decode_video(v,ff),'DECODE_COMPLETED');self.assertEqual(rotation_probe(v,fp)['coded_width'],64);self.assertEqual(len(frame(v,1,ff)),1024)

class CandidateTests(unittest.TestCase):
    def test_exact_alternate_and_no_guess(self):
        from types import SimpleNamespace
        from video_candidates import find_verified_candidate
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);base=root/'msg/video/2026-11';base.mkdir(parents=True);stage=root/'stage';stage.mkdir();ref=root/'ref.mp4';data=b'\0\0\0\x18ftyp'+b'actual reference';ref.write_bytes(data)
            a='a'*32;b='b'*32;c='c'*32;(base/(a+'.mp4')).write_bytes(b'\0\0\0\x18ftyp'+b'x'*16);(base/(b+'.mp4')).write_bytes(data);(base/(c+'.mp4')).write_bytes(data)
            raw={'local_type':43,'shard':'s','local_id':1,'sort_seq':2,'packed_info':(a+' '+b).encode()}
            db=SimpleNamespace(account_dir=str(root),get_message_row=lambda *args,**kw:raw);adapter=SimpleNamespace(account='a',db=db);m=SimpleNamespace(kind='video',account='a',chat='g',shard='s',local_id=1,sort_seq=2)
            e={};r=find_verified_candidate(adapter,m,ref,stage,e);self.assertEqual(r.status,'wechat_copy_verified');self.assertEqual(Path(r.path).read_bytes(),data);self.assertEqual(e['alternate_video_lookup']['candidate_count'],2)
            (base/(b+'.mp4')).unlink();e={};self.assertIsNone(find_verified_candidate(adapter,m,ref,stage,e));self.assertEqual(e['alternate_video_lookup']['status'],'NO_EXACT_REFERENCE_MATCH')
