import sys, tempfile, unittest, hashlib, sqlite3
from pathlib import Path
from dataclasses import replace
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from r4d_archive import relative_path,validate_options,publication,list_records,local_state,metadata
from rule_store import RuleStore
from collection_core import Rule, CoreError
from configured_pilot import rule_fingerprint
from full_media import MediaPolicy,IMAGE_QUALITIES
from scan_recovery import RecoveryCollector
from target_publish import publish
from adapter import Message,Result

class R4DArchiveTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);base=Path(t.name)
        self.root=base/'runtime';self.target=base/'target';self.target.mkdir();self.store=RuleStore(self.root)
        self.r=self.store.create(dict(account='a',chat='g@chatroom',display_name='设计群',destination=r'C:\Archive\Test',layout=validate_options({})))
        self.pilot=self.root/'work/configured-pilot';self.c=RecoveryCollector(self.pilot,self.r,'wx');self.addCleanup(self.c.close);self.c.save_policy(MediaPolicy('local_high','prefer_high'));self.c.r4d_ledger=True
    def add(self,i=1,data=b'abc',kind='image',legacy=False):
        ext={'image':'.jpg','video':'.mp4','file':'.pdf'}[kind];p=self.pilot/'staging'/f'{i}{ext}';p.write_bytes(data);m=Message('a','g@chatroom','s',i,i,kind,'sender',1767225600);r=Rule(self.r.rule_id,'a','g@chatroom');h=hashlib.sha256(data).hexdigest()
        q={'image':IMAGE_QUALITIES['mid'],'video':'video_cache_decoded','file':'attachment_message_md5_size'}[kind]
        v=Result('message_metadata_verified' if kind=='file' else 'local_media_verified',q,str(p),h,len(data),original_name='source'+ext)
        self.c.r4d_ledger=not legacy;self.c.process(r,m,v);self.c.r4d_ledger=True;return h,m,r
    def go(self):return publish(self.root,self.pilot,self.r,destination=self.target,approved=True,ledger=True)
    def test_version_clock_conflicts_and_future_dates(self):
        from r4d_archive import time_evidence
        def sample(value):
            return {'create_time':1767225600,'metadata':{'capture':value,'capture_source':'EXIF.DateTimeOriginal'}}
        a=sample('2020-05-02T03:04:05')
        self.assertEqual(time_evidence([(False,a)])['time_status'],'same_message')
        self.assertFalse(time_evidence([(True,a)])['timezone_known'])
        for raw in ('1970-01-01T00:00:00','2026-02-01T10:00:00+08:00','invalid'):
            self.assertEqual(time_evidence([(True,sample(raw))]),{'time_status':'conflict'})
        for raw in ('2019-05-02T03:04:05','2020-05-02T03:04:06'):
            self.assertEqual(time_evidence([(True,a),(False,sample(raw))]),{'time_status':'conflict'})
        self.assertEqual(time_evidence([(True,{'metadata':{'container_creation':'2020-05-02T03:04:05Z'}})]),{'time_status':'unknown'})
    def test_version_time_is_linked_by_message_only_and_does_not_rename(self):
        from r4d_archive import version_page,naming_time,put
        import json
        a,_,_=self.add();other,_,_=self.add(2,b'other')
        self.go();prior={p.name for p in self.target.rglob('*.jpg')}
        c=self.c.db
        def add_version(lid,kind,data):
            h=hashlib.sha256(data).hexdigest()
            obj=dict(create_time=1767225600,kind=kind,metadata=dict(capture='2020-02-03T10:05:06+08:00',capture_source='EXIF.DateTimeOriginal',width=4000,height=3000))
            c.execute('INSERT INTO r4d_source_versions VALUES(?,?,?,?,?,?,?,?)',(self.r.rule_id,'a','g@chatroom','s',lid,h,'original',json.dumps(obj)))
            put(c,self.r,h,self.target/(h+'.jpg'),len(data),'saved')
            return h
        self.assertEqual(list_records(self.pilot,self.r,publication_filter='multiple')['total'],0)
        b=add_version(1,'image',b'better')
        filtered=list_records(self.pilot,self.r,publication_filter='multiple')
        self.assertEqual([x['digest'] for x in filtered['rows']],[a])
        add_version(2,'file_candidate',b'not-same-media')
        data=version_page(self.pilot,self.r)
        self.assertEqual((data['current'],data['history']),(2,2))
        self.assertEqual(version_page(self.pilot,self.r,'history')['total'],2)
        self.assertEqual(version_page(self.pilot,self.r,'current',offset=50)['rows'],[])
        pair=version_page(self.pilot,self.r,compare=a)['rows']
        self.assertEqual({x['digest']:x['time_status'] for x in pair},{a:'same_message',b:'direct'})
        self.assertEqual(naming_time(c,self.r.rule_id,other)['time_status'],'unknown')
        self.assertEqual(version_page(self.pilot,replace(self.r,rule_id='no-rule'))['total'],0)
        with self.assertRaises(CoreError):version_page(self.pilot,self.r,compare='bad hash')
        self.assertEqual({p.name for p in self.target.rglob('*.jpg')},prior)
        self.assertEqual(self.go()['counts']['history_skipped'],2)
    def test_subsecond_original_and_offset(self):
        from PIL import Image
        photo=self.target/'example.jpg';e=Image.Exif()
        e[36867]='2021:01:02 03:04:05';e[37521]='073';e[36881]='+08:00'
        Image.new('RGB',(2,2)).save(photo,exif=e)
        m=metadata(photo,'file_candidate')
        self.assertEqual(m['capture'],'2021-01-02T03:04:05.073000+08:00')
        self.assertEqual(m['subsecond_original'],'073')
    def opt(self,**kw):self.r=self.store.edit(self.r.rule_id,self.r.revision,{'layout':validate_options(self.r.layout|kw)})
    def test_inventory_and_empty_rule(self):
        from archive_inventory import inventory
        self.add();self.go();other=self.store.create(dict(account='a',chat='other@chatroom',display_name='未收集群',destination=r'C:\Archive\Other'))
        data=list_records(self.pilot,other);self.assertEqual(data['archive_status'],'rule_unbound');self.assertEqual(data['total'],0)
        data=list_records(self.pilot,self.r,query='nonexistent-filter');self.assertEqual(data['archive_status'],'ready');self.assertEqual(data['total'],0);self.assertEqual(data['unfiltered_total'],1)
        before=self.c.db.execute('SELECT count(*) FROM r4d_publications').fetchone()[0]
        result=inventory(self.root);self.assertEqual(result['total_items'],1);self.assertEqual(result['unmatched_rule_items'],0);self.assertEqual({r['rule_id']:r['items'] for r in result['rules']},{self.r.rule_id:1,other.rule_id:0})
        self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_publications').fetchone()[0],before)
    def test_inventory_missing_db_does_not_initialize(self):
        from archive_inventory import inventory
        pilot=self.root/'work'/'not-yet-created';data=list_records(pilot,self.r)
        self.assertEqual(data['archive_status'],'database_missing');self.assertFalse(pilot.exists())
    def test_flat_ignore_removed_both(self):
        h,m,r=self.add();self.assertEqual(self.go()['counts']['published'],1);p=next(self.target.rglob('*.jpg'));self.assertEqual(p.parent,self.target/'设计群');p.unlink();next((self.pilot/'archive').rglob('*.jpg')).unlink();self.assertTrue(self.c.already_archived(r,m));self.assertEqual(self.go()['counts']['history_skipped'],1);self.assertFalse(p.exists())
    def test_ask_does_not_write(self):
        self.add();self.go();p=next(self.target.rglob('*.jpg'));p.unlink();self.opt(missing_policy='ask');self.assertEqual(self.go()['counts']['missing_needs_confirmation'],1);self.assertFalse(p.exists())
    def test_restore_verified_archive(self):
        self.add();self.go();p=next(self.target.rglob('*.jpg'));p.unlink();self.opt(missing_policy='restore');self.assertEqual(self.go()['counts']['published'],1);self.assertEqual(p.read_bytes(),b'abc')
    def test_restore_does_not_overwrite_modified(self):
        self.add();self.go();p=next(self.target.rglob('*.jpg'));p.write_bytes(b'bad');self.opt(missing_policy='restore');self.assertEqual(self.go()['counts']['changed'],1);self.assertEqual(p.read_bytes(),b'bad')
    def test_legacy_unknown_not_republished(self):
        self.add(legacy=True);self.assertEqual(self.go()['counts']['legacy_unknown'],1);self.assertFalse(list(self.target.rglob('*.jpg')))
    def test_legacy_verified_backfill(self):
        h,_,_=self.add(legacy=True);publish(self.root,self.pilot,self.r,destination=self.target,approved=True);self.assertEqual(self.go()['counts']['legacy_verified'],1);self.assertTrue(publication(self.c.db,self.r.rule_id,h))
    def test_layout_edit_preserves_fingerprint_and_prior_path(self):
        h,_,_=self.add();self.go();old=publication(self.c.db,self.r.rule_id,h)[0];f=rule_fingerprint(self.r);self.opt(group_folder=False,by_type=True,date_layout='month');self.assertEqual(f,rule_fingerprint(self.r));self.add(2,b'xyz','video');self.go();self.assertEqual(publication(self.c.db,self.r.rule_id,h)[0],old);self.assertTrue((self.target/'视频'/'2026'/'01').is_dir())
    def test_source_records_shared_digest(self):
        self.add(1);self.add(2);self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_source_versions').fetchone()[0],2);self.go();self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_publications').fetchone()[0],1);self.assertEqual(list_records(self.pilot,self.r)['total'],2)
    def test_collision_never_overwrite(self):
        self.add(1);self.add(2,b'xyz');self.go();self.assertEqual({p.read_bytes() for p in self.target.rglob('*.jpg')},{b'abc',b'xyz'})
    def test_invalid_template(self):
        for t in ('../evil','{unknown}','a/b','{素材日期'):
            with self.assertRaises(CoreError):validate_options({'image_template':t})
    def test_time_priority_and_layout(self):
        p=relative_path(self.r,{'by_type':True,'date_layout':'day'},'image',{'create_time':1767225600},Path('old.jpg'),'a'*64,{'capture':'2020-04-03T12:34:56'})
        self.assertEqual(p,Path('设计群/图片/2020/04/03/20200403_123456.jpg'))
    def test_missing_root_unavailable(self):
        root=self.target/'absent';self.assertEqual(local_state(root,root/'x.jpg','a'*64,3),'unavailable')
    def test_no_original_name_claim_for_generated_media(self):
        import json
        self.add();body=json.loads(self.c.db.execute('SELECT body FROM r4d_source_versions').fetchone()[0]);self.assertIsNone(body['original_name']);self.assertEqual(body['upstream_name'],'source.jpg')
    def test_exif_preserved_and_read(self):
        try:from PIL import Image
        except ImportError:self.skipTest('Pillow unavailable')
        p=self.target/'exif.jpg';im=Image.new('RGB',(2,2));e=im.getexif();e[36867]='2020:04:03 12:34:56';im.save(p,exif=e);before=p.read_bytes();self.assertEqual(metadata(p,'image')['capture'],'2020-04-03T12:34:56');self.assertEqual(p.read_bytes(),before)

    def test_reorg_copy_only_and_missing_skip(self):
        from r4d_archive import preview_reorg,execute_reorg
        h,_,_=self.add();h2,_,_=self.add(2,b'xyz');self.go();old=Path(publication(self.c.db,self.r.rule_id,h)[0]);missing=Path(publication(self.c.db,self.r.rule_id,h2)[0]);missing.unlink();self.opt(by_type=True)
        db=self.pilot/'configured.db';plan=preview_reorg(db,self.r,self.target,[h,h2]);self.assertEqual({j['state'] for j in plan['jobs']},{'ready','missing'});self.assertTrue(old.exists());self.assertFalse((self.target/'设计群'/'图片').exists())
        with self.assertRaises(CoreError):execute_reorg(db,self.r,self.target,[h,h2],plan)
        result=execute_reorg(db,self.r,self.target,[h,h2],plan,approved=True);self.assertIn('copied_verified',[j['state'] for j in result]);self.assertTrue(old.exists());self.assertFalse(missing.exists());self.assertEqual(Path(publication(self.c.db,self.r.rule_id,h)[0]).parent,self.target/'设计群'/'图片')
        again=preview_reorg(db,self.r,self.target,[h,h2]);self.assertEqual({j['state'] for j in again['jobs']},{'unchanged','missing'})
    def test_reorg_stale_plan_rejected(self):
        from r4d_archive import preview_reorg,execute_reorg
        h,_,_=self.add();self.go();self.opt(by_type=True);db=self.pilot/'configured.db';plan=preview_reorg(db,self.r,self.target,[h]);Path(plan['jobs'][0]['old']).write_bytes(b'bad')
        with self.assertRaisesRegex(CoreError,'PLAN_CHANGED'):execute_reorg(db,self.r,self.target,[h],plan,approved=True)

