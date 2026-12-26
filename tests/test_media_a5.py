import hashlib, json, pathlib, struct, tempfile, unittest, sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'src'))
from offline_media_audit import compare_image, mp4_boxes, video_info, analyze, candidates

class OfflineTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.p=pathlib.Path(t.name)
    def file(self,name,data):
        p=self.p/name;p.write_bytes(data);return p
    def box(self,name,data=b''):
        return struct.pack('>I4s',8+len(data),name)+data
    def test_identical(self):
        a=self.file('a.jpg',b'\xff\xd8\xff'+b'x'*1000+b'\xff\xd9');b=self.file('b.jpg',a.read_bytes());r=compare_image(a,b);self.assertTrue(r['sha256_match']);self.assertEqual(r['different_bytes_in_overlap'],0);self.assertEqual(r['equal_prefix_bytes'],1005)
    def test_tail(self):
        a=self.file('a.jpg',b'\xff\xd8\xff'+b'x'*1000+b'\xff\xd9');b=self.file('b.jpg',a.read_bytes()[:-2]+b'xx');r=compare_image(a,b);self.assertEqual(r['difference_pattern'],'TAIL_LOCALIZED');self.assertEqual(r['different_bytes_in_overlap'],2);self.assertEqual(r['first_difference_offset'],1003);self.assertFalse(r['extracted']['jpeg_end_marker_last64']);self.assertTrue(r['reference']['jpeg_end_marker_last64'])
    def test_head(self):
        a=self.file('a.jpg',b'0'*1000);b=self.file('b.jpg',b'1'+b'0'*999);r=compare_image(a,b);self.assertEqual(r['difference_pattern'],'HEAD_LOCALIZED');self.assertEqual(r['equal_suffix_bytes'],999)
    def test_unequal_length(self):
        a=self.file('a.jpg',b'abc');b=self.file('b.jpg',b'abcd');r=compare_image(a,b);self.assertEqual(r['difference_pattern'],'LENGTH_DIFFERS');self.assertEqual(r['unmatched_length_bytes'],1);self.assertIsNone(r['equal_suffix_bytes'])
    def test_cross_block(self):
        a=self.file('a.jpg',b'x'*131100);b=self.file('b.jpg',b'x'*65535+b'yy'+b'x'*(131100-65537));r=compare_image(a,b);self.assertEqual(r['different_64k_blocks'],2);self.assertEqual(r['last_difference_offset'],65536)
    def test_valid_boxes(self):
        a=self.file('a.mp4',self.box(b'ftyp',b'mp42')+self.box(b'moov')+self.box(b'mdat',b'data'));r=mp4_boxes(a);self.assertTrue(r['top_level_bounds_complete']);self.assertTrue(r['has_media_data'])
    def test_truncated_boxes(self):
        a=self.file('a.mp4',self.box(b'ftyp')+struct.pack('>I4s',100,b'mdat'));self.assertFalse(mp4_boxes(a)['top_level_bounds_complete'])
    def test_extended_box(self):
        a=self.file('a.mp4',struct.pack('>I4sQ',1,b'mdat',17)+b'x');self.assertTrue(mp4_boxes(a)['top_level_bounds_complete'])
    def test_zero_box(self):
        a=self.file('a.mp4',struct.pack('>I4s',0,b'mdat')+b'data');self.assertTrue(mp4_boxes(a)['top_level_bounds_complete'])
    def test_no_ffprobe(self):
        a=self.file('private.mp4',self.box(b'ftyp'));r=video_info(a);self.assertEqual(r['stream_probe'],'NOT_AVAILABLE');self.assertNotIn('private',json.dumps(r))
    def test_candidates_size_and_type(self):
        a=self.file('good.jpg',b'abc');self.file('bad.jpg',b'ab');self.file('bad.mp4',b'abc');self.assertEqual(candidates(self.p,3,'image_reference'),[a])
    def test_missing_selection(self):
        with self.assertRaisesRegex(ValueError,'MISSING_SELECTION'):analyze({})
    def test_full_report_privacy_and_no_mutation(self):
        from unittest.mock import patch
        from offline_media_audit import SPECS
        paths={s[0]:self.file('private-'+s[0]+('.jpg' if s[0].startswith('image') else '.mp4'),b'abc' if s[0].startswith('image') else self.box(b'ftyp')) for s in SPECS}
        specs=tuple((k,l,paths[k].stat().st_size,w) for k,l,_,w in SPECS)
        before={k:hashlib.sha256(v.read_bytes()).hexdigest() for k,v in paths.items()}
        with patch('offline_media_audit.SPECS',specs):r=analyze(paths)
        self.assertEqual(r['production_gate'],'BLOCKED');self.assertNotIn('private',json.dumps(r));self.assertNotIn(str(self.p),json.dumps(r));self.assertTrue(all(h not in json.dumps(r) for h in before.values()));self.assertEqual(before,{k:hashlib.sha256(v.read_bytes()).hexdigest() for k,v in paths.items()})
    def test_reject_same_file(self):
        from unittest.mock import patch
        from offline_media_audit import SPECS
        p=self.file('a.jpg',b'abc');paths={s[0]:p for s in SPECS};specs=tuple((k,l,3,w) for k,l,_,w in SPECS)
        with patch('offline_media_audit.SPECS',specs):
            with self.assertRaisesRegex(ValueError,'DUPLICATE_FILE_SELECTION'):analyze(paths)
    def test_movie_header_fallback(self):
        from offline_media_audit import movie_metadata
        mvhd=b'\0'*12+struct.pack('>II',1000,12345)
        tkhd=b'\0'*76+struct.pack('>II',1920*65536,1080*65536)
        hdlr=b'\0'*8+b'vide'
        data=self.box(b'ftyp')+self.box(b'moov',self.box(b'mvhd',mvhd)+self.box(b'trak',self.box(b'tkhd',tkhd)+self.box(b'mdia',self.box(b'hdlr',hdlr))))
        p=self.file('v.mp4',data);r=movie_metadata(p);self.assertEqual(r['duration_seconds'],12.345);self.assertEqual(r['tracks'][0],{'type':'video','display_width':1920.0,'display_height':1080.0})
    def test_movie_header_v1(self):
        from offline_media_audit import movie_metadata
        data=b'\x01'+b'\0'*19+struct.pack('>IQ',1000,100000)
        p=self.file('v.mp4',self.box(b'moov',self.box(b'mvhd',data)));self.assertEqual(movie_metadata(p)['duration_seconds'],100.0)
    def test_malformed_movie(self):
        from offline_media_audit import movie_metadata
        p=self.file('v.mp4',self.box(b'moov',b'abc'));self.assertEqual(movie_metadata(p)['status'],'INVALID_OR_UNREADABLE_HEADER')
