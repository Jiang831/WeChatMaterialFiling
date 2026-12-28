import hashlib,json,shutil,subprocess,sys,tempfile,unittest
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message,Page,Result
from collection_core import CoreError
from configured_pilot import ConfiguredCollector,run_configured
from rule_store import RuleStore
from full_media import FullMediaCollector,MediaPolicy,extract_media,app_kind,image_check,video_check
import full_media_cli,foundation as f
from PIL import Image

class FullMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.asset_dir=tempfile.TemporaryDirectory(); p=Path(cls.asset_dir.name)
        cls.image=p/'test.jpg';Image.new('RGB',(80,64),(12,34,56)).save(cls.image)
        with cls.image.open('ab') as out: out.write(b'EXTRA-TRAILING-DATA'*10)
        cls.video=p/'test.mp4';cls.ffmpeg=shutil.which('ffmpeg');cls.ffprobe=shutil.which('ffprobe')
        if cls.ffmpeg and cls.ffprobe:
            subprocess.run([cls.ffmpeg,'-v','error','-y','-f','lavfi','-i','color=c=blue:s=96x128:r=12:d=1','-c:v','libx264','-pix_fmt','yuv420p',str(cls.video)],check=True,timeout=30)
    @classmethod
    def tearDownClass(cls): cls.asset_dir.cleanup()
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)/'runtime';self.store=RuleStore(self.root)
        self.r=self.store.create(dict(account='private-a',chat='private-g@chatroom',display_name='测试群',destination=r'C:\Archive\Test'))
        self.path=self.root/'work'/'configured-pilot';self.c=FullMediaCollector(self.path,self.r,'private-wxid');self.addCleanup(lambda:self.c.close())
        self.ms={k:Message(self.r.account,self.r.chat,'private-shard',i,i,k,None,1767225600) for i,k in enumerate(('image','video','file_candidate'),1)}
        self.data=b'attachment fixture';self.calls=[];self.tiers={'original':1,'mid':1,'thumb':1}
        self.raw={i:dict(shard=m.shard,local_id=i,sort_seq=i,local_type={'image':3,'video':43,'file_candidate':(6<<32)|49}[k],content='<msg><appmsg><type>6</type></appmsg></msg>' if k=='file_candidate' else '') for k,m in self.ms.items() for i in [m.local_id]}
        self.info=('private.zip',len(self.data),hashlib.md5(self.data,usedforsecurity=False).hexdigest())
        self.adapter=SimpleNamespace(account=self.r.account,db=SimpleNamespace(get_message_row=lambda chat,i,**kw:self.raw.get(i)),media=SimpleNamespace(image_status=lambda *a,**kw:{'tiers':self.tiers},download_image=self.get_image,download_video=self.get_video,download_file=self.get_file,_file_info=lambda row:self.info))
        self.metrics={}
    def test_local_mid_exact_bytes_avoid_viewer(self):
        from full_media import IMAGE_EXACT
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>'
        self.tiers={'mid':len(data)}
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy(),metrics=self.metrics,
                                 fetch_original=lambda *args:self.fail('unexpected viewer'))
            self.assertEqual(result.quality,IMAGE_EXACT)
            self.assertEqual(Path(result.path).read_bytes(),data)
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.metrics['image_cache_matches_hd'],1)

    def test_same_length_wrong_content_requires_viewer(self):
        data=self.image.read_bytes()
        original=data[:-1]+b'Z'
        h=hashlib.md5(original,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>'
        self.tiers={'mid':len(data)}
        def export(m,row,folder):
            (folder/'ok.jpg').write_bytes(original)
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy(),metrics=self.metrics,fetch_original=export)
            self.assertEqual(Path(result.path).read_bytes(),original)
            self.assertNotIn('image_cache_matches_hd',self.metrics)
            self.assertEqual(self.metrics['image_viewer_verified'],1)

    def test_cache_never_claims_unproven_original(self):
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{h}"/></msg>'
        self.tiers={'mid':len(data)}
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy(),fetch_original=lambda *args:None)
            self.assertEqual(result.status,'pending')

    def test_history_scroll_brackets_target_and_centers_clipped_rows(self):
        from scan_cli import history_step
        def step(labels,direction=0,limit=16,edge=0):
            return history_step(583,edge,labels,(2026,6,10,9,15),direction,limit)
        before='视频 0:55 2026年6月9日 09:00'
        after='图片 2026年6月11日 10:00'
        self.assertEqual(step([after]),(-120,16,-1,16))
        self.assertEqual(step([before],-1),(120,8,1,8))
        self.assertEqual(step([after],1,8),(-120,4,-1,4))
        self.assertEqual(step([before,after])[:2],(-120,4))
        self.assertEqual(step(['未知'])[:2],(-120,4))
        self.assertEqual(step([],edge=1)[:2],(120,1))
        self.assertEqual(step([],edge=-1)[:2],(-120,1))

    def test_public_article_session_exact_visible_identity(self):
        from scan_cli import session_target
        from types import SimpleNamespace as Node
        item=Node(ProcessId=4,ControlTypeName='ListItemControl',ClassName='mmui::ChatSessionCell',
                  AutomationId='session_item_群',Name='群\r\n摘要')
        rows=[item]
        listing=Node(ProcessId=4,AutomationId='session_list',ControlTypeName='ListControl',
                     ClassName='mmui::XTableView',GetChildren=lambda:rows)
        self.assertIs(session_target(listing,'群',4),item)
        self.assertIsNone(session_target(listing,'群',5))
        self.assertIsNone(session_target(listing,'群二',4))
        rows.append(item)
        self.assertIsNone(session_target(listing,'群',4))
        rows.pop()
        item.Name='群二'
        self.assertIsNone(session_target(listing,'群',4))
        item.Name='群'
        item.AutomationId='session_item_群二'
        self.assertIsNone(session_target(listing,'群',4))

    def test_video_duration_from_xml_requires_unique_message(self):
        from scan_cli import unique_video_time
        m=self.ms['video']
        row=dict(type='视频',shard=m.shard,local_id=m.local_id,sort_seq=m.sort_seq,
                 create_time=m.create_time,content='<msg><videomsg playlength="41"/></msg>')
        self.assertEqual(unique_video_time(self.adapter,m,[row]),41)
        other=dict(row,local_id=m.local_id+1)
        self.assertIsNone(unique_video_time(self.adapter,m,[row,other]))

    def test_original_expiry_requires_exact_foreground_preview_notice(self):
        import sys
        from types import SimpleNamespace as Node
        from scan_cli import preview_raw_expired
        preview=Node(ProcessId=7,ClassName='mmui::PreviewWindow')
        label=Node(ProcessId=7,Name='原视频已过期')
        provider=Node(ControlFromHandle=lambda h:preview,WalkControl=lambda c,maxDepth:[(label,3)])
        with patch.dict(sys.modules,{'uiautomation':provider}):
            front=lambda h:h==11
            self.assertTrue(preview_raw_expired(11,7,front))
            self.assertFalse(preview_raw_expired(12,7,front))
            self.assertFalse(preview_raw_expired(11,8,front))
            preview.ClassName='mmui::MainWindow'
            self.assertFalse(preview_raw_expired(11,7,front))
            preview.ClassName='mmui::PreviewWindow'
            for label.Name in ('视频过期或已被删除','原视频下载失败','查看原视频(12.3M)','原视频已过期？'):
                self.assertFalse(preview_raw_expired(11,7,front))

    def test_verified_peer_hd_before_lower_video_with_fallback(self):
        from full_media import VIDEO_RAW,VIDEO_HD,PEER_VIDEO
        m=self.ms['video']
        self.raw[2].update(create_time=m.create_time)
        def candidate(tier):
            return SimpleNamespace(status='local_media_verified',quality=tier)
        for local,peer,want in [(VIDEO_RAW,PEER_VIDEO,PEER_VIDEO),(VIDEO_HD,PEER_VIDEO,VIDEO_HD),(VIDEO_RAW,None,VIDEO_RAW)]:
            files=SimpleNamespace(resolve=lambda *a:None,peer=lambda *a:candidate(peer) if peer else None)
            with tempfile.TemporaryDirectory() as d,patch('full_media.media_nodes',return_value=[{'originsourcemd5':'a'*32}]),patch('full_media.local_raw_video',return_value=candidate(local)):
                chosen=extract_media(self.adapter,m,Path(d),MediaPolicy('local_high','prefer_high'),source_files=files)
                self.assertEqual(chosen.quality,want)

    def test_video_notice_and_download(self):
        from scan_cli import video_row_state,video_landed
        from full_media import VIDEO_EXPIRED,VIDEO_HD
        self.assertEqual(video_row_state('视频 下载0:45',45),'download')
        self.assertEqual(video_row_state('视频 过期0:45',45),'expired')
        self.assertIsNone(video_row_state('视频 过期0:45',44))
        self.assertIsNone(video_row_state('提示 视频 过期0:45',45))
        base=self.root/self.r.account
        self.adapter.db.account_dir=base
        key='a'*32
        path=base/'msg/video/2026-01'/(key+'.mp4')
        path.parent.mkdir(parents=True)
        h=hashlib.md5(b'raw',usedforsecurity=False).hexdigest()
        self.raw[2].update(packed_info=key.encode(),content=f'<msg><videomsg rawlength="3" rawmd5="{h}"/></msg>')
        def check(callback):
            with tempfile.TemporaryDirectory() as d,patch('full_media.video_check',return_value=({'display_width':1920,'display_height':1080},None)):
                return extract_media(self.adapter,self.ms['video'],Path(d),MediaPolicy(),fetch_original=callback)
        self.assertNotEqual(check(lambda *a:None).reason,VIDEO_EXPIRED)
        self.assertEqual(check(lambda *a:VIDEO_EXPIRED).reason,VIDEO_EXPIRED)
        from full_media import RAW_EXPIRED
        self.assertEqual(check(lambda *a:RAW_EXPIRED).reason,RAW_EXPIRED)
        path.write_bytes(bytes(3))
        self.assertFalse(video_landed(path,3,h))
        self.assertEqual(check(lambda *a:path.write_bytes(b'raw')).quality,VIDEO_HD)
        self.assertTrue(video_landed(path,3,h))

    def test_cached_video_requires_raw_digest_and_policy(self):
        from full_media import VIDEO_RAW,VIDEO_HD
        base=self.root/self.r.account
        self.adapter.db.account_dir=base
        key='a'*32
        path=base/'msg/video/2026-01'/(key+'.mp4')
        path.parent.mkdir(parents=True)
        h=hashlib.md5(b'raw',usedforsecurity=False).hexdigest()
        self.raw[2].update(packed_info=key.encode(),content=f'<msg><videomsg rawlength="3" rawmd5="{h}"/></msg>')
        def read(data,short,policy,expected):
            path.write_bytes(data)
            seen=[]
            with tempfile.TemporaryDirectory() as d,patch('full_media.video_check',return_value=({'display_width':1920,'display_height':short},None)):
                result=extract_media(self.adapter,self.ms['video'],Path(d),policy,fetch_original=lambda *a:seen.append(True))
                self.assertEqual(len(seen),expected)
                return result
        self.assertEqual(read(b'raw',1080,MediaPolicy(),0).quality,VIDEO_HD)
        self.assertEqual(read(b'raw',720,MediaPolicy(),0).status,'pending')
        self.assertEqual(read(b'raw',720,MediaPolicy('local_high','prefer_high'),0).quality,VIDEO_RAW)
        self.assertEqual(read(b'bad',1080,MediaPolicy(),1).status,'pending')

    def test_visual_hints_only_reorder_and_preserve_duplicates(self):
        from scan_cli import preferred_images
        points=[(1,1,0),(2,2,1),(3,3,2),(4,4,3)]
        rows=[(x,y,b) for (x,y,_),b in zip(points,[b'a',b'b',b'c',b'b'])]
        original,keys=preferred_images(points,rows,{},'target')
        self.assertEqual(original,points)
        hints={keys[1,1]:'wrong',keys[2,2]:'target'}
        ordered,_=preferred_images(points,rows,hints,'target')
        self.assertEqual([p[2] for p in ordered],[1,3,2,0])
        self.assertCountEqual(ordered,points)

    def test_background_exact_image_without_ui(self):
        from full_media import IMAGE_EXACT
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>'
        self.tiers={'mid':len(data)}
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy())
            self.assertEqual(result.quality,IMAGE_EXACT)
            self.assertEqual(len(self.calls),1)

    def test_real_video_bytes_in_regular_cache_avoid_ui(self):
        from full_media import VIDEO_RAW
        self.video_required()
        base=self.root/self.r.account
        self.adapter.db.account_dir=base
        key='b'*32
        path=base/'msg/video/2026-01'/(key+'.mp4')
        path.parent.mkdir(parents=True)
        shutil.copyfile(self.video,path)
        data=path.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[2].update(packed_info=key.encode(),content=f'<msg><videomsg rawlength="{len(data)}" rawmd5="{h}"/></msg>')
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['video'],Path(d),MediaPolicy('local_high','prefer_high'),
                ffmpeg=self.ffmpeg,ffprobe=self.ffprobe,fetch_original=lambda *args:self.fail('unexpected UI'))
            self.assertEqual(result.quality,VIDEO_RAW)
            self.assertEqual(Path(result.path).read_bytes(),data)

    def test_private_worker_failure_categories(self):
        import io,scan_cli
        class Reader:
            def __init__(self,*args,**kwargs):pass
            def download_image(self,*args,**kwargs):
                if error:raise error('private')
                print('private',file=sys.stderr)
        for error,expected in [(OSError,38),(TypeError,39),(RuntimeError,40),(KeyError,41),(None,37)]:
            request=['a','b','c',1,'folder','original','x',False,'work',None]
            with patch.object(sys,'stdin',io.StringIO(json.dumps(request))),patch.object(scan_cli.rm,'provider_api',return_value=(lambda **kw:object(),None,Reader,Path(__file__))),patch.object(scan_cli,'Adapter'):
                self.assertEqual(scan_cli.image_job(),expected)

    def test_timeout_stays_distinct_in_pending_result(self):
        from adapter import AdapterError
        from collection_pilot import REASONS
        def timeout(*args,**kwargs):
            raise AdapterError('IMAGE_READ_TIMEOUT')
        self.adapter.media.download_image=timeout
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy())
        self.assertEqual((result.status,result.reason),('pending','IMAGE_READ_TIMEOUT'))
        self.assertIn(result.reason,REASONS)

    def test_image_key_error_classification_is_private_and_specific(self):
        import io,scan_cli
        class Reader:
            def __init__(self,*args,**kwargs):pass
            def download_image(self,*args,**kwargs):raise RuntimeError(reason)
        request=['a','b','c',1,'folder','original','x',False,'work',None]
        for reason,expected in [('无法获取图片 AES 密钥：private',42),('other key error private',40)]:
            with patch.object(sys,'stdin',io.StringIO(json.dumps(request))),patch.object(scan_cli.rm,'provider_api',return_value=(lambda **kw:object(),None,Reader,Path(__file__))),patch.object(scan_cli,'Adapter'):
                self.assertEqual(scan_cli.image_job(),expected)

    def test_image_key_error_keeps_pending_and_verified_fallback(self):
        from scan_cli import ImageJobs
        from collections import Counter
        from full_media import IMAGE_EXACT
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>'
        counts=Counter()
        self.adapter.media=ImageJobs(self.adapter.media,dict(account='test',wxid='private'),counts)
        for tier in ['original','mid']:
            self.tiers={tier:1}
            with tempfile.TemporaryDirectory() as d,patch('scan_cli.subprocess.run',return_value=SimpleNamespace(returncode=42)):
                r=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy('local_high'))
                self.assertEqual((r.status,r.reason),('pending','IMAGE_KEY_UNAVAILABLE'))
        self.assertEqual(counts['image_worker_image_key_failed'],2)
        self.assertNotIn('private',str(counts))
        self.tiers={'original':1}
        def fetch(m,row,folder):(folder/'ok.jpg').write_bytes(data)
        with tempfile.TemporaryDirectory() as d,patch('scan_cli.subprocess.run',return_value=SimpleNamespace(returncode=42)):
            r=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy(),fetch_original=fetch)
            self.assertEqual(r.quality,IMAGE_EXACT)

    def test_worker_stage_is_bounded_and_private(self):
        from scan_cli import ImageJobs
        from adapter import AdapterError
        from collections import Counter
        counts=Counter()
        jobs=ImageJobs(None,dict(account='test',wxid='private'),counts)
        with tempfile.TemporaryDirectory() as d:
            for code,stage in ((31,'provider'),(32,'database'),(33,'account'),(34,'reader'),(35,'download'),(36,'artifact'),(88,'unexpected')):
                with patch('scan_cli.subprocess.run',return_value=SimpleNamespace(returncode=code)):
                    with self.assertRaisesRegex(AdapterError,'^UPSTREAM_CALL_FAILED$'):
                        jobs.download_image('chat',1,save_dir=d,tier='original',shard='x')
                self.assertEqual(counts['image_worker_'+stage+'_failed'],1)
        self.assertIn('image_worker_ms',counts)
        self.assertNotIn('private',str(counts))

    def test_worker_download_failure_does_not_disclose_exception(self):
        import io,scan_cli
        class Reader:
            def __init__(self,*args,**kwargs):pass
            def download_image(self,*args,**kwargs):raise ValueError('private')
        request=['a','b','c',1,'folder','original','x',False,'work',None]
        with patch.object(sys,'stdin',io.StringIO(json.dumps(request))),patch.object(scan_cli.rm,'provider_api',return_value=(lambda **kw:object(),None,Reader,Path(__file__))),patch.object(scan_cli,'Adapter'):
            self.assertEqual(scan_cli.image_job(),35)

    def test_viewer_export_after_local_read_error(self):
        from full_media import IMAGE_EXACT
        message=self.ms['image']
        data=self.image.read_bytes()
        checksum=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[message.local_id]['content']=f'<msg><img hdlength="{len(data)}" md5="{checksum}" originsourcemd5="{checksum}"/></msg>'
        def broken(*a,**kw):raise RuntimeError()
        self.adapter.media.download_image=broken
        for case in ('match','wrong','multiple','external'):
            def fetch(m,row,folder):
                if case!='external':
                    (folder/'saved.jpg').write_bytes(data if case!='wrong' else data[:-1]+b'x')
                if case=='multiple':(folder/'second.jpg').write_bytes(data)
                return str(self.image)
            with tempfile.TemporaryDirectory() as d:
                result=extract_media(self.adapter,message,Path(d),MediaPolicy(),fetch_original=fetch)
                if case=='match':
                    self.assertEqual(result.quality,IMAGE_EXACT)
                    self.assertEqual(Path(result.path).read_bytes(),data)
                else:self.assertEqual(result.status,'pending')

    def test_viewer_neighbor_requires_adjacent_same_sender_and_distinct_time(self):
        from scan_cli import OriginalFetch
        guard=SimpleNamespace(pilot=True,archived_template=lambda msg:msg.local_id)
        row=dict(shard='s',type='图片',sender_username='a',local_id=10,sort_seq=10,create_time=100)
        target=Message.parse('a','g',row)
        def match(other,*extra):
            return OriginalFetch.adjacent_template(guard,target,[row,other,*extra])
        before=dict(row,local_id=8,sort_seq=8,create_time=99)
        self.assertEqual(match(before),(8,1))
        self.assertEqual(match(dict(row,local_id=12,sort_seq=12,create_time=101)),(12,-1))
        for delta in (dict(sender_username='b'),dict(type='视频'),dict(create_time=100),
                      dict(create_time=39),dict(sort_seq=10)):
            self.assertEqual(match(dict(before,**delta)),(None,0))
        self.assertEqual(match(before,dict(row,sort_seq=9,type='文本')),(None,0))

    def test_viewer_after_decodable_wrong_original(self):
        message=self.ms['image']
        data=self.image.read_bytes()
        checksum=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[message.local_id]['content']=f'<msg><img hdlength="{len(data)}" md5="{checksum}" originsourcemd5="{checksum}"/></msg>'
        def wrong(*args,save_dir,**kw):
            p=Path(save_dir)/'wrong.jpg'
            Image.new('RGB',(132,144),'green').save(p)
            return str(p)
        self.adapter.media.download_image=wrong
        metrics={}
        with tempfile.TemporaryDirectory() as folder:
            result=extract_media(self.adapter,message,Path(folder),MediaPolicy(),metrics=metrics,
                                 fetch_original=lambda m,row,p:(p/'saved.jpg').write_bytes(data))
            self.assertEqual(metrics['image_original_mismatch'],1)
            self.assertEqual(metrics['image_viewer_verified'],1)
            self.assertEqual(Path(result.path).read_bytes(),data)

    def test_viewer_after_undecodable_original(self):
        message=self.ms['image']
        data=self.image.read_bytes()
        checksum=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[message.local_id]['content']=f'<msg><img hdlength="{len(data)}" md5="{checksum}" originsourcemd5="{checksum}"/></msg>'
        def broken(*args,save_dir,**kw):
            p=Path(save_dir)/'bad.jpg'
            p.write_bytes(b'bad')
            return str(p)
        self.adapter.media.download_image=broken
        def fetch(m,row,folder):
            self.calls.append(m.key)
            (folder/'saved.jpg').write_bytes(data)
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,message,Path(d),MediaPolicy(),fetch_original=fetch)
            self.assertEqual(self.calls,[message.key])
            self.assertEqual(Path(result.path).read_bytes(),data)

    def test_missing_metadata_does_not_trigger_viewer_on_read_error(self):
        def broken(*a,**kw):raise RuntimeError()
        self.adapter.media.download_image=broken
        with tempfile.TemporaryDirectory() as d:
            result=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy(),fetch_original=lambda *a:self.fail('no evidence'))
            self.assertEqual(result.status,'pending')

    def test_fetch_image_rechecks_local_tier_never_trusts_return(self):
        stage=self.root/'stage';stage.mkdir()
        self.tiers={}
        def fetch(m,row,p):
            self.assertEqual(m,self.ms['image'])
            self.tiers={'original':100}
            return 'untrusted.jpg'
        result=extract_media(self.adapter,self.ms['image'],stage,MediaPolicy('local_high'),fetch_original=fetch)
        self.assertEqual(result.status,'local_media_verified')
        self.assertEqual(self.calls,[('image','original','private-shard')])


    def test_fetch_skips_cached_image_and_files(self):
        for k in ('image','file_candidate'):
            stage=self.root/k;stage.mkdir()
            extract_media(self.adapter,self.ms[k],stage,MediaPolicy(),fetch_original=lambda *a:self.fail('unexpected fetch'))

    def test_cold_video_waits_for_stable_playback_then_reopens_once(self):
        from scan_cli import video_open_once
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'v_raw.mp4'
            playback=Path(folder)/'v.mp4'
            events=[]
            def click():
                events.append('click')
                if len(events)==1:
                    playback.write_bytes(b'a')
                    return 'no_viewer'
                return 'no_button'
            def tick(_):
                if playback.stat().st_size==1:playback.write_bytes(b'ab')
            with patch('time.sleep',side_effect=tick) as sleep:
                self.assertEqual(video_open_once(raw,10,click,lambda:True,lambda:False,events.append),'no_button')
            self.assertEqual(sleep.call_count,2)
            self.assertEqual(events,['click','retry','click'])

    def test_cold_video_never_reopens_after_focus_loss_or_cancel(self):
        from scan_cli import video_open_once
        with tempfile.TemporaryDirectory() as folder:
            raw=Path(folder)/'v_raw.mp4'
            def click():
                (Path(folder)/'v.mp4').write_bytes(b'playback')
                return 'no_viewer'
            with patch('time.sleep'):
                self.assertEqual(video_open_once(raw,9,click,lambda:False,lambda:False,self.fail),'focus')
                self.assertEqual(video_open_once(raw,9,self.fail,lambda:True,lambda:True,self.fail),'cancelled')

    def test_video_wait_bounded_by_size(self):
        from scan_cli import video_wait_seconds
        self.assertEqual([video_wait_seconds(n) for n in (1,26800471,123082551,2**34)],[18,30,76,90])

    def test_video_match_requires_unique_anchor_and_shard(self):
        from scan_cli import OriginalFetch
        m=self.ms['video']
        video=dict(type='视频',shard=m.shard,local_id=m.local_id,sort_seq=m.sort_seq)
        anchor=dict(type='文本',content='唯一文字消息')
        visible=[('文本',anchor['content'],0),('视频','',1)]
        match=OriginalFetch.video_match
        self.assertEqual(match(visible,[video,anchor],m),1)
        self.assertIsNone(match(visible,[video,anchor]*2,m))
        self.assertIsNone(match(visible,[dict(video,shard='other'),anchor],m))
        self.assertIsNone(match(visible[1:],[video],m))

    def test_video_button_accepts_size_but_never_other_commands(self):
        from scan_cli import OriginalFetch
        def button(name,pid=42):
            return SimpleNamespace(ProcessId=pid,Name=name,ControlTypeName='ButtonControl',GetChildren=lambda:[])
        preview=button('')
        children=[button('查看原视频(11.7M)'),button('转发'),button('查看原视频',43)]
        preview.GetChildren=lambda:children
        self.assertIs(OriginalFetch.raw_button(preview,42),children[0])
        children.append(button('查看原视频（11.7 MB）'))
        self.assertIsNone(OriginalFetch.raw_button(preview,42))
        children[:]=[button('分享查看原视频'),button('查看原视频并发送')]
        self.assertIsNone(OriginalFetch.raw_button(preview,42))

    def test_video_match_two_same_duration_videos(self):
        from scan_cli import OriginalFetch
        m=self.ms['video']
        video=dict(type='视频',shard=m.shard,local_id=m.local_id,sort_seq=m.sort_seq)
        anchor=dict(type='文本',content='原视频对照')
        visible=[('视频','',1),('文本',anchor['content'],0),('视频','',2)]
        rows=[dict(video,local_id=99),anchor,video]
        self.assertEqual(OriginalFetch.video_match(visible,rows,m),1)
        self.assertIsNone(OriginalFetch.video_match(visible,rows+rows,m))

    def test_only_window_owners_single_account_is_accepted(self):
        from scan_cli import OriginalFetch
        base=self.root/'account'
        file=base/'db_storage'/'message'/'message.db'
        other=self.root/'other'/'db_storage'/'contact.db'
        self.assertTrue(OriginalFetch.bound_account(base,[file]))
        for files in ([],[other],[file,other]):
            self.assertFalse(OriginalFetch.bound_account(base,files))

    def test_key_failure_on_current_chat_uses_native_save_once(self):
        from scan_cli import OriginalFetch
        from collections import Counter
        from adapter import AdapterError
        import time
        m=replace(self.ms['image'],create_time=int(time.time()))
        account=dict(account=m.account,wxid='self')
        group=dict(chat=m.chat,display_name='group')
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1].update(type='图片',create_time=m.create_time,content=f'<msg><img hdlength="{len(data)}" md5="{h}"/></msg>')
        self.tiers={'original':1}
        self.adapter.verify_account=lambda value:self.assertEqual(value,'self')
        self.adapter.db.get_messages=lambda chat,limit:[self.raw[1]]
        def unavailable(*args,**kwargs):raise AdapterError('IMAGE_KEY_UNAVAILABLE')
        self.adapter.media.download_image=unavailable
        self.adapter.media.download_image_original=lambda *a,**kw:self.fail('duplicate provider read')
        for verified,matching in ((True,True),(True,False),(False,True)):
            counts=Counter()
            guard=OriginalFetch(self.adapter,self.r,account,[account],[group],counts,None)
            ui=SimpleNamespace(current_chat=lambda:'group',wmf_verified=verified)
            guard.current=lambda:ui
            def save(message,stage,mark,recent,row):
                self.assertIs(guard.routed,ui)
                (stage/'fresh.jpg').write_bytes(data if matching else data[:-1]+b'x')
            guard.visual_image=save
            with tempfile.TemporaryDirectory() as d:
                result=extract_media(self.adapter,m,Path(d),MediaPolicy('local_high'),fetch_original=guard)
                self.assertEqual(result.status,'local_media_verified' if matching and verified else 'pending')
                self.assertEqual(counts['image_fetch_native_after_key_failure'],int(verified))
                self.assertIsNone(guard.routed)

    def test_native_burst_scope_and_expiration(self):
        from scan_cli import OriginalFetch
        from collections import Counter
        m=replace(self.ms['image'],sender='same')
        account=dict(account=m.account,wxid='self')
        guard=OriginalFetch(self.adapter,self.r,account,[account],[dict(chat=m.chat,display_name='group')],Counter(),None)
        other=replace(m,local_id=9,sort_seq=10,create_time=m.create_time+1)
        self.assertFalse(guard.prefer_native(other))
        with patch('time.monotonic',return_value=10):
            guard.remember_native_success(m)
            self.assertTrue(guard.prefer_native(other))
            for wrong in [m,replace(other,sender=None),replace(other,sender='different'),
                          replace(other,chat='other'),replace(other,account='other'),
                          replace(other,kind='video'),replace(other,create_time=m.create_time+91)]:
                self.assertFalse(guard.prefer_native(wrong))
            guard.seen.add(other.key)
            self.assertFalse(guard.prefer_native(other))
            guard.seen.clear()
        with patch('time.monotonic',return_value=70):
            self.assertFalse(guard.prefer_native(other))
            self.assertIsNone(guard.native_burst)

    def test_native_burst_rechecks_bytes_and_reverts_to_reader(self):
        from scan_cli import OriginalFetch
        from collections import Counter
        from adapter import AdapterError
        from full_media import IMAGE_EXACT
        m=replace(self.ms['image'],sender='same')
        account=dict(account=m.account,wxid='self')
        guard=OriginalFetch(self.adapter,self.r,account,[account],[dict(chat=m.chat,display_name='group')],Counter(),None)
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>'
        self.tiers={'original':1}
        calls=[]
        def native(msg,row,folder):
            guard.seen.add(msg.key)
            calls.append('native')
            (folder/'new.jpg').write_bytes(content)
        def read(*a,**kw):
            calls.append('worker')
            if len(calls)==1:raise AdapterError('IMAGE_KEY_UNAVAILABLE')
            return self.get_image(*a,**kw)
        self.adapter.media.download_image=read
        guard.after_image_key_failure=native
        for index in range(3):
            content=data if index!=2 else data[:-1]+b'x'
            msg=replace(m,local_id=index+8,sort_seq=index+8,create_time=m.create_time+index)
            self.raw[msg.local_id]=dict(self.raw[1],local_id=msg.local_id,sort_seq=msg.sort_seq,create_time=msg.create_time)
            with tempfile.TemporaryDirectory() as d:
                result=extract_media(self.adapter,msg,Path(d),MediaPolicy(),fetch_original=guard,metrics=self.metrics)
                self.assertEqual(result.quality,IMAGE_EXACT)
                self.assertEqual(Path(result.path).read_bytes(),data)
        self.assertEqual(calls,['worker','native','native','native','worker'])
        self.assertEqual(self.metrics['image_worker_wait_avoided'],1)
        self.assertIsNone(guard.native_burst)

    def test_reference_is_scoped_and_cannot_supply_archive_bytes(self):
        from scan_cli import OriginalFetch
        from collections import Counter
        m=self.ms['image']
        account=dict(account=m.account,wxid='self')
        fetch=OriginalFetch(self.adapter,self.r,account,[account],[dict(chat=m.chat,display_name='group')],Counter(),None)
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        row=dict(content=f'<msg><img hdlength="{len(data)}" md5="{h}"/></msg>')
        fetch.reference_image=(m,self.image)
        self.assertEqual(fetch.reference_template(m,row),self.image)
        self.assertIsNone(fetch.reference_template(replace(m,local_id=99),row))
        self.assertIsNone(fetch.reference_template(m,dict(content=row['content'].replace(h,'1'*32))))
        self.assertIsNone(fetch.reference_template(m,dict(content='<msg><img/></msg>')))

    def test_open_preview_stops_before_group_navigation(self):
        from scan_cli import OriginalFetch
        from collections import Counter
        import time
        m=replace(self.ms['image'],create_time=int(time.time()))
        account=dict(account=m.account,wxid='self')
        self.adapter.verify_account=lambda value:self.assertEqual(value,'self')
        self.adapter.db.get_messages=lambda chat,limit:[dict(self.raw[1],type='图片',create_time=m.create_time)]
        counts=Counter()
        fetch=OriginalFetch(self.adapter,self.r,account,[account],[dict(chat=m.chat,display_name='group')],counts,None)
        fetch.current=lambda:None
        self.adapter.media._preview_windows=lambda recheck:[(123,object())]
        fetch.route=lambda:self.fail('navigation while viewer exists')
        fetch(m,self.raw[1],self.root)
        self.assertEqual(counts['image_fetch_preview_open'],1)
        self.assertEqual(counts['image_fetch_chat_not_ready'],0)

    def test_original_interface_uses_source_shard_and_rechecks_chat(self):
        from scan_cli import OriginalFetch
        from collections import Counter
        import time
        m=replace(self.ms['image'],create_time=int(time.time()))
        account=dict(account=m.account,wxid='self')
        group=dict(chat=m.chat,display_name='group')
        received=[]
        self.adapter.verify_account=lambda value:self.assertEqual(value,'self')
        self.adapter.db.get_messages=lambda chat,limit:[dict(self.raw[1],type='图片',create_time=m.create_time)]
        self.adapter.media.download_image_original=lambda *args,**kw:received.append((args,kw))
        counts=Counter()
        for title in ('other','group'):
            fetch=OriginalFetch(self.adapter,self.r,account,[account],[group],counts,None)
            fetch.current=lambda:SimpleNamespace(current_chat=lambda:title)
            fetch(m,self.raw[1],self.root)
            fetch(m,self.raw[1],self.root)
        self.assertEqual(len(received),1)
        self.assertEqual(received[0][0],(m.chat,m.local_id))
        self.assertEqual(received[0][1]['shard'],m.shard)
        self.assertEqual(counts['image_fetch_returned'],1)

    def test_fetch_refuses_ambiguous_groups_cancel_and_cross_account(self):
        import time
        from collections import Counter
        from scan_cli import OriginalFetch
        account=dict(account=self.r.account,wxid='self')
        group=dict(chat=self.r.chat,display_name='test')
        m=replace(self.ms['image'],create_time=int(time.time()))
        for groups,accounts,cancel,source in (([group,group],[account],False,m),([group],[account,account],False,m),
                ([group],[account],True,m),([group],[account],False,replace(m,account='other'))):
            counts=Counter()
            OriginalFetch(self.adapter,self.r,account,accounts,groups,counts,lambda:cancel)(source,{},self.root)
            self.assertFalse(counts['image_fetch_attempt'] or counts['image_fetch_unavailable'])

    def get_image(self,*a,**kw):
        self.calls.append(('image',kw['tier'],kw['shard']));p=Path(kw['save_dir'])/'test.jpg';shutil.copyfile(self.image,p);return str(p)
    def get_video(self,*a,**kw):
        self.calls.append(('video',kw['shard']));p=Path(kw['save_dir'])/'test.mp4';shutil.copyfile(self.video,p);return str(p)
    def get_file(self,*a,**kw):
        self.calls.append(('file',kw['shard']));p=Path(kw['save_dir'])/'test.zip';p.write_bytes(self.data);return str(p)
    def extract(self,m,stage): return extract_media(self.adapter,m,stage,self.c.policy,ffmpeg=self.ffmpeg,ffprobe=self.ffprobe,metrics=self.metrics)
    def runpage(self,*k): return run_configured(self.c,self.r,Page(tuple(self.ms[x] for x in k),'SHORT_PAGE'),self.extract)
    def test_original_failure_does_not_contaminate_ordinary_images(self):
        from full_media import local_image_reader
        class Reader:
            def __init__(self,source):self.source=source
            def download_image(self,tier):
                if tier=='original':
                    self.source='invalid'
                    raise ValueError()
                return self.source
        reader=local_image_reader(Reader)('ordinary')
        with self.assertRaises(ValueError):reader.download_image(tier='original')
        self.assertEqual(reader.download_native_mid(tier='mid'),'ordinary')

    def test_native_mid_does_not_change_other_tiers_or_legacy_restore(self):
        from full_media import local_image_reader,IMAGE_QUALITIES
        class Reader:
            def _wxgf_to_jpg(self,data):return b'legacy'
            def download_image(self,*args,**kw):
                if kw.get('fail'):raise ValueError()
                return self._wxgf_to_jpg(b'wxgf')
        reader=local_image_reader(Reader)()
        self.assertIsNone(reader.download_native_mid(tier='mid'))
        with self.assertRaises(ValueError):reader.download_native_mid(tier='mid',fail=True)
        self.assertEqual(reader.download_image(tier='original'),b'legacy')
        self.assertEqual(reader.download_image(tier='mid'),b'legacy')
        self.adapter.media.download_native_mid=lambda *a,**kw:self.fail('historical JPEG must not become PNG')
        with tempfile.TemporaryDirectory() as t:
            r=extract_media(self.adapter,self.ms['image'],Path(t),MediaPolicy('local_high'),image_tier=IMAGE_QUALITIES['mid'])
            self.assertEqual(Path(r.path).read_bytes(),self.image.read_bytes())
            self.assertEqual(self.calls[0][1],'mid')
    @staticmethod
    def wxgf_envelope(stream,profile=b''):
        header=b'wxgf\x13'+bytes(14)+b'\x03\x02\x02\x00\x01\x06\x02\x02\x00\x60'
        if profile:
            header+=b'\x08\x02\x00'+len(profile).to_bytes(2,'big')+profile
        return (header+bytes(5)+(len(stream)+13).to_bytes(4,'big')+
                len(stream).to_bytes(4,'big')+stream+bytes(24))

    def test_wxgf_record_excluding_padding(self):
        from full_media import wxgf_still_stream
        stream=bytes.fromhex('000000014001')+bytes(50)
        data=bytearray(self.wxgf_envelope(stream))
        data[34:38]=(len(stream)+8).to_bytes(4,'big')
        self.assertIsNone(wxgf_still_stream(data,None))
        for flag in (32,34,35):
            data[16:19]=bytes((64,0,flag))
            self.assertEqual(wxgf_still_stream(data,None),stream)
            self.assertIsNone(wxgf_still_stream(data[:-1],None))
            self.assertIsNone(wxgf_still_stream(data+bytes(1),None))
            profile=bytearray(128)
            profile[:4]=(128).to_bytes(4,'big')
            profile[16:20]=b'RGB '
            profile[36:40]=b'acsp'
            prefix=data[:29]+bytes.fromhex('0802000080')
            self.assertEqual(wxgf_still_stream(prefix+profile+data[29:],None),stream)
            profile[36]=0
            self.assertIsNone(wxgf_still_stream(prefix+profile+data[29:],None))
        data[37]+=1
        self.assertIsNone(wxgf_still_stream(data,None))

    def test_compact_and_two_plane_wxgf(self):
        from full_media import save_wxgf_still,wxgf_still_stream,video_check
        self.video_required()
        def frame(color):
            return subprocess.check_output([self.ffmpeg,'-v','error','-f','lavfi','-i',
                'color='+color+':s=96x64:d=1','-frames:v','1','-c:v','libx265','-x265-params',
                'log-level=error:pools=1','-f','hevc','pipe:1'],timeout=30)
        white,red=frame('white'),frame('red')
        size=lambda n:n.to_bytes(4,'big')
        compact=self.wxgf_envelope(red)[:29]+bytes(1)+size(len(red)+9)+size(len(red))+red+bytes(24)
        self.assertEqual(wxgf_still_stream(compact,None),red)
        self.assertIsNone(wxgf_still_stream(compact[:-1],None))
        def planes(mask):
            header=bytes.fromhex('777867661200020060003f0000000000821003020200010602020050')
            pair=size(len(mask))+mask+size(len(red))+red
            return header+bytes(1)+size(8+len(pair))+bytes(3)+pair
        with tempfile.TemporaryDirectory() as t:
            p=Path(t)/'a.wxgf'
            p.write_bytes(bytes(2048))
            self.assertEqual(video_check(p,self.ffmpeg,self.ffprobe)[1],'VIDEO_EMPTY_PLACEHOLDER')
            for data in (planes(red),planes(white)[:-1]):
                p.write_bytes(data)
                self.assertEqual(save_wxgf_still(p,None,self.ffmpeg)[1],'MEDIA_DECODE_FAILED')
            p.write_bytes(planes(white))
            self.assertIsNone(save_wxgf_still(p,None,self.ffmpeg)[1])

    def test_wxgf_single_length_prefixed_stream_and_icc(self):
        from full_media import save_wxgf_still
        self.video_required()
        # A length near 80 KiB creates a false Annex B prefix in the size fields.
        stream=subprocess.check_output([self.ffmpeg,'-v','error','-f','lavfi','-i',
            'testsrc2=s=96x64:r=1:d=1','-frames:v','1','-c:v','libx265','-x265-params',
            'log-level=error:pools=1','-f','hevc','pipe:1'],timeout=30)
        # Use an HEVC filler-data unit so encoder bitrate changes cannot remove the collision.
        stream+=b'\0\0\0\1\x4c\1'+b'\xff'*(82000-len(stream)-7)+b'\x80'
        self.assertEqual(len(stream),82000)
        expected=subprocess.check_output([self.ffmpeg,'-v','error','-f','hevc','-i','pipe:0',
            '-pix_fmt','rgb24','-f','rawvideo','pipe:1'],input=stream,timeout=30)
        for size in (0,117,554):
            with self.subTest(profile=size),tempfile.TemporaryDirectory() as t:
                profile=(b'\xff\xe2'+(size-2).to_bytes(2,'big')+b'ICC_PROFILE\0'+
                         b'\x00\x00\x00\x01'+bytes(size-20)) if size else b''
                p=Path(t)/'sample.wxgf'
                p.write_bytes(self.wxgf_envelope(stream,profile))
                reader=SimpleNamespace(_extract_hevc=lambda d:d[d.index(b'\0\0\0\1'):])
                result,reason=save_wxgf_still(p,reader,self.ffmpeg)
                self.assertIsNone(reason)
                with Image.open(result) as im:
                    self.assertEqual((im.format,im.mode,im.tobytes()),('PNG','RGB',expected))

    def test_wxgf_reject_inconsistent_or_ambiguous_envelope(self):
        from full_media import save_wxgf_still
        vps=b'\0\0\0\1\x40\1'
        payload=vps+bytes(82000)
        data=self.wxgf_envelope(payload)
        reader=SimpleNamespace(_extract_hevc=lambda d:d[d.index(b'\0\0\0\1'):])
        cases=[data[:-1],data+b'x',data[:37]+b'\0'+data[38:],
               data[:41]+b'\0'+data[42:],self.wxgf_envelope(payload*2),
               self.wxgf_envelope(payload,b'not-an-icc-profile'),
               self.wxgf_envelope(payload[6:]),data[:23]+b'\2'+data[24:]]
        with tempfile.TemporaryDirectory() as t,patch('full_media.subprocess.run') as run:
            p=Path(t)/'bad.wxgf'
            for bad in cases:
                p.write_bytes(bad)
                self.assertEqual(save_wxgf_still(p,reader,'ffmpeg'),(None,'MEDIA_DECODE_FAILED'))
            self.assertEqual(run.call_count,0)

    def test_wxgf_png_roundtrip_and_reject_animation(self):
        from full_media import save_wxgf_still
        self.video_required()
        # Isolate the container boundary. Use a real HEVC stream for the decoder.
        for count in (1,2):
            with tempfile.TemporaryDirectory() as t:
                p=Path(t)/'in.wxgf'
                stream=subprocess.check_output([self.ffmpeg,'-v','error','-f','lavfi','-i','testsrc2=s=96x64:r=2:d=1','-frames:v',str(count),'-c:v','libx265','-x265-params','log-level=error:pools=1','-f','hevc','pipe:1'],timeout=30)
                p.write_bytes(b'wxgf'+stream)
                reader=SimpleNamespace(_extract_hevc=lambda data:data[4:])
                result,reason=save_wxgf_still(p,reader,self.ffmpeg)
                if count==2:
                    self.assertIsNone(result)
                    self.assertEqual(reason,'MEDIA_DECODE_FAILED')
                    continue
                self.assertIsNone(reason)
                rgb=subprocess.check_output([self.ffmpeg,'-v','error','-f','hevc','-i','pipe:0','-pix_fmt','rgb24','-f','rawvideo','pipe:1'],input=stream,timeout=30)
                with Image.open(result) as im:self.assertEqual((im.format,im.tobytes()),('PNG',rgb))
    def test_invalid_wxgf_never_accepted_as_original_or_thumb(self):
        def native(*args,**kw):
            p=Path(kw['save_dir'])/'broken.wxgf';p.write_bytes(b'wxgf');return str(p)
        self.tiers={'mid':1,'thumb':1}
        self.adapter.media.download_native_mid=native
        self.adapter.media._extract_hevc=lambda data:None
        self.c.save_policy(MediaPolicy('all'))
        self.assertEqual(self.runpage('image')['pending_reasons'],{'MEDIA_DECODE_FAILED':1})
        self.assertEqual(self.calls,[])
    def allow(self): self.c.save_policy(MediaPolicy('local_high','prefer_high'))
    def video_required(self):
        if not self.video.exists(): self.skipTest('ffmpeg unavailable')
    def test_default_strict_attempts_image_without_archiving(self):
        r=self.runpage('image');self.assertEqual(r['counts'],{'pending':1});self.assertEqual(r['pending_reasons'],{'IMAGE_ORIGINAL_UNCONFIRMED':1});self.assertEqual(self.calls,[('image','original','private-shard')]);self.assertEqual(self.metrics['image_decoded'],1)
    def test_default_strict_attempts_video_without_archiving(self):
        self.video_required();r=self.runpage('video');self.assertEqual(r['pending_reasons'],{'VIDEO_HIGH_QUALITY_UNCONFIRMED':1});self.assertEqual(self.metrics['video_decoded'],1)
    def test_real_synthetic_mixed_archive_replay(self):
        self.video_required();self.allow();a=self.runpage(*self.ms);self.assertEqual(a['counts'],{'archived':3});self.assertEqual(a['state']['files'],3);self.assertEqual(a['state']['quality_upgrade_candidates'],2);self.assertFalse(a['cursor_committed']);self.assertNotIn('private',json.dumps(a));self.assertEqual(len(self.calls),3)
        for ext,folder in [('jpg','图片'),('mp4','视频'),('zip','文件')]:self.assertIn(folder,next((self.path/'archive').rglob('*.'+ext)).parts)
        b=self.runpage(*self.ms);self.assertEqual(b['counts'],{'already_archived':3});self.assertEqual(len(self.calls),3)
    def test_policy_persists_and_existing_p2_database_reused(self):
        self.c.close();old=ConfiguredCollector(self.path,self.r,'private-wxid');old.close();self.c=FullMediaCollector(self.path,self.r,'private-wxid');self.assertEqual(self.c.policy,MediaPolicy());self.allow();self.runpage('image');self.c.close();self.c=FullMediaCollector(self.path,self.store.list()[0],'private-wxid');self.assertEqual(self.c.policy,MediaPolicy('local_high','prefer_high'));self.assertEqual(self.runpage('image')['counts'],{'already_archived':1})
    def test_existing_p2_archive_and_pending_migrate_without_reset(self):
        from collection_pilot import attachment
        self.c.close();old=ConfiguredCollector(self.path,self.r,'private-wxid')
        try:
            a=run_configured(old,self.r,Page(tuple(self.ms.values()),'SHORT_PAGE'),lambda m,s:attachment(self.adapter,m,s));self.assertEqual(a['counts'],{'pending':2,'archived':1})
        finally:old.close()
        self.c=FullMediaCollector(self.path,self.r,'private-wxid');self.allow();self.video_required();self.calls.clear()
        a=self.runpage(*self.ms);self.assertEqual(a['counts'],{'archived':2,'already_archived':1});self.assertEqual(a['state']['files'],3);self.assertEqual(len(self.calls),2)
    def test_p2_pending_reprocessed(self):
        self.runpage('image');self.allow();self.assertEqual(self.runpage('image')['counts'],{'archived':1})
    def test_mid_fallback_and_quality(self):
        self.allow();self.tiers={'mid':1,'thumb':1};a=self.runpage('image');self.assertEqual(a['state']['archived_quality'],{'image_mid_cache_decoded':1});self.assertEqual(self.calls,[('image','mid','private-shard')])
    def test_invalid_original_fallback(self):
        self.allow();orig=self.get_image
        def get(*a,**kw):
            p=Path(orig(*a,**kw));
            if kw['tier']=='original':p.write_bytes(b'bad')
            return str(p)
        self.adapter.media.download_image=get;a=self.runpage('image');self.assertEqual(a['state']['archived_quality'],{'image_mid_cache_decoded':1});self.assertEqual(self.metrics['image_decode_rejected'],1)
    def test_thumbnail_explicit_only(self):
        self.allow();self.tiers={'thumb':1};self.assertEqual(self.runpage('image')['counts'],{'pending':1});self.assertEqual(self.calls,[]);self.c.save_policy(MediaPolicy('all','prefer_high'));self.assertEqual(self.runpage('image')['state']['archived_quality'],{'image_thumbnail_decoded':1})
    def test_link_exclusion_clears_pending(self):
        r=self.raw[3];r['local_type']=(5<<32)|49;r['content']='';self.assertEqual(self.runpage('file_candidate')['counts'],{'pending':1});r['content']='<msg><appmsg><type>5</type></appmsg></msg>';a=self.runpage('file_candidate');self.assertEqual(a['counts'],{'excluded':1});self.assertEqual(a['state']['items'],{'excluded':1});self.assertEqual(self.calls,[])
    def test_unknown_and_conflicting_types_stay_pending(self):
        self.raw[3]['content']='<msg><appmsg><type>57</type></appmsg></msg>';a=self.runpage('file_candidate');self.assertEqual(a['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1});self.assertEqual(self.calls,[])

    def merged(self,entries,count=1):
        self.raw[3].update(local_type=(19<<32)|49,content=(
            '<msg><appmsg><type>19</type><recorditem><![CDATA[<recordinfo>'
            f'<datalist count="{count}">{entries}</datalist></recordinfo>]]></recorditem></appmsg></msg>'))

    def test_nested_media_links_use_message_origin_not_forward_cache(self):
        from scan_cli import forward_index
        from scan_recovery import RecoveryCollector,execute_scan
        parent=self.ms['file_candidate']
        src=replace(self.ms['image'],create_time=parent.create_time-40)
        data=self.image.read_bytes()
        digest=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1].update(create_time=src.create_time,server_id=8765,
            content=f'<msg><img hdlength="{len(data)}" md5="{digest}" originsourcemd5="{digest}"/></msg>')
        entry=('<dataitem datatype="2"><datasize>123</datasize>'
               f'<srcMsgCreateTime>{src.create_time-4}</srcMsgCreateTime>'
               '<fromnewmsgid>8765</fromnewmsgid></dataitem>')
        nested=entry
        for _ in range(2):
            nested='<dataitem datatype="17"><recordxml><recordinfo><datalist count="1">'+nested+'</datalist></recordinfo></recordxml></dataitem>'
        self.merged(entry+nested,2)
        self.c.close()
        self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        self.c.r4d_ledger=True
        page=Page((parent,src),'SHORT_PAGE')
        sources=forward_index(self.r,page)
        def read(m,p):return extract_media(self.adapter,m,p,self.c.policy,forward_sources=sources)
        def run():return execute_scan(self.c,self.r,self.adapter,page,read,upgrade=False)
        for bad in (8764,0,None):
            self.raw[1]['server_id']=bad
            with tempfile.TemporaryDirectory() as d:
                self.assertEqual(read(parent,Path(d)).status,'pending')
        self.raw[1]['server_id']=8765
        result=run()
        self.assertEqual(result['linked_forward_entries'],2)
        self.assertEqual(result['state']['files'],1)
        body,=self.c.db.execute('SELECT body FROM r4d_source_versions WHERE local_id=3').fetchone()
        self.assertEqual([v['position'] for v in json.loads(body)['forward_entries']],[[1],[2,1,1]])
        self.assertEqual(run()['counts'],{'already_archived':2})

    def test_same_second_image_reuses_only_verified_content(self):
        from scan_recovery import RecoveryCollector,SourceFiles,execute_scan
        first=replace(self.ms['image'],sender='one')
        second=replace(first,local_id=4,sort_seq=4)
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1].update(create_time=first.create_time,content=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>')
        self.raw[4]=dict(self.raw[1],local_id=4,sort_seq=4)
        page=Page((first,second),'SHORT_PAGE')
        self.c.close()
        self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        self.c.r4d_ledger=True
        sources=SourceFiles(self.c,self.adapter,page)
        def read(m,p):return extract_media(self.adapter,m,p,self.c.policy,source_files=sources,metrics=self.metrics)
        result=execute_scan(self.c,self.r,self.adapter,page,read,upgrade=False)
        self.assertEqual(self.metrics.get('image_repeat_verified'),1)
        self.assertEqual(result['state']['files'],1)
        self.assertEqual(self.c.db.execute("SELECT COUNT(*) FROM items WHERE state='archived'").fetchone()[0],2)
        self.raw[4]['content']=self.raw[4]['content'].replace(h,'2'*32)
        self.assertIsNone(sources.repeated_image(second,self.raw[4],self.root,self.c.policy))

    def test_archived_match_outside_three_seconds_requires_same_sender_and_digest(self):
        from scan_recovery import RecoveryCollector,SourceFiles,execute_scan
        first=replace(self.ms['image'],sender='one')
        later=replace(first,local_id=4,sort_seq=4,create_time=first.create_time+600)
        data=self.image.read_bytes()
        h=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1].update(create_time=first.create_time,content=f'<msg><img hdlength="{len(data)}" md5="{h}" originsourcemd5="{h}"/></msg>')
        self.raw[4]=dict(self.raw[1],local_id=4,sort_seq=4,create_time=later.create_time)
        self.c.close()
        self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        self.c.r4d_ledger=True
        execute_scan(self.c,self.r,self.adapter,Page((first,),'SHORT_PAGE'),self.extract,upgrade=False)
        def probe(m):
            sources=SourceFiles(self.c,self.adapter,Page((first,m),'SHORT_PAGE'))
            return sources.repeated_image(m,self.raw[4],self.root,self.c.policy)
        self.assertIsNotNone(probe(later))
        self.assertIsNone(probe(replace(later,sender='other')))
        self.raw[4]['content']=self.raw[4]['content'].replace(h,'1'*32)
        self.assertIsNone(probe(later))

    def test_rejection_is_bound_to_full_frame_and_position(self):
        from scan_cli import rejected_image_key
        frame=SimpleNamespace(shape=(2,2),tobytes=lambda:b'abcd')
        rejected={rejected_image_key(frame,(4,5))}
        self.assertIn(rejected_image_key(frame,(4,5)),rejected)
        self.assertNotIn(rejected_image_key(frame,(4,6)),rejected)
        frame.tobytes=lambda:b'abce'
        self.assertNotIn(rejected_image_key(frame,(4,5)),rejected)

    def test_mid_probe_failure_does_not_repeat_or_poison_next_request(self):
        from adapter import AdapterError
        h=hashlib.md5(self.image.read_bytes(),usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{self.image.stat().st_size}" md5="{h}" originsourcemd5="{h}"/></msg>'
        self.tiers={'mid':1}
        def broken(*args,**kw):
            self.calls.append('broken')
            raise AdapterError('IMAGE_READ_TIMEOUT')
        self.adapter.media.download_image=broken
        with tempfile.TemporaryDirectory() as d:
            r=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy('local_high'),metrics=self.metrics)
            self.assertEqual(r.reason,'IMAGE_READ_TIMEOUT')
            self.assertEqual(self.calls,['broken'])
            self.assertEqual(self.metrics['image_repeated_failure_avoided'],1)
        self.adapter.media.download_image=self.get_image
        with tempfile.TemporaryDirectory() as d:
            r=extract_media(self.adapter,self.ms['image'],Path(d),MediaPolicy('local_high'))
            self.assertEqual(r.status,'local_media_verified')

    def test_truncated_card_requires_unique_earlier_parent(self):
        from full_media import ForwardFile,expanded_records
        parent=self.ms['file_candidate']
        earlier=replace(parent,sort_seq=2,local_id=6,create_time=parent.create_time-3)
        marker=ForwardFile('',0,earlier.create_time,91,'',(2,2),'record')
        child=ForwardFile('',20,earlier.create_time-5,42,'',(2,1),'video')
        self.raw[6]=dict(self.raw[3],local_id=6,sort_seq=2,create_time=earlier.create_time,server_id=91)
        def walk(rows):
            return expanded_records(self.adapter,parent,[marker],{earlier.create_time:rows})
        with patch('full_media._classify_app',return_value=({'classification':'forward_file'},[child])):
            self.assertEqual(walk([earlier]),[replace(child,position=(2,2,1))])
            for rows in ([],[earlier,earlier],[replace(earlier,chat='wrong')]):
                self.assertIsNone(walk(rows))
            self.raw[6]['server_id']=92
            self.assertIsNone(walk([earlier]))

    def test_card_only_peer_reopen_and_publish(self):
        from scan_cli import forward_index
        from scan_recovery import RecoveryCollector,execute_scan
        from full_media import IMAGE_EXACT
        from retry_schedule import RetrySchedule
        from target_publish import publish
        from history_watermark import audit_receipts
        parent=self.ms['file_candidate']
        remote=replace(self.ms['image'],account='source',chat='foreign',create_time=parent.create_time-60)
        page=Page((parent,),'SHORT_PAGE')
        data=self.image.read_bytes()
        spec=len(data),hashlib.md5(data,usedforsecurity=False).hexdigest()
        entry=('<dataitem datatype="2"><datasize>123</datasize>'
               f'<srcMsgCreateTime>{remote.create_time}</srcMsgCreateTime>'
               '<fromnewmsgid>8765</fromnewmsgid></dataitem>')
        self.merged(entry*2,2)
        self.c.close()
        calls=[]
        def lookup():return {('image','8765'):(remote.create_time,spec)}
        def fetch(m,ref):
            calls.append(m)
            if len(calls)==1:raise ConnectionError()
            return Result('local_media_verified',IMAGE_EXACT,str(self.image),hashlib.sha256(data).hexdigest(),
                          len(data),original_name='photo.jpg')
        lookup.messages={('image','8765'):remote}
        lookup.fetch=fetch
        def run(now):
            self.c=RecoveryCollector(self.path,self.r,'private-wxid')
            self.c.r4d_ledger=True
            idx=forward_index(self.r,page,lookup)
            def read(m,p):return extract_media(self.adapter,m,p,self.c.policy,forward_sources=idx)
            return execute_scan(self.c,self.r,self.adapter,page,read,upgrade=False,schedule=RetrySchedule(self.c,now=now))
        self.assertEqual(run(10)['counts'],{'pending':1})
        self.c.close()
        self.assertEqual(run(39)['deferred'],{'pending':1})
        self.c.close()
        self.assertEqual(run(40)['linked_forward_entries'],2)
        self.assertEqual(calls,[remote,remote])
        target=self.root.parent/'delivery'
        target.mkdir()
        for _ in range(2):
            publish(self.root,self.path,self.r,destination=target,approved=True,ledger=True)
            self.assertEqual([p.read_bytes() for p in target.rglob('*') if p.is_file()],[data])
        self.c.db.execute('BEGIN')
        audit_receipts(self.c.db,self.r,page,self.c.policy)
        self.c.db.rollback()
        self.assertEqual(self.c.db.execute('SELECT account,chat FROM items').fetchall(),[(parent.account,parent.chat)])

    def test_card_checkpoint_reuse_and_wrong_bytes_rejected(self):
        from scan_recovery import RecoveryCollector
        from full_media import ForwardFile,ForwardLinks,IMAGE_EXACT
        self.c.close()
        self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        m=self.ms['file_candidate']
        src=replace(self.ms['image'],account='other',chat='other-chat')
        data=self.image.read_bytes()
        md5=hashlib.md5(data,usedforsecurity=False).hexdigest()
        ref=ForwardFile('',len(data),src.create_time,123,md5,(1,),'image')
        other=replace(ref,server_id=124,position=(2,))
        calls=[]
        def fetch(source,item):
            calls.append(item.server_id)
            if item==other:raise TimeoutError()
            return Result('local_media_verified',IMAGE_EXACT,str(self.image),hashlib.sha256(data).hexdigest(),
                          len(data),original_name='a.jpg')
        group=ForwardLinks(((src,ref),(replace(src,local_id=2),other)),fetch)
        for _ in range(2):
            self.assertIsNone(self.c.peer_originals(self.r,m,group))
            self.c.close()
            self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        self.assertEqual(calls,[123,124,124])
        wrong=replace(ref,md5='a'*32)
        self.assertIsNone(self.c.peer_originals(self.r,m,ForwardLinks(((src,wrong),),fetch)))
        self.assertEqual(calls[-1],123)
        self.assertEqual(self.c.db.execute('SELECT count(*) FROM items').fetchone(),(0,))

    def test_transient_read_then_reopen(self):
        from scan_recovery import RecoveryCollector,execute_scan
        from retry_schedule import RetrySchedule
        from collection_pilot import pending
        self.c.close()
        page=Page((self.ms['image'],),'SHORT_PAGE')
        data=self.image.read_bytes()
        md5=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img hdlength="{len(data)}" md5="{md5}" originsourcemd5="{md5}"/></msg>'
        for now in (10,39,40):
            self.c=RecoveryCollector(self.path,self.r,'private-wxid')
            def read(m,p):
                if now==10:return pending('UPSTREAM_CALL_FAILED')
                if now==39:self.fail('cooldown')
                return extract_media(self.adapter,m,p,self.c.policy)
            result=execute_scan(self.c,self.r,self.adapter,page,read,schedule=RetrySchedule(self.c,now=now),upgrade=False)
            if now<40:self.c.close()
        self.assertEqual(result['retry_outcome'],{'previous':1,'archived':1})

    def test_forward_peer_scope_and_ambiguity(self):
        from full_media import ForwardFile,reference_source
        from scan_cli import ForwardIndex
        parent=self.ms['file_candidate']
        src=replace(self.ms['image'],create_time=parent.create_time-2)
        ref=ForwardFile('',10,src.create_time-30,17,'',(1,),'image')
        spec=(400,'a'*32)
        self.raw[1].update(create_time=src.create_time,content=f'<msg><img hdlength="400" md5="{spec[1]}"/></msg>')
        for when,rows,ok in [(ref.sent,[src],True),(ref.sent+6,[src],False),(ref.sent,[src,src],False),
                              (ref.sent,[replace(src,chat='elsewhere')],False)]:
            idx=ForwardIndex(lambda:{('image','17'):(when,spec)})
            idx[src.create_time]=rows
            self.assertEqual(bool(reference_source(self.adapter,parent,ref,idx)),ok)

    def test_nested_repeated_media_retains_every_position(self):
        from full_media import ForwardFile,referenced_file
        first=ForwardFile('',500,100,77,'',(1,),'image')
        copies=[first,replace(first,size=25,md5='d'*32,position=(2,1,1,2,1))]
        with patch('full_media.reference_source',return_value=(self.ms['image'],{},(700,'a'*32))) as resolve:
            result=referenced_file(self.adapter,self.ms['file_candidate'],copies,{},self.path)
            self.assertEqual(resolve.call_count,1)
            self.assertEqual([(r.position,r.size,r.md5) for _,r in result.links],
                             [((1,),700,'a'*32),((2,1,1,2,1),700,'a'*32)])
            for change in (dict(server_id=78),dict(sent=101),dict(kind='video')):
                resolve.reset_mock()
                referenced_file(self.adapter,self.ms['file_candidate'],[first,replace(copies[1],**change)],{},self.path)
                self.assertEqual(resolve.call_count,2)

    def test_ambiguous_media_source_and_non_original_rejected(self):
        from full_media import ForwardFile,reference_source
        parent=self.ms['file_candidate']
        first=replace(self.ms['image'],create_time=parent.create_time-4)
        second=replace(first,local_id=2,sort_seq=2)
        ref=ForwardFile('',500,first.create_time,12,'',(1,),'image')
        for i in (1,2):
            self.raw[i].update(local_type=3,create_time=first.create_time,server_id=12,
                content='<msg><img hdlength="1000" md5="'+'a'*32+'"/></msg>')
        def match(*items):
            return reference_source(self.adapter,parent,ref,{first.create_time:items})
        self.assertIsNone(match(first,second))
        self.assertIsNone(match(replace(first,chat='outside')))
        self.assertIsNone(match(replace(first,account='outside')))
        self.assertIsNone(match(replace(first,kind='video')))
        self.assertEqual(match(first)[2],(1000,'a'*32))
        self.raw[1]['content']='<msg><img length="500"/></msg>'
        self.assertIsNone(match(first))

    def linked_file(self):
        forwarded=self.ms['file_candidate']
        original=replace(forwarded,local_id=4,sort_seq=0,create_time=forwarded.create_time-30)
        self.raw[4]=dict(self.raw[3],local_id=4,sort_seq=0,create_time=original.create_time,server_id=4567)
        entry=('<dataitem datatype="8"><datatitle>private.zip</datatitle><datafmt>zip</datafmt>'
               f'<datasize>{len(self.data)}</datasize><srcMsgCreateTime>{original.create_time}</srcMsgCreateTime>'
               '<fromnewmsgid>4567</fromnewmsgid></dataitem>')
        self.merged('<dataitem datatype="1"><datadesc>test</datadesc></dataitem>'+entry,2)
        return forwarded,original,entry

    def test_merged_reference_archived_twice_one_blob(self):
        from scan_cli import forward_index
        from full_media import FORWARDED_FILE
        from target_publish import allowed
        forwarded,original,_=self.linked_file()
        page=Page((forwarded,original),'SHORT_PAGE')
        sources=forward_index(self.r,page)
        def read(m,p):return extract_media(self.adapter,m,p,self.c.policy,forward_sources=sources)
        self.c.r4d_ledger=True
        first=run_configured(self.c,self.r,page,read)
        self.assertEqual(first['counts'],{'archived':1,'duplicate':1})
        self.assertEqual(first['state']['files'],1)
        self.assertEqual(self.c.db.execute('select count(*),count(distinct digest) from r4d_source_versions').fetchone(),(2,1))
        self.assertEqual(first['state']['archived_quality'][FORWARDED_FILE],1)
        self.assertTrue(allowed(FORWARDED_FILE,self.c.policy,['file']))
        self.assertFalse(allowed(FORWARDED_FILE,self.c.policy,['image']))
        self.assertEqual(run_configured(self.c,self.r,page,read)['counts'],{'already_archived':2})
        self.assertEqual(len(self.calls),2)

    def test_merged_reference_refuses_mismatched_group_identity_and_ambiguous_source(self):
        forwarded,original,_=self.linked_file()
        other=replace(original,local_id=5)
        self.raw[5]=dict(self.raw[4],local_id=5)
        for matches in ([],[replace(original,account='elsewhere')],[replace(original,chat='other@chatroom')],
                        [replace(original,sort_seq=99)],[original,other]):
            with tempfile.TemporaryDirectory() as d:
                result=extract_media(self.adapter,forwarded,Path(d),self.c.policy,forward_sources={original.create_time:matches})
                self.assertEqual(result.reason,'MERGED_FILE_SOURCE_UNCONFIRMED')
        self.assertFalse(self.calls)

    def test_merged_reference_requires_matching_metadata_and_verified_payload(self):
        from full_media import app_type_evidence
        forwarded,original,entry=self.linked_file()
        def read():
            with tempfile.TemporaryDirectory() as d:
                return extract_media(self.adapter,forwarded,Path(d),self.c.policy,forward_sources={original.create_time:[original]})
        for changed in (entry.replace('4567','4568'),entry.replace('private.zip','same.zip'),
                        entry.replace('<datasize>','<datasize>2'),entry.replace('</dataitem>','<fullmd5>'+'0'*32+'</fullmd5></dataitem>')):
            self.merged(changed)
            self.assertEqual(read().reason,'MERGED_FILE_SOURCE_UNCONFIRMED')
        self.assertFalse(self.calls)
        self.merged(entry)
        report=app_type_evidence(self.adapter,self.raw[3])
        self.assertEqual(report,{'classification':'forward_file','wrapped':19,'xml_types':[19]})
        self.data=b'X'*len(self.data)
        self.assertEqual(read().reason,'MESSAGE_METADATA_MISMATCH')

    def test_merged_contradictory_entries_never_partially_saved(self):
        forwarded,original,entry=self.linked_file()
        for body in (entry+'<dataitem datatype="8"/>',entry+'<dataitem datatype="2"/>'):
            self.merged(body,2)
            self.assertEqual(app_kind(self.adapter,self.raw[3]),'record_unknown')
        self.merged(entry)
        self.raw[3]['compress_content']=self.raw[3]['content'].replace('4567','5678')
        self.assertEqual(app_kind(self.adapter,self.raw[3]),'record_unknown')
        self.assertFalse(self.calls)

    def multi(self,same_name=False):
        from scan_recovery import RecoveryCollector,execute_scan
        from scan_cli import forward_index
        parent,first,entry=self.linked_file()
        second=replace(first,local_id=5,sort_seq=1)
        self.raw[5]=dict(self.raw[4],server_id=4568,local_id=5,sort_seq=1)
        name='private.zip' if same_name else 'second.zip'
        self.payloads={4:self.data,5:b'Z'*len(self.data)}
        second_info=(name,len(self.data),hashlib.md5(self.payloads[5],usedforsecurity=False).hexdigest())
        self.adapter.media._file_info=lambda row: self.info if row['local_id']==4 else second_info
        def download(chat,lid,**kw):
            self.calls.append(lid)
            path=Path(kw['save_dir'])/'fixture.zip'
            path.write_bytes(self.payloads[lid])
            return str(path)
        self.adapter.media.download_file=download
        other=entry.replace('4567','4568').replace('private.zip',name)
        nested='<dataitem datatype="17"><recordxml><recordinfo><datalist count="2">'+other+entry+'</datalist></recordinfo></recordxml></dataitem>'
        self.merged(entry+nested,2)
        self.c.close()
        self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        self.c.r4d_ledger=True
        def run(messages=(parent,first,second)):
            page=Page(messages,'SHORT_PAGE')
            sources=forward_index(self.r,page)
            def read(m,p):return extract_media(self.adapter,m,p,self.c.policy,forward_sources=sources)
            return execute_scan(self.c,self.r,self.adapter,page,read,upgrade=False)
        return run,parent,first,second

    def test_nested_repeated_positions_pagination_and_content_dedupe(self):
        from r4d_archive import list_records
        run,parent,first,second=self.multi()
        result=run()
        self.assertEqual(result['counts'],{'duplicate':1,'archived':2})
        self.assertEqual(result['pending_reasons'],{})
        self.assertEqual(result['state']['files'],2)
        self.assertEqual(run((second,first,parent))['counts'],{'already_archived':3})
        self.assertEqual(self.calls,[4,5])
        pages=[list_records(self.path,self.r,offset=i,limit=1,kind_filter='file') for i in range(4)]
        self.assertTrue(all(p['total']==p['unfiltered_total']==4 for p in pages))
        linked=[p['rows'][0] for p in pages if p['rows'][0]['archive_state']=='linked']
        self.assertEqual(len({x['digest'] for x in linked}),2)
        self.assertTrue(all(len(x['versions'])==1 and x['versions'][0]['digest']==x['digest'] for x in linked))
        entries=[e for x in linked for e in x['versions'][0]['source']['forward_entries']]
        self.assertEqual(sorted(e['position'] for e in entries),[[1],[2,1],[2,2]])
        self.assertEqual(list_records(self.path,self.r,query='second.zip')['total'],2)

    def test_nested_same_name_same_size_distinct_contents(self):
        from target_publish import publish
        run,*_=self.multi(same_name=True)
        self.assertEqual(run()['state']['files'],2)
        self.assertEqual(self.c.db.execute('SELECT count(distinct digest) FROM r4d_source_versions WHERE local_id=3').fetchone(),(2,))
        target=self.root.parent/'publish'
        target.mkdir()
        opts=dict(destination=target,approved=True,ledger=True)
        self.assertEqual(publish(self.root,self.path,self.r,**opts)['counts'],{'published':2})
        self.assertEqual({p.read_bytes() for p in target.rglob('*.zip')},set(self.payloads.values()))
        self.assertEqual(publish(self.root,self.path,self.r,**opts)['counts'],{'history_skipped':2})

    def test_nested_sources_across_batches(self):
        run,parent,first,second=self.multi()
        padding=[]
        for lid in range(10,69):
            padding.append(replace(parent,local_id=lid,sort_seq=lid))
            self.raw[lid]=dict(self.raw[3],local_id=lid,sort_seq=lid,local_type=(5<<32)|49,
                               content='<appmsg><type>5</type></appmsg>')
        result=run((parent,*padding,first,second))
        self.assertEqual(result['counts'],{'duplicate':1,'excluded':59,'archived':2})
        self.assertEqual(result['linked_forward_entries'],3)
        self.assertEqual(result['processed'],62)
        self.assertEqual(result['status'],'COMPLETE_OBSERVED')

    def test_nested_missing_or_corrupt_then_retry(self):
        run,parent,first,second=self.multi()
        missing=run((parent,first))
        self.assertEqual(missing['pending_reasons'],{'MERGED_FILE_SOURCE_UNCONFIRMED':1})
        good=self.payloads[5]
        self.payloads[5]=self.data
        corrupt=run()
        self.assertEqual(corrupt['pending_reasons'],{'MERGED_FILE_SOURCE_UNCONFIRMED':1,'MESSAGE_METADATA_MISMATCH':1})
        self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_source_versions WHERE local_id=3').fetchone(),(0,))
        self.payloads[5]=good
        self.assertEqual(run()['counts'],{'duplicate':1,'already_archived':1,'archived':1})

    def test_nested_rollback_on_second_link_and_resume(self):
        import sqlite3
        from r4d_archive import init
        run,*_=self.multi()
        db=self.c.db
        init(db)
        db.execute("""CREATE TEMP TRIGGER fail_link BEFORE INSERT ON r4d_source_versions
            WHEN NEW.local_id=3 AND EXISTS(SELECT 1 FROM r4d_source_versions WHERE local_id=3)
            BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        with self.assertRaises(sqlite3.IntegrityError):run()
        self.assertEqual(db.execute('SELECT count(*) FROM r4d_source_versions WHERE local_id=3').fetchone(),(0,))
        self.assertEqual(db.execute('SELECT state FROM items WHERE local_id=3').fetchone(),('pending',))
        db.execute('DROP TRIGGER fail_link')
        self.assertEqual(run()['counts'],{'duplicate':1,'already_archived':2})
        self.assertEqual(self.calls,[4,5])

    def test_nested_bounds_and_escaped_xml(self):
        from html import escape
        _,_,entry=self.linked_file()
        def tree(body):return '<recordinfo><datalist count="1">'+body+'</datalist></recordinfo>'
        def nest(body):return '<dataitem datatype="17"><recordxml>'+body+'</recordxml></dataitem>'
        self.merged(nest(escape(tree(entry))))
        self.assertEqual(app_kind(self.adapter,self.raw[3]),'forward_file')
        deep=entry
        for _ in range(5):deep=nest(tree(deep))
        for body,n in [(deep,1),(entry*65,65),(nest(tree(entry)+tree(entry)),1),
                       (nest(escape('<!DOCTYPE x>'+tree(entry))),1),
                       (nest(tree(entry).replace('count="1"','count="2"')),1)]:
            self.merged(body,n)
            self.assertEqual(app_kind(self.adapter,self.raw[3]),'record_unknown')
        self.assertFalse(self.calls)

    def test_merged_reference_respects_date_and_kind_filters(self):
        from scan_cli import forward_index
        forwarded,original,_=self.linked_file()
        original=replace(original,create_time=forwarded.create_time-86400)
        page=Page((forwarded,original),'SHORT_PAGE')
        self.assertNotIn(original.create_time,forward_index(replace(self.r,start_date='2026-01-01'),page))
        self.assertFalse(forward_index(replace(self.r,kinds=('image',)),page))
    def test_merged_record_text_and_card_and_mixed_file(self):
        text='<dataitem datatype="1"><datadesc>fixture</datadesc></dataitem>'
        card='<dataitem datatype="19"><appbranditem><username>sample</username></appbranditem></dataitem>'
        self.merged(text*3+card,4)
        self.assertEqual(self.runpage('file_candidate')['counts'],{'excluded':1})
        self.merged(text+'<dataitem datatype="8"><datafmt>xlsx</datafmt></dataitem>',2)
        r=self.runpage('file_candidate')
        self.assertEqual(r['pending_reasons'],{'MERGED_RECORD_UNCONFIRMED':1})
        self.assertEqual(r['state']['files'],0)
        self.assertEqual(self.calls,[])

    def test_merged_record_incomplete_or_nested_remains_pending(self):
        for entries,n in [('',0),('<dataitem datatype="1"><datadesc>T</datadesc></dataitem>',2),
                          ('<dataitem datatype="19"><recordxml>nested</recordxml></dataitem>',1),
                          ('<dataitem datatype="1"><datadesc>T</datadesc><datasize>100</datasize></dataitem>',1),
                          ('<dataitem datatype="1"><datadesc>T</datadesc><dataitem datatype="8"/></dataitem>',1),
                          ('<dataitem datatype="53"/>',1),('<dataitem datatype="2"/>',1)]:
            self.merged(entries,n)
            with self.subTest(entries=entries):
                self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'MERGED_RECORD_UNCONFIRMED':1})
        self.assertFalse(self.calls)

    def test_phone_message_counts_omit_content_and_do_not_reread(self):
        from scan_cli import AttachmentCounts
        stats=AttachmentCounts()
        with patch.object(self.adapter.db,'get_message_row',wraps=self.adapter.db.get_message_row) as get:
            for subtype in (57,33,5,6,50,51,53,87):
                self.raw[3].update(local_type=(subtype<<32)|49,content=f'<appmsg><title>secret text</title><type>{subtype}</type></appmsg>')
                with tempfile.TemporaryDirectory() as d:
                    result=extract_media(self.adapter,self.ms['file_candidate'],Path(d),MediaPolicy(),attachment_observer=stats.observe)
                    self.assertEqual(result.status,'excluded' if subtype in (57,33,5) else 'message_metadata_verified' if subtype==6 else 'pending')
            self.assertEqual(get.call_count,8)
        self.assertEqual(stats.nonfiles,{'reply':1,'mini_program':1,'web_card':1})
        self.assertNotIn('secret text',repr(vars(stats)))
        self.assertEqual(len(self.calls),1)
    def test_attachment_metadata_unchanged(self):
        self.assertEqual(self.runpage('file_candidate')['state']['archived_quality'],{'attachment_message_md5_size':1})

    def test_structured_finder_shares_clear_pending_without_download(self):
        from scan_cli import AttachmentCounts
        cards={50:'<findernamecard><username>fixture</username><nickname>fixture</nickname></findernamecard>',
               51:'<finderFeed><objectId>123</objectId><username>fixture</username><mediaCount>1</mediaCount>'
                  '<mediaList><media><mediaType>4</mediaType><url>fixture</url></media></mediaList></finderFeed>',
               63:'<finderLive><finderLiveID>456</finderLiveID><finderUsername>fixture</finderUsername></finderLive>'}
        stats=AttachmentCounts()
        for subtype,body in cards.items():
            row=self.raw[3]
            row.update(local_type=(subtype<<32)|49,content=f'<appmsg><type>{subtype}</type></appmsg>')
            self.assertEqual(self.runpage('file_candidate')['counts'],{'pending':1})
            row['content']=f'<msg><appmsg><type>{subtype}</type>{body}<appattach><totallen>0</totallen></appattach></appmsg></msg>'
            def read(m,p):
                return extract_media(self.adapter,m,p,self.c.policy,attachment_observer=stats.observe)
            r=run_configured(self.c,self.r,Page((self.ms['file_candidate'],),'SHORT_PAGE'),read)
            self.assertEqual(r['state']['items'],{'excluded':1})
        self.assertFalse(self.calls)
        self.assertEqual(stats.nonfiles,{'finder_profile':1,'finder_post':1,'finder_live':1})
        self.assertNotIn('fixture',repr(vars(stats)))

    def test_finder_structural_conflicts_stay_pending(self):
        profile='<findernamecard><username>fixture</username><nickname>fixture</nickname></findernamecard>'
        for other in ('<appattach><attachid>blob</attachid></appattach>','<recorditem>body</recorditem>',
                      '<payload><appattach/></payload>',profile,'<finderLive/>','<fileext>pdf</fileext>'):
            self.raw[3].update(local_type=(50<<32)|49,content=f'<appmsg><type>50</type>{profile}{other}</appmsg>')
            self.assertEqual(self.runpage('file_candidate')['counts'],{'pending':1})
        self.raw[3].update(content=f'<appmsg><type>50</type>{profile}</appmsg>',compress_content='<appmsg><type>50</type></appmsg>')
        self.assertEqual(self.runpage('file_candidate')['counts'],{'pending':1})
        self.raw[3].update(local_type=49,compress_content='')
        self.assertEqual(self.runpage('file_candidate')['counts'],{'pending':1})
        self.assertFalse(self.calls)

    def test_unreadable_second_field_cannot_override_unknown(self):
        self.raw[3].update(compress_content=b'no decoder')
        self.assertEqual(self.runpage('file_candidate')['counts'],{'pending':1})
        self.assertFalse(self.calls)

    def test_preview_card_and_true_file_signals(self):
        import full_media as fm
        thumb='<cdnthumburl>preview</cdnthumburl><cdnthumbmd5>'+'a'*32+'</cdnthumbmd5>'
        for extra in ('','<fileext>pdf</fileext>','<attachid>id</attachid>','<totallen>900</totallen>','<recorditem/>','<filekey>key</filekey>'):
            xml='<appmsg><type>5</type><title>page</title><url>https://example.org/</url><appattach>'+thumb+extra+'</appattach></appmsg>'
            self.assertEqual(fm.preview_only(fm.ET.fromstring(xml),5),not extra)

    def test_solitaire_requires_matching_count_and_text_entries(self):
        from html import escape
        item='<i><u>fixture</u><s>text</s></i>'
        good='<solitaire><sid>fixture</sid><content><s>2</s>'+item*2+'</content></solitaire>'
        for content in (good,good.replace('<s>2','<s>3'),good.replace('</i>','<dataitem datatype="8"/></i>'),
                        good.replace('</content>','<recordxml/></content>'),'<solitaire/>','<!DOCTYPE x>'+good):
            xml='<appmsg><type>53</type><extinfo><solitaire_info>'+escape(content)+'</solitaire_info></extinfo></appmsg>'
            self.raw[3].update(local_type=(53<<32)|49,content=xml)
            self.assertEqual(self.runpage('file_candidate')['counts'],{'excluded' if content==good else 'pending':1})
        self.assertFalse(self.calls)

    def test_group_notice_only_exact_text_and_formatting_pair(self):
        from html import escape
        html=('<dataitem datatype="8" htmlid="example"><datafmt>.htm</datafmt><fullsize>31</fullsize>'
              '<fullmd5>'+'a'*32+'</fullmd5></dataitem>')
        plain='<dataitem datatype="1"><datadesc>hello</datadesc></dataitem>'
        notice=('<group_notice_item><announcement_id>ID</announcement_id><datalist count="2">'+html+plain+
                '</datalist></group_notice_item>')
        good=('<appmsg><type>87</type><announcement_id>ID</announcement_id><xmlpuretext>1</xmlpuretext>'
              '<textannouncement>hello</textannouncement><announcement>'+escape(notice)+'</announcement></appmsg>')
        for xml in (good,good.replace('.htm','.pdf'),good.replace('hello','other',1),good.replace('ID','wrong',1),
                    good.replace('xmlpuretext>1','xmlpuretext>0'),good.replace('htmlid','x'),
                    good.replace(escape(plain),escape(plain+html)),
                    good.replace(escape(html),escape(html.replace('</dataitem>','<datatitle>file.htm</datatitle></dataitem>'))),
                    good.replace('</appmsg>','<appattach><totallen>24</totallen></appattach></appmsg>')):
            self.raw[3].update(local_type=(87<<32)|49,content=xml)
            self.assertEqual(self.runpage('file_candidate')['counts'],{'excluded' if xml==good else 'pending':1})
        self.assertFalse(self.calls)

    def test_file_unavailable_corrupt_recovered_and_replayed(self):
        from scan_recovery import RecoveryCollector,execute_scan
        from retry_schedule import RetrySchedule
        from r4d_archive import list_records
        from target_publish import publish
        self.c.close()
        self.c=RecoveryCollector(self.path,self.r,'private-wxid')
        self.c.r4d_ledger=True
        page=Page((self.ms['file_candidate'],),'SHORT_PAGE')
        target=self.root.parent/'publish'
        target.mkdir()
        def retry(force):
            return execute_scan(self.c,self.r,self.adapter,page,self.extract,upgrade=False,
                                schedule=RetrySchedule(self.c,force=force,now=200))
        def write():
            return publish(self.root,self.path,self.r,destination=target,approved=True,ledger=True)
        good=self.data
        with patch.object(self.adapter.media,'download_file',return_value=None):
            self.assertEqual(retry(False)['pending_reasons'],{'MEDIA_NOT_AVAILABLE':1})
        self.assertEqual(retry(False)['deferred'],{'pending':1})
        self.data=b'X'*len(good)
        self.assertEqual(retry(True)['pending_reasons'],{'MESSAGE_METADATA_MISMATCH':1})
        item,=list_records(self.path,self.r,publication_filter='pending')['rows']
        self.assertEqual(item['pending_reason'],'MESSAGE_METADATA_MISMATCH')
        self.assertIsNotNone(item['sent_at'])
        self.assertEqual(write()['status'],'NO_ELIGIBLE_FILES')
        self.assertFalse(list(target.iterdir()))
        self.data=good
        self.assertEqual(retry(True)['retry_outcome'],{'previous':1,'archived':1})
        self.assertEqual(write()['counts'],{'published':1})
        self.assertEqual(retry(True)['counts'],{'already_archived':1})
        self.assertEqual(write()['counts'],{'history_skipped':1})
        file,=target.rglob('*.zip')
        self.assertEqual(file.read_bytes(),good)
        self.assertIsNone(list_records(self.path,self.r)['rows'][0]['pending_reason'])
        self.assertEqual(list_records(self.path,self.r,publication_filter='pending')['total'],0)
    def test_unknown_or_malformed_xml_never_uses_generic_file_metadata(self):
        self.raw[3]['local_type']=49
        for content in ('<appmsg><type>53</type></appmsg>','<msg><appmsg><type>6</type><type>5</type></appmsg></msg>',
                        '<appmsg><type>6</type>','<!DOCTYPE msg><msg/>'):
            self.raw[3]['content']=content
            self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1})
        self.assertFalse(self.calls)
    def test_real_file_metadata_still_required_with_absent_xml(self):
        self.raw[3]['content']=''
        self.assertEqual(self.runpage('file_candidate')['state']['archived_quality'],{'attachment_message_md5_size':1})
    def test_share_with_attachment_payload_is_never_silently_excluded(self):
        for t in (3,4,5,7,8,33,36,57):
            self.raw[3].update(local_type=(t<<32)|49,content=f'<appmsg><type>{t}</type><appattach><attachid>x</attachid></appattach></appmsg>')
            self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1})
        self.assertFalse(self.calls)
    def test_mini_program_thumbnail_after_pending_requires_unambiguous_card(self):
        thumb=('<totallen>0</totallen><attachid/><fileext/><emoticonmd5/>'
               '<cdnthumburl>preview</cdnthumburl><cdnthumbmd5>'+'a'*32+'</cdnthumbmd5>'
               '<cdnthumblength>24000</cdnthumblength><cdnthumbwidth>440</cdnthumbwidth>'
               '<cdnthumbheight>320</cdnthumbheight><cdnthumbaeskey>placeholder</cdnthumbaeskey>'
               '<aeskey>placeholder</aeskey><encryver>0</encryver>')
        card=('<msg><appmsg><type>33</type><weappinfo><username>test</username><pagepath>demo</pagepath>'
              '</weappinfo><appattach>'+thumb+'</appattach></appmsg></msg>')
        for bad in (card.replace('<attachid/>','<attachid>file</attachid>'),
                    card.replace('>0</totallen>','>123</totallen>'),
                    card.replace('<fileext/>','<fileext>pdf</fileext>'),
                    card.replace('>demo<','><'),card.replace('>440<','>0<'),
                    card.replace('</appattach>','<unknown>data</unknown></appattach>'),
                    card.replace('</appmsg>','<appattach/></appmsg>'),
                    card.replace('</appmsg>','<recorditem/></appmsg>'),
                    card.replace('</appmsg>','<filemd5>conflict</filemd5></appmsg>')):
            self.raw[3].update(local_type=(33<<32)|49,content=bad)
            self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1})
        self.raw[3].update(local_type=49,content=card)
        self.assertTrue(self.runpage('file_candidate')['pending_reasons'])
        self.raw[3].update(local_type=(33<<32)|49)
        result=self.runpage('file_candidate')
        self.assertEqual(result['counts'],{'excluded':1})
        self.assertFalse(result['pending_reasons'])
        self.assertFalse(self.calls)
    def test_duplicate_file_metadata_and_size_conflicts_then_repair(self):
        def xml(n):
            return f'<appmsg><type>6</type><appattach><totallen>{n}</totallen><filemd5>{self.info[2]}</filemd5></appattach></appmsg>'
        self.raw[3].update(content=xml(1),compress_content=xml(2))
        self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1})
        self.raw[3].pop('compress_content')
        self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'MESSAGE_METADATA_MISMATCH':1})
        self.assertFalse(self.calls)
        self.raw[3].update(content=xml(len(self.data)))
        self.assertEqual(self.runpage('file_candidate')['counts'],{'archived':1})
    def test_inconsistent_image_length_and_identity_never_gain_original_evidence(self):
        from full_media import original_evidence
        from xml.etree.ElementTree import fromstring
        self.assertEqual(original_evidence([fromstring('<img hdlength="1"/>')],self.image),'mismatch')
        self.assertEqual(original_evidence([fromstring(f'<img hdlength="{self.image.stat().st_size}"/>')],self.image),'tier')
        self.raw[1]['create_time']=1
        self.assertEqual(self.runpage('image')['pending_reasons'],{'SOURCE_IDENTITY_MISMATCH':1})
        self.assertFalse(self.calls)
    def test_attachment_bad_md5(self):
        self.info=('private.zip',len(self.data),'0'*32);self.assertEqual(self.runpage('file_candidate')['pending_reasons'],{'MESSAGE_METADATA_MISMATCH':1})
    def test_invalid_path_not_archived(self):
        self.allow();self.adapter.media.download_image=lambda *a,**kw:str(self.image);self.assertEqual(self.runpage('image')['pending_reasons'],{'UNSAFE_ARTIFACT_PATH':1})
    def test_source_identity_mismatch_no_download(self):
        self.allow();self.raw[1]['sort_seq']=123;self.assertEqual(self.runpage('image')['pending_reasons'],{'SOURCE_IDENTITY_MISMATCH':1});self.assertEqual(self.calls,[])
    def test_corrupt_image_rejected(self):
        p=Path(self.tmp.name)/'bad.jpg';p.write_bytes(self.image.read_bytes()[:100]);self.assertEqual(image_check(p)[1],'MEDIA_DECODE_FAILED')
    def test_trailing_jpeg_preserved(self):self.assertEqual(image_check(self.image),('.jpg',None))
    def test_video_validator_absent(self):
        self.video_required();self.allow();self.ffprobe=None;a=self.runpage('video');self.assertEqual(a['pending_reasons'],{'MEDIA_VALIDATOR_UNAVAILABLE':1})
    def test_invalid_video_rejected(self):
        self.video_required();p=Path(self.tmp.name)/'bad.mp4';p.write_bytes(self.video.read_bytes()[:100]);self.assertEqual(video_check(p,self.ffmpeg,self.ffprobe)[1],'MEDIA_DECODE_FAILED')
    def test_restrict_policy_retains_existing_file(self):
        self.allow();self.runpage('image');self.c.save_policy(MediaPolicy());self.assertEqual(self.runpage('image')['counts'],{'already_archived':1});self.assertEqual(self.c.rule_summary(self.r)['files'],1)
    def test_policy_rejects_invalid(self):
        with self.assertRaises(CoreError):self.c.save_policy(MediaPolicy('bad','all'))
    def test_distinct_report(self):
        with patch.object(sys,'argv',['full','--child','--root',str(self.root)]),patch.object(full_media_cli,'child',side_effect=f.Blocked('TEST')):self.assertEqual(full_media_cli.main(),2)
        r=f.load(self.root/'logs'/full_media_cli.FILENAME);self.assertEqual(r['version'],f.VERSION);self.assertFalse(r['cursor_committed']);self.assertEqual(r['reason'],'TEST')

class ImageJobTests(unittest.TestCase):
    def test_timeout_then_next_job(self):
        from scan_cli import ImageJobs
        from adapter import AdapterError
        from collections import Counter
        metrics=Counter()
        jobs=ImageJobs(None,dict(account='test',wxid='private'),metrics)
        with tempfile.TemporaryDirectory() as folder, patch('scan_cli.subprocess.run',side_effect=[
                subprocess.TimeoutExpired('reader',14),SimpleNamespace(returncode=2)]) as run:
            with self.assertRaises(AdapterError):
                jobs.download_image('chat',1,save_dir=folder,tier='original',shard='x')
            self.assertIsNone(jobs.download_native_mid('chat',2,save_dir=folder,tier='mid',shard='x'))
            self.assertEqual(metrics['image_read_timeout'],1)
            self.assertNotIn('private',str(run.call_args.args))
            self.assertEqual(run.call_args.kwargs['timeout'],14)

    def test_album_requires_unique_latest_same_sender(self):
        from scan_cli import latest_album
        rows=[dict(type=t,shard='m',local_id=i,sort_seq=i,sender_username='u',create_time=10 if i else 9)
              for i,t in enumerate(['文本','图片','图片','视频'])]
        first,m=[Message.parse('a','g',rows[i]) for i in [1,2]]
        self.assertEqual(latest_album(m,rows[::-1]),(first,3,1))
        for change in [dict(sender_username='other'),dict(sort_seq=2),dict(type='文件'),dict(create_time=11)]:
            self.assertIsNone(latest_album(m,rows[:-1]+[rows[-1]|change]))
        self.assertIsNone(latest_album(m,rows[1:]))

    def test_strict_variable_rate_validation(self):
        import media_equivalence as media
        with patch.object(media,'run_local',return_value=None) as run:
            self.assertEqual(media.decode_video('sample.mp4','ffmpeg'),'FAILED_OR_TIMEOUT')
            cmd=run.call_args.args[0]
            self.assertIn('-xerror',cmd)
            self.assertEqual(cmd[cmd.index('-enc_time_base:v')+1],'1:1000000')
            self.assertEqual(cmd[cmd.index('-fps_mode:v')+1],'passthrough')

    def test_album_rejects_partial_or_duplicate_batch(self):
        from scan_cli import latest_album
        rows=[dict(type='图片',shard='m',local_id=i,sort_seq=i,sender_username='u',create_time=10 if i else 9)
              for i in range(11)]
        m=Message.parse('a','g',rows[1])
        self.assertIsNone(latest_album(m,rows))
        self.assertIsNone(latest_album(m,rows[:2]+[rows[1]|dict(sort_seq=3)]))
        self.assertIsNone(latest_album(m,rows[:2]))

class RouteTests(unittest.TestCase):
    def test_rendered_route_rejects_changed_row_and_foreign_handle(self):
        import scan_cli
        from unittest.mock import Mock
        gui=SimpleNamespace(ClientToScreen=lambda *_:(0,0),GetClientRect=lambda h:(0,0,880,640),
                            WindowFromPoint=lambda pt:8,SendMessageTimeout=Mock())
        ui=SimpleNamespace(wmf_handle=7,_candidate_hwnds=lambda:[7])
        with patch.dict(sys.modules,win32gui=gui),patch('ctypes.windll',SimpleNamespace(
                user32=SimpleNamespace(GetDpiForWindow=lambda h:96)),create=True),patch('time.sleep'),\
                patch('PIL.ImageGrab.grab'),patch.object(scan_cli,'review_header',return_value=None),\
                patch.object(scan_cli,'visible_group_row',side_effect=[(120,100),(120,163),(120,100),(120,100)]):
            for _ in range(2):
                self.assertFalse(scan_cli.rendered_route(ui,'测试群聊',lambda:True,lambda:True,select=True))
            gui.SendMessageTimeout.assert_not_called()

    def test_rendered_route_requires_final_title_and_account(self):
        import scan_cli
        from unittest.mock import Mock
        gui=SimpleNamespace(ClientToScreen=lambda *_:(0,0),GetClientRect=lambda h:(0,0,880,640),
                            WindowFromPoint=lambda pt:7,SendMessageTimeout=Mock())
        ui=SimpleNamespace(wmf_handle=7,_candidate_hwnds=lambda:[7])
        with patch.dict(sys.modules,win32gui=gui),patch('ctypes.windll',SimpleNamespace(
                user32=SimpleNamespace(GetDpiForWindow=lambda h:96)),create=True),patch('time.sleep'),\
                patch('PIL.ImageGrab.grab'),patch.object(scan_cli,'review_header',side_effect=[None,None,301,301]),\
                patch.object(scan_cli,'visible_group_row',return_value=(120,100)):
            self.assertFalse(scan_cli.rendered_route(ui,'测试群聊',lambda:True,lambda:True,select=True))
            self.assertFalse(scan_cli.rendered_route(ui,'测试群聊',lambda:True,lambda:False))
            self.assertEqual(gui.SendMessageTimeout.call_count,2)

    def test_only_exact_group_result(self):
        from scan_cli import group_result,group_query
        def row(text,header=False):
            return SimpleNamespace(Name=text,ClassName='mmui::XTableCell' if header else 'mmui::SearchContentCellView')
        h=row('群聊',True)
        target=row('🍎班级群')
        self.assertEqual(group_query(target.Name),'班级群')
        self.assertIs(group_result([h,row('班级群'),target],target.Name),target)
        for rows in ([target],[h,target,target],[h,row('联系人',True),target],[h,row('班级群')]):
            self.assertIsNone(group_result(rows,target.Name))
        self.assertFalse(group_query('🍎'))

    def test_recent_group_requires_full_title(self):
        from scan_cli import group_result
        section=SimpleNamespace(ClassName='mmui::XTableCell',Name='最常使用')
        item=SimpleNamespace(ClassName='mmui::SearchContentCellView',Name='🌻班级群')
        self.assertIs(group_result([section,item],item.Name),item)
        self.assertIsNone(group_result([section,item],'班级群'))

    def test_mpo_preserves_auxiliary_jpeg_and_rejects_truncation(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'photo.jpg'
            Image.new('RGB',(80,60),'red').save(path,format='MPO',save_all=True,
                append_images=[Image.new('RGB',(40,30),'blue')])
            original=path.read_bytes()
            self.assertEqual(image_check(path),('.jpg',None))
            self.assertEqual(path.read_bytes(),original)
            path.write_bytes(original[:-9])
            self.assertIsNotNone(image_check(path)[1])

    def test_trailing_text_does_not_shift_media_boundary(self):
        from scan_cli import latest_album
        rows=[dict(type=t,shard='m',local_id=i,sort_seq=i,sender_username='u',create_time=k)
              for i,(t,k) in enumerate([('文本',2),('图片',3),('图片',3),('文本',4)])]
        m=Message.parse('a','g',rows[1])
        self.assertEqual(latest_album(m,rows),(m,2,1))
        rows[-1]['type']='视频'
        self.assertIsNone(latest_album(m,rows))

    def test_identical_second_keeps_independent_album_offsets(self):
        from scan_cli import latest_album,album_offset
        rows=[dict(type='图片',shard='m',local_id=i,sort_seq=i,sender_username='u',create_time=3)
              for i in (1,2,3)]
        messages=[Message.parse('a','g',r) for r in rows]
        prefix=[dict(rows[0],type='文本',create_time=2,sort_seq=0,local_id=0)]
        suffix=[dict(rows[0],type='视频',create_time=4,sort_seq=4,local_id=4)]
        self.assertEqual([latest_album(m,prefix+rows)[2] for m in messages],[2,1,0])
        self.assertEqual([album_offset(m,prefix+rows+suffix)[2] for m in messages],[3,2,1])
        self.assertIsNone(album_offset(messages[0],rows+suffix))
        self.assertIsNone(album_offset(messages[0],prefix+rows+[rows[0]]+suffix))

    def test_video_toolbar_decimal_zero(self):
        from scan_cli import video_label_matches
        self.assertTrue(video_label_matches('查看原视频（61．OM）',63981657))
        self.assertTrue(video_label_matches('查看原视频（12，3M）',12923635))
        self.assertFalse(video_label_matches('查看原视频（123M）',12923635))
        self.assertFalse(video_label_matches('查看原视频（61．OM）',19640245))
        self.assertFalse(video_label_matches('视频（61.0M）',63981657))
        self.assertFalse(video_label_matches('查看原视频（6O.0M）',62914560))

class ContinuousImageTests(unittest.TestCase):
    def test_review_wheel_warmup_and_focus_loss(self):
        from scan_cli import review_wheel
        at=[(1,2)]
        calls=[]
        def start(x,y,d,times,expect_pid):
            calls.append((x,y,d,times,expect_pid))
            return True
        ok=iter([True]*5+[False])
        move=review_wheel((1,2),7,lambda:next(ok),lambda:at[0],start,calls.append,lambda _:None)
        self.assertTrue(move(-120,2))
        self.assertTrue(move(120,2))
        self.assertFalse(move(-120,3))
        self.assertEqual(calls,[(1,2,-120,2,7),120,120])
        move=review_wheel((1,2),7,lambda:True,lambda:at[0],start,calls.append,lambda _:None)
        self.assertTrue(move(120,1))
        at[0]=(3,4)
        self.assertTrue(move(-120,1))
        self.assertEqual(calls[-1],(1,2,-120,1,7))

    def test_native_rejection_detail_keeps_mismatch(self):
        import tempfile
        from pathlib import Path
        from full_media import original_evidence
        from scan_cli import image_rejection_detail
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'candidate.jpg'
            p.write_bytes(b'abc')
            for size,reason in [('2','hd_size_mismatch'),('4','hd_size_mismatch'),('3','hd_digest_mismatch')]:
                nodes=[dict(hdlength=size,md5='a'*32)]
                self.assertEqual(original_evidence(nodes,p),'mismatch')
                self.assertEqual(image_rejection_detail(nodes,p),reason)
            self.assertEqual(image_rejection_detail([],p),'metadata_conflict')

    def test_same_second_collision_does_not_reset_scroll_budget(self):
        from scan_cli import local_image_budget
        self.assertIsNone(local_image_budget(None,False,'wrong_content'))
        self.assertIsNone(local_image_budget(None,True,'wrong_time'))
        self.assertEqual(local_image_budget(None,True,'wrong_content'),5)
        for left in (4,1,0):
            self.assertEqual(local_image_budget(left,True,'wrong_content'),left)

    def test_image_scroll_hint_is_local_and_unambiguous(self):
        from scan_cli import image_scroll_hint
        t='20250101120000'
        older='20250101115958'
        newer='20250101120005'
        self.assertEqual(image_scroll_hint(t,[older]),-120)
        self.assertEqual(image_scroll_hint(t,[newer]),120)
        for stamps in ([],[older,newer],[None],[older,None],[t],['invalid'],['20250101120131']):
            self.assertIsNone(image_scroll_hint(t,stamps))

    def test_newer_scroll_tracks_overlap_without_collapsing_twins(self):
        from scan_cli import ImagePositions
        positions=ImagePositions()
        positions.update([(100,240,b'a')])
        self.assertEqual(positions.update([(100,125,b'a'),(100,340,b'a')],toward_newer=True),[(100,340,1)])

    def test_unranked_single_image_checks_current_viewport(self):
        from scan_cli import visible_image_first
        shape=(214,160)
        stamp='20250101120000'
        self.assertTrue(visible_image_first('image',shape,None,stamp,False))
        self.assertTrue(visible_image_first('image',shape,None,None,True))
        for rank in (0,1,4):
            self.assertFalse(visible_image_first('image',shape,rank,stamp,False))
        for invalid in ('',None,'20250101','wrong'):
            self.assertFalse(visible_image_first('image',shape,None,invalid,False))

    def test_video_and_album_do_not_use_visible_single_image_shortcut(self):
        from scan_cli import visible_image_first
        stamp='20250101120000'
        self.assertFalse(visible_image_first('image',(214,160,3),None,stamp,False))
        self.assertFalse(visible_image_first('video',(214,160),None,stamp,False))

    def test_overlapping_frames_and_distinct_identical_images(self):
        from scan_cli import ImagePositions
        track=ImagePositions()
        self.assertEqual(track.update([(150,80,b'a'),(150,300,b'a')]),[(150,300,0),(150,80,1)])
        self.assertEqual(track.update([(150,187,b'a')]),[])
        self.assertEqual(track.update([(150,294,b'a'),(150,74,b'a')]),[(150,74,2)])
        self.assertFalse(track.update([]))
        self.assertEqual(track.update([(150,74,b'a')]),[(150,74,3)])

    def test_rank_with_same_second_and_distinct_shapes(self):
        from scan_cli import recent_image_rank
        rows=[dict(sort_seq=i,local_id=i,shard='x',sender_username='s',create_time=3,type='图片') for i in range(1,11)]
        m=Message.parse('a','c',rows[0])
        with patch('full_media.exact_row',return_value=({},None)),patch('full_media.media_nodes',return_value=[dict(cdnthumbwidth='480',cdnthumbheight='359')]):
            self.assertEqual(recent_image_rank(None,m,rows,(214,160)),9)
            self.assertEqual(recent_image_rank(None,m,rows,(160,214)),0)
            self.assertIsNone(recent_image_rank(None,m,rows+[rows[-1]],(214,160)))
            rows[3]['type']='文本'
            self.assertIsNone(recent_image_rank(None,m,rows,(214,160)))


class LocalForwardRecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.runtime = self.base / 'runtime'
        self.pilot = self.runtime / 'work' / 'configured-pilot'
        self.target = self.base / 'delivery'
        self.target.mkdir(parents=True)
        self.acct = 'acct_fwd_demo'
        self.chat = 'room_fwd@chatroom'
        self.acct_dir = self.base / 'xwechat' / self.acct
        self.acct_dir.mkdir(parents=True)
        self.cfg_dword = 31415926
        from offline_v2_image import derive_image_keys
        self.aes_key, self.xor_key = derive_image_keys(self.cfg_dword, self.acct)

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def _pb_varint(v):
        out = bytearray()
        while True:
            b = v & 0x7F
            v >>= 7
            if v:
                out.append(b | 0x80)
            else:
                out.append(b)
                return bytes(out)

    @classmethod
    def _packed_info(cls, rec_id: str) -> bytes:
        inner = b'\x0a' + cls._pb_varint(len(rec_id)) + rec_id.encode('ascii')
        return (
            b'\x08' + cls._pb_varint(2217)
            + b'\x10' + cls._pb_varint(2)
            + b'\x4a' + cls._pb_varint(len(inner)) + inner
            + b'\x58' + cls._pb_varint(0)
        )

    def _make_jpeg(self, color, *, trailer=b''):
        import io
        from PIL import Image
        buf = io.BytesIO()
        Image.new('RGB', (48, 36), color).save(buf, format='JPEG', quality=92)
        return buf.getvalue() + trailer

    def _make_v2(self, plain: bytes) -> bytes:
        import test_offline_v2_image as v2t
        return v2t._make_v2_dat(plain, self.aes_key, self.xor_key, aes_size=min(len(plain), 64), xor_size=min(max(0, len(plain) - 64), 32))

    def _make_env(self, rows, *, image_policy='local_high', kinds=('image', 'video', 'file')):
        from adapter import Adapter
        from rule_store import GroupRule, RuleStore
        from scan_recovery import RecoveryCollector
        RuleStore(self.runtime)
        db = SimpleNamespace(
            account=self.acct,
            wxid=self.acct,
            account_dir=str(self.acct_dir),
            workdir=str(self.base / 'work'),
            cfg_dword=self.cfg_dword,
            get_message_row=lambda chat, lid, **kw: rows.get(lid),
            _friendly_content=lambda v, _label: v.decode('utf-8') if isinstance(v, bytes) else v,
        )
        media = SimpleNamespace(db=db, _file_info=lambda row: None)
        adapter = Adapter(self.acct, db, media)
        rule = GroupRule(
            'fwdrule1', self.acct, self.chat, '月子中心测试', str(self.target),
            kinds=kinds, image_policy=image_policy,
            layout={'group_folder': True, 'folder_name': '', 'by_type': False, 'date_layout': 'none',
                    'by_sender': False, 'image_template': '{素材日期}_{群聊}_{素材时间}',
                    'video_template': '{素材日期}_{群聊}_{素材时间}', 'prefix': '',
                    'time_policy': 'auto', 'missing_policy': 'ignore', 'legacy_layout': False},
            quality_override={'image': image_policy, 'video': 'prefer_high'},
        )
        collector = RecoveryCollector(self.pilot, rule, 'wxid-fwd')
        collector.r4d_ledger = True
        return adapter, rule, collector

    def test_packed_rec_ids_and_full_local_rec_images_publish_audit_and_recollect(self):
        from full_media import (packed_rec_ids, FORWARDED_GROUP, FORWARD_LOCAL_IMAGE)
        from scan_cli import forward_index
        from scan_recovery import execute_scan
        from target_publish import publish
        from r4d_archive import list_records, preview_reorg
        from r4d_maintenance import recollect_exact
        from history_watermark import audit_receipts

        rec_id = '0d747267507bd90d'
        packed = self._packed_info(rec_id)
        self.assertEqual(packed_rec_ids(packed), (rec_id,))
        self.assertEqual(packed_rec_ids(b'\xff\xff\xff'), ())

        trailer = bytes.fromhex('353dd90b00000000ce926abbcc390007227d292135545223')
        img0 = self._make_jpeg((220, 40, 40))
        img1 = self._make_jpeg((40, 180, 60), trailer=trailer)  # 24-byte trailer included in fullmd5/datasize
        img3 = self._make_jpeg((50, 90, 230), trailer=trailer)  # no fromnewmsgid (lid=99 pattern)

        # Create Rec/<rec_id>/Img/0, 1, 3 and thumbs
        ts = 1798427450  # 2026-12-28 11:10:50 +08:00
        chat_md5 = hashlib.md5(self.chat.encode()).hexdigest()
        img_dir = self.acct_dir / 'msg' / 'attach' / chat_md5 / '2026-12' / 'Rec' / rec_id / 'Img'
        img_dir.mkdir(parents=True)
        (img_dir / '0').write_bytes(self._make_v2(img0))
        (img_dir / '0_t').write_bytes(self._make_v2(self._make_jpeg((1, 2, 3))))
        (img_dir / '1').write_bytes(self._make_v2(img1))
        (img_dir / '3').write_bytes(self._make_v2(img3))

        def item_xml(data, *, with_svr=True, svr=1001):
            h = hashlib.md5(data).hexdigest()
            extra = f'<srcMsgCreateTime>{ts - 600}</srcMsgCreateTime><fromnewmsgid>{svr}</fromnewmsgid>' if with_svr else f'<srcMsgCreateTime>{ts - 600}</srcMsgCreateTime>'
            return f'<dataitem datatype="2"><datasize>{len(data)}</datasize><fullmd5>{h}</fullmd5><datafmt>jpg</datafmt>{extra}</dataitem>'

        entries = (
            item_xml(img0, svr=5001)
            + item_xml(img1, svr=5002)
            + '<dataitem datatype="1"><datadesc>评估照片说明</datadesc></dataitem>'
            + item_xml(img3, with_svr=False)
        )
        xml = (
            '<msg><appmsg><type>19</type><recorditem><![CDATA[<recordinfo>'
            f'<datalist count="4">{entries}</datalist></recordinfo>]]></recorditem></appmsg></msg>'
        )
        parent = Message(self.acct, self.chat, 'message_0.db', 1596, 1596, 'file_candidate', 'nurse', ts)
        rows = {
            1596: {
                'shard': 'message_0.db', 'local_id': 1596, 'sort_seq': 1596,
                'local_type': (19 << 32) | 49, 'create_time': ts, 'server_id': 998877,
                'sender_username': 'nurse', 'content': xml, 'packed_info': packed,
            }
        }
        adapter, rule, collector = self._make_env(rows)
        try:
            page = Page((parent,), 'SHORT_PAGE')
            sources = forward_index(rule, page)
            read = lambda m, st, **kw: extract_media(adapter, m, st, collector.policy, forward_sources=sources, **kw)
            res = execute_scan(collector, rule, adapter, page, read, upgrade=False)
            self.assertEqual(res['status'], 'COMPLETE_OBSERVED')
            self.assertEqual(res['pending_reasons'], {})
            self.assertEqual(res['linked_forward_entries'], 3)
            self.assertEqual(res['state']['files'], 3)
            self.assertEqual(collector.db.execute('SELECT state, quality FROM items WHERE local_id=1596').fetchone(), ('linked', FORWARDED_GROUP))

            # Publish to delivery directory
            pub = publish(self.runtime, self.pilot, rule, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub['status'], 'PUBLISHED_OBSERVED_ARCHIVES')
            self.assertEqual(pub['counts'].get('published'), 3)
            saved_files = sorted(p for p in self.target.rglob('*.jpg') if p.is_file())
            self.assertEqual(len(saved_files), 3)
            self.assertEqual({p.read_bytes() for p in saved_files}, {img0, img1, img3})

            # list_records expands all 3 as kind='image' with FORWARD_LOCAL_IMAGE quality
            recs = list_records(self.pilot, rule, kind_filter='image', publication_filter='materials')
            self.assertEqual(recs['total'], 3)
            self.assertTrue(all(r['kind'] == 'image' and r['quality'] == FORWARD_LOCAL_IMAGE and r['publication_state'] == 'saved' for r in recs['rows']))
            self.assertEqual(list_records(self.pilot, rule, publication_filter='pending')['total'], 0)

            # History watermark receipt audit passes cleanly
            collector.db.execute('BEGIN')
            count_v, _ = audit_receipts(collector.db, rule, page, collector.policy)
            collector.db.rollback()
            self.assertEqual(count_v, 1)

            # Reorg treats them as image (uses image_template, not file)
            plan = preview_reorg(self.pilot / 'configured.db', rule, self.target, [recs['rows'][0]['digest']])
            self.assertEqual(plan['jobs'][0]['state'], 'unchanged')

            # Idempotent rerun produces 0 new files and already_archived=1
            res2 = execute_scan(collector, rule, adapter, page, read, upgrade=False)
            self.assertEqual(res2['counts'], {'already_archived': 1})
            pub2 = publish(self.runtime, self.pilot, rule, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub2['counts'], {'history_skipped': 3})

            # Exact recollection recovers deleted target file directly from Rec/
            victim = recs['rows'][0]
            Path(victim['path']).unlink()
            blob_row = collector.db.execute('SELECT path FROM blobs WHERE rule_id=? AND digest=?', (rule.rule_id, victim['digest'])).fetchone()
            (self.pilot / blob_row[0]).unlink()
            rec_out = recollect_exact(self.runtime, self.pilot, rule, {'digest': victim['digest'], 'approved': True}, read)
            self.assertEqual(rec_out['state'], 'recollected_exact')
            self.assertTrue(Path(victim['path']).is_file())
        finally:
            collector.close()

    def test_local_forward_partial_download_publishes_available_then_completes_on_retry(self):
        from full_media import FORWARD_NOT_DOWNLOADED, FORWARDED_GROUP
        from scan_cli import forward_index
        from scan_recovery import execute_scan
        from target_publish import publish
        from r4d_archive import list_records
        from history_watermark import audit_receipts

        rec_id = '18248a0d5c89e1a3'
        packed = self._packed_info(rec_id)
        img0 = self._make_jpeg((10, 20, 30))
        img1 = self._make_jpeg((40, 50, 60))
        img2 = self._make_jpeg((70, 80, 90))
        ts = 1795943492  # 2026-11
        chat_md5 = hashlib.md5(self.chat.encode()).hexdigest()
        img_dir = self.acct_dir / 'msg' / 'attach' / chat_md5 / '2026-11' / 'Rec' / rec_id / 'Img'
        img_dir.mkdir(parents=True)
        (img_dir / '0').write_bytes(self._make_v2(img0))
        (img_dir / '1').write_bytes(self._make_v2(img1))
        # img2 not downloaded yet — only thumbnail exists
        (img_dir / '2_t').write_bytes(self._make_v2(self._make_jpeg((5, 5, 5))))

        entries = ''.join(
            f'<dataitem datatype="2"><datasize>{len(d)}</datasize><fullmd5>{hashlib.md5(d).hexdigest()}</fullmd5>'
            f'<srcMsgCreateTime>{ts - 100}</srcMsgCreateTime><fromnewmsgid>{7000 + i}</fromnewmsgid></dataitem>'
            for i, d in enumerate((img0, img1, img2))
        )
        xml = f'<msg><appmsg><type>19</type><recorditem><![CDATA[<recordinfo><datalist count="3">{entries}</datalist></recordinfo>]]></recorditem></appmsg></msg>'
        parent = Message(self.acct, self.chat, 'message_0.db', 166, 166, 'file_candidate', 'nurse', ts)
        rows = {
            166: {
                'shard': 'message_0.db', 'local_id': 166, 'sort_seq': 166,
                'local_type': (19 << 32) | 49, 'create_time': ts, 'server_id': 776655,
                'sender_username': 'nurse', 'content': xml, 'packed_info': packed,
            }
        }
        adapter, rule, collector = self._make_env(rows)
        try:
            page = Page((parent,), 'SHORT_PAGE')
            sources = forward_index(rule, page)
            read = lambda m, st, **kw: extract_media(adapter, m, st, collector.policy, forward_sources=sources, **kw)

            # First run: 2/3 available -> 2 archived & published, parent stays pending with FORWARD_NOT_DOWNLOADED
            r1 = execute_scan(collector, rule, adapter, page, read, upgrade=False)
            self.assertEqual(r1['status'], 'PARTIAL')
            self.assertEqual(r1['pending_reasons'], {FORWARD_NOT_DOWNLOADED: 1})
            self.assertEqual(r1['linked_forward_entries'], 2)
            pub1 = publish(self.runtime, self.pilot, rule, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub1['counts'].get('published'), 2)
            self.assertEqual({p.read_bytes() for p in self.target.rglob('*.jpg')}, {img0, img1})
            self.assertEqual(list_records(self.pilot, rule, publication_filter='pending')['total'], 1)
            self.assertEqual(list_records(self.pilot, rule, publication_filter='saved')['total'], 2)

            # Now user loads image #2 in WeChat -> retry completes cleanly with zero duplicates
            (img_dir / '2').write_bytes(self._make_v2(img2))
            r2 = execute_scan(collector, rule, adapter, page, read, upgrade=False)
            self.assertEqual(r2['status'], 'COMPLETE_OBSERVED')
            self.assertEqual(r2['pending_reasons'], {})
            self.assertEqual(collector.db.execute('SELECT state, quality FROM items WHERE local_id=166').fetchone(), ('linked', FORWARDED_GROUP))
            pub2 = publish(self.runtime, self.pilot, rule, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub2['counts'], {'history_skipped': 2, 'published': 1})
            self.assertEqual({p.read_bytes() for p in self.target.rglob('*.jpg')}, {img0, img1, img2})
            self.assertEqual(list_records(self.pilot, rule, publication_filter='pending')['total'], 0)
            self.assertEqual(list_records(self.pilot, rule, publication_filter='saved')['total'], 3)
            collector.db.execute('BEGIN')
            audit_receipts(collector.db, rule, page, collector.policy)
            collector.db.rollback()
        finally:
            collector.close()

    def test_local_forward_strict_policy_missing_rec_and_local_file(self):
        from full_media import FORWARD_NOT_DOWNLOADED, FORWARD_LOCAL_FILE, FORWARDED_GROUP
        from scan_cli import forward_index
        from scan_recovery import execute_scan
        from target_publish import publish

        rec_id = 'ff8be15c61c416f6'
        packed = self._packed_info(rec_id)
        img0 = self._make_jpeg((120, 130, 140))
        ts = 1795915773
        chat_md5 = hashlib.md5(self.chat.encode()).hexdigest()
        img_dir = self.acct_dir / 'msg' / 'attach' / chat_md5 / '2026-11' / 'Rec' / rec_id / 'Img'
        img_dir.mkdir(parents=True)
        (img_dir / '0').write_bytes(self._make_v2(img0))

        xml = (
            '<msg><appmsg><type>19</type><recorditem><![CDATA[<recordinfo><datalist count="1">'
            f'<dataitem datatype="2"><datasize>{len(img0)}</datasize><fullmd5>{hashlib.md5(img0).hexdigest()}</fullmd5></dataitem>'
            '</datalist></recordinfo>]]></recorditem></appmsg></msg>'
        )
        parent = Message(self.acct, self.chat, 'message_0.db', 99, 99, 'file_candidate', 'nurse', ts)
        rows = {
            99: {
                'shard': 'message_0.db', 'local_id': 99, 'sort_seq': 99,
                'local_type': (19 << 32) | 49, 'create_time': ts, 'server_id': 112233,
                'sender_username': 'nurse', 'content': xml, 'packed_info': packed,
            }
        }
        # Strict original_only refuses unverified forward copy with QUALITY_POLICY.
        adapter, rule, collector = self._make_env(rows, image_policy='original_only')
        try:
            page = Page((parent,), 'SHORT_PAGE')
            read = lambda m, st, **kw: extract_media(adapter, m, st, collector.policy, forward_sources=forward_index(rule, page), **kw)
            res = execute_scan(collector, rule, adapter, page, read, upgrade=False)
            self.assertEqual(res['pending_reasons'], {'QUALITY_POLICY': 1})
            self.assertEqual(res['state']['files'], 0)
        finally:
            collector.close()

        # Tampered file on disk (wrong md5) is never accepted -> FORWARD_NOT_DOWNLOADED.
        (img_dir / '0').write_bytes(self._make_v2(self._make_jpeg((1, 1, 1))))
        shutil.rmtree(self.pilot)
        adapter2, rule2, collector2 = self._make_env(rows, image_policy='local_high')
        try:
            page = Page((parent,), 'SHORT_PAGE')
            read = lambda m, st, **kw: extract_media(adapter2, m, st, collector2.policy, forward_sources=forward_index(rule2, page), **kw)
            res = execute_scan(collector2, rule2, adapter2, page, read, upgrade=False)
            self.assertEqual(res['pending_reasons'], {FORWARD_NOT_DOWNLOADED: 1})
            self.assertEqual(res['state']['files'], 0)
        finally:
            collector2.close()

        # Forwarded datatype=8 file in msg/file/ without fromnewmsgid verifies by (datasize, fullmd5).
        payload = b'%PDF-1.4\nhello forwarded pdf\n%%EOF\n'
        fdir = self.acct_dir / 'msg' / 'file' / '2026-11'
        fdir.mkdir(parents=True)
        (fdir / '评估报告.pdf').write_bytes(payload)
        fxml = (
            '<msg><appmsg><type>19</type><recorditem><![CDATA[<recordinfo><datalist count="1">'
            f'<dataitem datatype="8"><datatitle>评估报告.pdf</datatitle><datafmt>pdf</datafmt>'
            f'<datasize>{len(payload)}</datasize><fullmd5>{hashlib.md5(payload).hexdigest()}</fullmd5></dataitem>'
            '</datalist></recordinfo>]]></recorditem></appmsg></msg>'
        )
        rows[99]['content'] = fxml
        shutil.rmtree(self.pilot)
        adapter3, rule3, collector3 = self._make_env(rows, image_policy='local_high')
        try:
            page = Page((parent,), 'SHORT_PAGE')
            read = lambda m, st, **kw: extract_media(adapter3, m, st, collector3.policy, forward_sources=forward_index(rule3, page), **kw)
            res = execute_scan(collector3, rule3, adapter3, page, read, upgrade=False)
            self.assertEqual(res['status'], 'COMPLETE_OBSERVED')
            self.assertEqual(collector3.db.execute('SELECT state, quality FROM items WHERE local_id=99').fetchone(), ('linked', FORWARDED_GROUP))
            pub = publish(self.runtime, self.pilot, rule3, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub['counts'].get('published'), 1)
            pdf = next(self.target.rglob('评估报告.pdf'))
            self.assertEqual(pdf.read_bytes(), payload)
        finally:
            collector3.close()

    def test_incremental_auto_recovers_merged_forward_and_skips_unchanged_partial(self):
        from collection_pilot import pending
        from full_media import FORWARD_PENDING, FORWARD_NOT_DOWNLOADED, FORWARDED_GROUP
        from retry_schedule import RetrySchedule
        from scan_cli import forward_index
        from scan_recovery import execute_scan
        from target_publish import publish

        rec1, rec2, rec3 = '1111222233334444', '5555666677778888', '9999aaaabbbbcccc'
        img_a = self._make_jpeg((10, 120, 220))
        img_b = self._make_jpeg((220, 120, 10))
        img_c = self._make_jpeg((40, 200, 90))
        img_d = self._make_jpeg((200, 40, 160))
        ts = 1798427450
        chat_md5 = hashlib.md5(self.chat.encode()).hexdigest()

        def mk_xml(imgs):
            items = ''.join(
                f'<dataitem datatype="2"><datasize>{len(b)}</datasize><fullmd5>{hashlib.md5(b).hexdigest()}</fullmd5></dataitem>'
                for b in imgs
            )
            return f'<msg><appmsg><type>19</type><recorditem><![CDATA[<recordinfo><datalist count="{len(imgs)}">{items}</datalist></recordinfo>]]></recorditem></appmsg></msg>'

        m201 = Message(self.acct, self.chat, 'message_0.db', 201, 201, 'file_candidate', 'nurse', ts)
        m202 = Message(self.acct, self.chat, 'message_0.db', 202, 202, 'file_candidate', 'nurse', ts + 1)
        m203 = Message(self.acct, self.chat, 'message_0.db', 203, 203, 'file_candidate', 'nurse', ts + 2)
        rows = {
            201: {'shard': 'message_0.db', 'local_id': 201, 'sort_seq': 201, 'local_type': (19 << 32) | 49, 'create_time': ts, 'server_id': 20101, 'sender_username': 'nurse', 'content': mk_xml([img_a, img_b]), 'packed_info': self._packed_info(rec1)},
            202: {'shard': 'message_0.db', 'local_id': 202, 'sort_seq': 202, 'local_type': (19 << 32) | 49, 'create_time': ts + 1, 'server_id': 20201, 'sender_username': 'nurse', 'content': mk_xml([img_c, img_d]), 'packed_info': self._packed_info(rec2)},
            203: {'shard': 'message_0.db', 'local_id': 203, 'sort_seq': 203, 'local_type': (19 << 32) | 49, 'create_time': ts + 2, 'server_id': 20301, 'sender_username': 'nurse', 'content': mk_xml([img_a]), 'packed_info': self._packed_info(rec3)},
        }
        dir1 = self.acct_dir / 'msg' / 'attach' / chat_md5 / '2026-12' / 'Rec' / rec1 / 'Img'
        dir2 = self.acct_dir / 'msg' / 'attach' / chat_md5 / '2026-12' / 'Rec' / rec2 / 'Img'
        dir3 = self.acct_dir / 'msg' / 'attach' / chat_md5 / '2026-12' / 'Rec' / rec3 / 'Img'
        dir1.mkdir(parents=True); dir2.mkdir(parents=True); dir3.mkdir(parents=True)
        (dir1 / '0').write_bytes(self._make_v2(img_a))
        (dir1 / '1').write_bytes(self._make_v2(img_b))
        (dir2 / '0').write_bytes(self._make_v2(img_c))
        # dir2/1 not downloaded yet; dir3/0 has corrupt/wrong-md5 image
        (dir3 / '0').write_bytes(self._make_v2(self._make_jpeg((1, 2, 3))))

        adapter, rule, collector = self._make_env(rows)
        try:
            # Seed m201 as legacy v2.0.14 pending with active 1-hour cooldown at now=100
            execute_scan(collector, rule, adapter, Page((m201,), 'SHORT_PAGE'),
                         lambda m, st: pending(FORWARD_PENDING), upgrade=False,
                         schedule=RetrySchedule(collector, now=100), collection_mode='incremental')

            calls = []
            page = Page((m201, m202, m203), 'SHORT_PAGE')
            def read(m, st, **kw):
                calls.append(m.local_id)
                return extract_media(adapter, m, st, collector.policy, forward_sources=forward_index(rule, page), **kw)

            # Run 1 (now=105, incremental): m201 auto-recovers despite stale 1h cooldown; m202 rescues img_c; m203 fails MD5
            r1 = execute_scan(collector, rule, adapter, page, read, upgrade=False,
                              schedule=RetrySchedule(collector, now=105), collection_mode='incremental')
            self.assertEqual(set(calls), {201, 202, 203})
            self.assertEqual(collector.db.execute('SELECT state, quality FROM items WHERE local_id=201').fetchone(), ('linked', FORWARDED_GROUP))
            self.assertEqual(collector.db.execute('SELECT state, reason FROM items WHERE local_id=202').fetchone(), ('pending', FORWARD_NOT_DOWNLOADED))
            self.assertEqual(collector.db.execute('SELECT state, reason FROM items WHERE local_id=203').fetchone(), ('pending', FORWARD_NOT_DOWNLOADED))
            pub1 = publish(self.runtime, self.pilot, rule, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub1['counts'].get('published'), 3)

            # Run 2 (now=110, incremental, nothing new on disk): m202 skipped cleanly (no new Rec file); m203 retries once and hits -local-failed
            calls.clear()
            r2 = execute_scan(collector, rule, adapter, page, read, upgrade=False,
                              schedule=RetrySchedule(collector, now=110), collection_mode='incremental')
            self.assertNotIn(201, calls)
            self.assertNotIn(202, calls)
            self.assertEqual(calls, [203])

            # Run 3 (now=120, incremental, still corrupt): m203 is now throttled by -local-failed (0 calls!)
            calls.clear()
            r3 = execute_scan(collector, rule, adapter, page, read, upgrade=False,
                              schedule=RetrySchedule(collector, now=120), collection_mode='incremental')
            self.assertEqual(calls, [])
            self.assertEqual(r3['deferred'], {'pending': 1})

            # Run 4 (now=125, incremental, user opens img_d in WeChat): m202 immediately detected & completed!
            (dir2 / '1').write_bytes(self._make_v2(img_d))
            calls.clear()
            r4 = execute_scan(collector, rule, adapter, page, read, upgrade=False,
                              schedule=RetrySchedule(collector, now=125), collection_mode='incremental')
            self.assertEqual(calls, [202])
            self.assertEqual(collector.db.execute('SELECT state, quality FROM items WHERE local_id=202').fetchone(), ('linked', FORWARDED_GROUP))
            pub4 = publish(self.runtime, self.pilot, rule, destination=self.target, approved=True, ledger=True)
            self.assertEqual(pub4['counts'], {'history_skipped': 3, 'published': 1})
            self.assertEqual({p.read_bytes() for p in self.target.rglob('*.jpg')}, {img_a, img_b, img_c, img_d})
        finally:
            collector.close()