class AlbumNames(unittest.TestCase):
    def test_group_templates(self):
        from types import SimpleNamespace
        opts={'origin_date':'2023-02-28','video_template':'{素材日期}｜{主题名}｜{时间差}｜{素材时间}',
              'image_template':'{素材日期}｜{主题名}｜{素材时间}'}
        def name(k,t):
            return relative_path(SimpleNamespace(display_name='测试群聊'),opts,k,{},Path('x.mp4' if k=='video' else 'x.jpg'),'a'*64,{'capture':'2026-11-23T'+t}).name
        self.assertEqual(name('video','17:44:32'),'20261123｜测试群聊｜3岁8个月26天｜174432.mp4')
        self.assertEqual(name('image','17:53:39'),'20261123｜测试群聊｜175339.jpg')
        opts.update(topic_before='123',topic_after='班',image_template=opts['video_template'])
        self.assertEqual(name('image','17:53:39'),'20261123｜123测试群聊班｜3岁8个月26天｜175339.jpg')

    def test_family(self):
        from types import SimpleNamespace
        people=[dict(name='大宝',mode='child',enabled=True,start='',event='2023-02-28'),
                dict(name='小宝',mode='child',enabled=True,start='2026-09-23',event='2027-06-01')]
        opts=dict(subjects=people,topic_override='家庭',album_sep='_',name_join=' ',subject_join='+',time_policy='filename',
                  image_template='{主题名}｜{时间差}｜{素材时间}｜{时间来源}')
        def render(meta):
            return relative_path(SimpleNamespace(display_name='群'),opts,'image',{'original_name':None,'upstream_name':'IMG_20261123_174432.jpg'},Path('x.jpg'),'a'*64,meta).name
        self.assertEqual(render({}),'家庭_大宝 3岁8个月26天+小宝 孕期2个月_174432_原文件名.jpg')
        people[0]['enabled']=False
        self.assertEqual(render({'capture':'2027-06-01T01:02:03'}),'家庭_0天_010203_拍摄时间.jpg')
        people[1].update(mode='couple',event='')
        self.assertIn('相恋2个月',render({}))
        people[1]['event']='2026-10-23'
        self.assertIn('婚后1个月',render({}))
        people[1]['enabled']=False
        with self.assertRaises(CoreError):validate_options(opts)

    def test_new_template_omits_names_and_empty_date_segment(self):
        from r4d_archive import NEW_MEDIA_TEMPLATE,relative_path
        from types import SimpleNamespace
        people=[dict(name=n,mode='child',enabled=True,start='',event=d)
                for n,d in [('大宝','2023-02-28'),('小宝','2026-11-22')]]
        def render(count,kind='image',template=NEW_MEDIA_TEMPLATE):
            ext='.jpg' if kind=='image' else '.mp4'
            opts=dict(subjects=people[:count],album_sep='_',subject_join='+')
            opts[kind+'_template']=template
            return relative_path(SimpleNamespace(display_name='家庭'),opts,kind,{},Path('x'+ext),'a'*64,
                                 {'capture':'2026-11-23T17:44:32'}).name
        self.assertEqual(render(0),'20261123_家庭_174432.jpg')
        self.assertEqual(render(1),'20261123_家庭_3岁8个月26天_174432.jpg')
        self.assertEqual(render(2,'video'),'20261123_家庭_3岁8个月26天+1天_174432.mp4')
        self.assertIn('大宝3岁8个月26天+小宝1天',render(2,template='{姓名时间差}'))
        self.assertEqual(render(0,template='旅行_{素材日期}'),'旅行_20261123.jpg')

    def test_album_validation(self):
        from r4d_archive import original_timestamp
        for name in ('x_20261123_174432.jpg','IMG_20260230_012345.jpg','20261201.jpg',None):
            self.assertIsNone(original_timestamp(name))
        for opts in [dict(subjects=[{}]),dict(subjects='abc'),dict(name_join='/'),dict(album_sep='|'),dict(subjects=[{}]*5)]:
            with self.assertRaises(CoreError):validate_options(opts)

    def test_album_seconds(self):
        from r4d_archive import album_interval,album_values,datetime
        event='2024-02-29 12:34:56'
        when=datetime.fromisoformat('2024-03-01 13:37:59')
        self.assertEqual(album_interval(event,when),('1天1小时3分3秒','1天'))
        person=dict(name='',enabled=True,mode='child',start='2024-02-29 12:00:00',event=event)
        options=validate_options(dict(subjects=[person]))
        self.assertEqual(album_values(options,datetime.fromisoformat(event))['纯时间差'],'0小时0分0秒')
        self.assertEqual(album_values(options,datetime.fromisoformat('2024-02-29 12:34:55'))['纯时间差'],'孕期0小时34分55秒')
        with self.assertRaises(CoreError):validate_options(dict(origin_date='2024-01-01 24:00:00'))

    def test_calendar(self):
        from r4d_archive import album_interval,datetime
        for start,end,age,total in [('2024-02-29','2025-02-28','1岁','365天'),('2024-01-31','2024-02-29','1个月','29天'),('2024-01-01','2024-01-01','0天','0天'),('2024-01-02','2024-01-01','提前1天','提前1天')]:
            self.assertEqual(album_interval(start,datetime.fromisoformat(end)),(age,total))
        for date in ('','2023-02-29'):
            with self.assertRaises(CoreError):validate_options({'image_template':'{累计天数}','origin_date':date})

class FilingChoices(unittest.TestCase):
    def test_three_folders(self):
        from types import SimpleNamespace
        for kind,ext,folder in [('image','jpg','媒体类'),('video','mp4','媒体类'),('file','ZIP','程序类'),('file','msi','程序类'),('file','pdf','文档类'),('file','png','媒体类')]:
            path=relative_path(SimpleNamespace(display_name='g'),{'three_folders':True},kind,{},Path('item.'+ext),'a'*64,{})
            self.assertEqual(path.parent,Path('g',folder))
        self.assertEqual(validate_options({}),validate_options({'three_folders':False}))
        with self.assertRaises(CoreError):validate_options({'three_folders':1})

    def test_created_choice(self):
        from types import SimpleNamespace
        args=('image',{'metadata':{'digitized':'2020-02-03T04:05:06'}},Path('item.jpg'),'a'*64,{'capture':'2019-01-01T00:00:00'})
        for mode,expected in [('created','20200203_040506.jpg'),('auto','20190101_000000.jpg')]:
            self.assertEqual(relative_path(SimpleNamespace(display_name='g'),{'time_policy':mode},*args).name,expected)
        from r4d_archive import creation_hint
        self.assertIsNone(creation_hint({'container_creation':'0001-01-01T00:00:00Z'}))
        self.assertEqual(creation_hint({'container_creation':'2024-01-01T00:00:00Z'}).year,2024)
