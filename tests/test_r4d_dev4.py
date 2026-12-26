import unittest, json, hashlib, sqlite3, sys
from pathlib import Path
from unittest.mock import patch
import test_r4d_archive as fixtures
from product_service import Store,handle
from collection_core import CoreError
from r4d_archive import publication
from r4d_maintenance import automatic_recollect
from adapter import Result

class Dev4Tests(unittest.TestCase):
    setUp=fixtures.R4DArchiveTests.setUp;add=fixtures.R4DArchiveTests.add;go=fixtures.R4DArchiveTests.go;opt=fixtures.R4DArchiveTests.opt
    def request(self,cmd,**kw):
        with patch('r4d_maintenance.target_for',return_value=self.target):
            return handle(Store(self.root,self.root/'private'),{'command':'legacy','request':dict(command=cmd,rule_id=self.r.rule_id,revision=self.r.revision,**kw)})
    def pub(self,h):return Path(publication(self.c.db,self.r.rule_id,h)[0])
    def test_single_storage_duplicate_restart_and_backup_switch(self):
        self.c.configure_storage(self.root)
        self.assertTrue(self.c.single_copy)
        h,m,r=self.add()
        self.assertEqual(self.go()['counts']['published'],1)
        self.assertEqual(self.pub(h).read_bytes(),b'abc')
        self.assertTrue(self.c.already_archived(r,m))
        from dataclasses import replace
        from scan_recovery import RecoveryCollector
        self.c.close()
        self.c=RecoveryCollector(self.pilot,self.r,'wx')
        self.addCleanup(self.c.close)
        self.c.r4d_ledger=True
        self.c.configure_storage(self.root)
        self.c.configured_rule=replace(self.r,destination=str(self.target))
        self.add(2)
        self.assertEqual(self.go()['counts']['history_skipped'],1)
        self.assertEqual(len(list(self.target.rglob('*.jpg'))),1)
        for folder in ('outbox','archive'):
            self.assertFalse(any(p.is_file() for p in (self.pilot/folder).rglob('*')))
        option=self.root/'data/internal-backup.txt'
        option.write_text('on')
        self.c.configure_storage(self.root)
        other=self.add(3,b'other')[0];self.go()
        backup=next((self.pilot/'archive').rglob('*.jpg'))
        self.assertEqual(backup.read_bytes(),b'other')
        option.write_text('off')
        self.c.configure_storage(self.root)
        self.pub(other).unlink()
        self.assertEqual(self.request('asset_restore',digest=other,approved=True)['state'],'restored')
        self.assertEqual(self.pub(other).read_bytes(),backup.read_bytes())
        self.assertEqual(self.pub(h).read_bytes(),b'abc')
        self.assertEqual(len(list((self.pilot/'archive').rglob('*.jpg'))),1)

    def test_single_storage_crash_and_modified_target(self):
        self.c.configure_storage(self.root)
        h=self.add()[0]
        with patch('target_publish.copy_one',side_effect=OSError()):
            self.assertEqual(self.go()['counts']['failed'],1)
        stage=next((self.pilot/'outbox').rglob('*.jpg'))
        self.assertEqual(stage.read_bytes(),b'abc')
        with patch('r4d_archive.release_outbox',side_effect=OSError()):
            self.assertEqual(self.go()['counts']['failed'],1)
        self.assertTrue(stage.exists())
        self.pub(h).write_bytes(b'xyz')
        self.go()
        self.assertTrue(stage.exists())
        self.assertEqual(self.pub(h).read_bytes(),b'xyz')
        self.pub(h).write_bytes(b'abc')
        self.go()
        self.assertFalse(stage.exists())

    def test_single_storage_missing_exact_only(self):
        from full_media import IMAGE_QUALITIES
        self.c.configure_storage(self.root)
        h=self.add()[0];self.go()
        target=self.pub(h);target.unlink()
        self.assertEqual(self.request('asset_restore',digest=h,approved=True)['state'],'no_backup')
        calls=[]
        data=b'xyz'
        def extract(m,stage):
            calls.append(m.local_id)
            p=stage/'retrieved.jpg';p.write_bytes(data)
            return Result('local_media_verified',IMAGE_QUALITIES['mid'],str(p),hashlib.sha256(data).hexdigest(),len(data))
        def run():return automatic_recollect(self.root,self.pilot,self.r,extract,approved=True)
        with patch('r4d_maintenance.target_for',return_value=self.target):
            for mode in ('ignore','ask'):
                self.opt(missing_policy=mode);run()
                self.assertFalse(target.exists());self.assertFalse(calls)
            self.opt(missing_policy='restore')
            self.assertEqual(run()['source_unavailable_or_different'],1)
            self.assertFalse(target.exists())
            data=b'abc'
            self.c.db.execute('DELETE FROM r4d_recovery_attempts');self.c.db.commit()
            self.assertEqual(run()['recollected_exact'],1)
            self.assertEqual(target.read_bytes(),data)
            self.assertFalse(list((self.pilot/'archive').rglob('*.jpg')))
            target.write_bytes(b'new')
            run();self.assertEqual(target.read_bytes(),b'new')
            self.assertEqual(calls,[1,1])

    def test_single_storage_recovery_requires_same_video_tier(self):
        from full_media import VIDEO_HD
        from r4d_maintenance import recollect_exact
        self.c.configure_storage(self.root)
        h=self.add(kind='video')[0];self.go()
        target=self.pub(h);target.unlink()
        tier=VIDEO_HD
        def extract(m,stage,*,video_tier):
            self.assertEqual(video_tier,'video_cache_decoded')
            p=stage/'video.mp4';p.write_bytes(b'abc')
            return Result('local_media_verified',tier,str(p),h,3)
        def recover():
            return recollect_exact(self.root,self.pilot,self.r,dict(digest=h,approved=True),extract)['state']
        with patch('r4d_maintenance.target_for',return_value=self.target):
            self.assertEqual(recover(),'source_unavailable_or_different')
            self.assertFalse(target.exists())
            tier='video_cache_decoded'
            self.assertEqual(recover(),'recollected_exact')
            self.assertEqual(target.read_bytes(),b'abc')
            self.assertFalse(list((self.pilot/'archive').rglob('*.mp4')))

    def test_single_storage_attachment_and_offline(self):
        self.c.configure_storage(self.root)
        h=self.add(kind='file')[0]
        offline=self.target.with_name('offline')
        self.target.rename(offline)
        with self.assertRaisesRegex(CoreError,'INVALID_PUBLISH_ROOT'):self.go()
        self.assertTrue(list((self.pilot/'outbox').rglob('*.pdf')))
        offline.rename(self.target)
        self.go()
        self.assertEqual(self.pub(h).read_bytes(),b'abc')
        self.assertFalse(list((self.pilot/'outbox').rglob('*.pdf')))
        self.assertFalse(list((self.pilot/'archive').rglob('*.pdf')))

    def test_single_storage_quality_both_kinds(self):
        from full_media import IMAGE_QUALITIES,VIDEO_HD
        self.c.configure_storage(self.root)
        for i,(kind,tier,ext) in enumerate([('image',IMAGE_QUALITIES['original'],'.jpg'),('video',VIDEO_HD,'.mp4')],1):
            h,m,r=self.add(i,bytes([i]),kind)
            self.go()
            old=self.pub(h)
            data=bytes([i])*4
            p=self.pilot/'staging'/('best'+ext);p.write_bytes(data)
            best=hashlib.sha256(data).hexdigest()
            v=Result('local_media_verified',tier,str(p),best,len(data),original_name='source'+ext)
            self.c.upgrade_media(r,m,v)
            self.assertEqual(self.c.upgrade_media(r,m,v),'not_improved')
            self.go()
            self.assertEqual(self.pub(best).read_bytes(),data)
            self.assertFalse(old.exists())
            self.assertEqual(list(self.target.rglob('*'+ext)),[self.pub(best)])
            self.assertEqual(self.request('asset_missing')['rows'],[])
            self.go()
            self.assertFalse(old.exists())
            self.assertEqual(self.c.db.execute('SELECT digest,quality FROM items WHERE local_id=?',(i,)).fetchone(),(best,tier))
            self.assertFalse(list((self.pilot/'outbox').rglob('*'+ext)))
            self.assertFalse(list((self.pilot/'archive').rglob('*'+ext)))

    def promote_image(self,m,r,data=b'best'):
        from full_media import IMAGE_QUALITIES
        p=self.pilot/'staging'/'better.jpg';p.write_bytes(data)
        best=hashlib.sha256(data).hexdigest()
        result=Result('local_media_verified',IMAGE_QUALITIES['original'],str(p),best,len(data),original_name='source.jpg')
        self.assertEqual(self.c.upgrade_media(r,m,result),'upgraded_image')
        return best

    def test_single_storage_upgrade_shared_and_backup(self):
        h,m,r=self.add()
        _,other,_=self.add(2)
        self.go();old=self.pub(h)
        best=self.promote_image(m,r)
        self.go()
        self.assertEqual(old.read_bytes(),b'abc')
        self.assertEqual(self.pub(best).read_bytes(),b'best')
        self.promote_image(other,r)
        self.go()
        self.assertFalse(old.exists())
        self.assertEqual([x.read_bytes() for x in (self.pilot/'archive').rglob('*.jpg')],[b'best'])
        self.assertEqual(self.request('asset_missing')['rows'],[])

    def test_single_storage_upgrade_retirement_resume(self):
        from r4d_archive import list_records,version_page
        self.c.configure_storage(self.root)
        h,m,r=self.add();self.go();old=self.pub(h)
        best=self.promote_image(m,r)
        unlink=Path.unlink
        def interrupted(p,*a,**kw):
            if p==old:raise PermissionError()
            return unlink(p,*a,**kw)
        with patch.object(Path,'unlink',interrupted):
            self.assertEqual(self.go()['counts']['failed'],1)
        self.assertTrue(old.exists())
        self.assertEqual(self.pub(best).read_bytes(),b'best')
        self.go()
        self.assertFalse(old.exists())
        self.assertEqual(list_records(self.pilot,self.r,publication_filter='multiple')['total'],0)
        self.assertEqual(len(list_records(self.pilot,self.r)['rows'][0]['versions']),1)
        self.assertEqual(version_page(self.pilot,self.r)['rows'][0]['versions'],1)
        self.assertEqual(self.c.db.execute('SELECT count(*) FROM media_versions').fetchone()[0],2)
        self.add(2,b'abc');self.go()
        self.assertEqual(self.pub(h).read_bytes(),b'abc')

    def test_single_storage_upgrade_failure_then_retry(self):
        self.c.configure_storage(self.root)
        h,m,r=self.add();self.go();old=self.pub(h)
        best=self.promote_image(m,r)
        with patch('target_publish.copy_one',side_effect=OSError()):
            self.assertEqual(self.go()['counts']['failed'],1)
        self.assertEqual(old.read_bytes(),b'abc')
        self.go()
        self.assertFalse(old.exists())
        self.assertEqual(self.pub(best).read_bytes(),b'best')

    def test_single_storage_upgrade_preserves_modified_or_unowned(self):
        self.c.configure_storage(self.root)
        h,m,r=self.add();self.go();old=self.pub(h)
        old.write_bytes(b'xyz')
        self.promote_image(m,r)
        self.go()
        self.assertEqual(old.read_bytes(),b'xyz')
        h,m,r=self.add(2,b'legacy');self.go();legacy=self.pub(h)
        with self.c.db:
            self.c.db.execute("DELETE FROM r4d_publication_events WHERE digest=? AND state LIKE 'owned:%'",(h,))
        self.promote_image(m,r,b'new')
        self.go()
        self.assertEqual(legacy.read_bytes(),b'legacy')

    def test_missing_pagination_and_exclusions(self):
        hs=[self.add(i,bytes([i]))[0] for i in range(1,5)];self.go()
        for h in hs[:3]:self.pub(h).unlink()
        self.request('asset_exclude',digest=hs[0],approved=True,excluded=True)
        first=self.request('asset_missing',limit=1);second=self.request('asset_missing',limit=1,after=first['next_after']);third=self.request('asset_missing',limit=1,after=second['next_after'])
        self.assertEqual({first['rows'][0]['digest'],second['rows'][0]['digest']},set(hs[1:3]));self.assertEqual(third['rows'],[]);self.assertFalse(self.pub(hs[1]).exists())
    def test_batch_recovery_approval_and_isolation(self):
        h=self.add()[0];h2=self.add(2,b'xyz')[0];self.go();p=self.pub(h);p2=self.pub(h2);p.unlink();p2.write_bytes(b'other')
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('asset_batch_restore',digests=[h,h2])
        self.assertFalse(p.exists());out=self.request('asset_batch_restore',digests=[h2,h],approved=True);self.assertEqual([x['state'] for x in out],['failed','restored']);self.assertEqual(p.read_bytes(),b'abc');self.assertEqual(p2.read_bytes(),b'other')
    def test_duplicate_selection_rejected(self):
        h=self.add()[0];self.go();self.pub(h).unlink()
        with self.assertRaisesRegex(CoreError,'INVALID_SELECTION'):self.request('asset_batch_restore',digests=[h,h],approved=True)
    def test_historical_root_locate_and_check(self):
        h=self.add()[0];self.go();p=self.pub(h);other=self.target.parent/'old-root';other.mkdir();q=other/'moved.jpg';p.rename(q)
        with self.assertRaisesRegex(CoreError,'LOCATE'):self.request('asset_locate',digest=h,approved=True,path=str(q))
        with patch('r4d_maintenance.historical_roots',return_value=(other,self.target)):
            self.request('asset_locate',digest=h,approved=True,path=str(q));self.assertEqual(self.request('asset_check',digest=h)['state'],'present');q.unlink();self.assertEqual(self.request('asset_check',digest=h)['state'],'missing');other.rmdir();self.assertEqual(self.request('asset_check',digest=h)['state'],'unavailable')
    def test_recovery_cooldown_fairness(self):
        hashes=[self.add(i,bytes([i]))[0] for i in range(1,3)];self.go();self.opt(missing_policy='restore')
        for h in hashes:self.pub(h).unlink()
        for p in (self.pilot/'archive').rglob('*.jpg'):p.unlink()
        calls=[]
        def extract(m,stage):calls.append(m.local_id);return Result('pending')
        with patch('r4d_maintenance.target_for',return_value=self.target):
            self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,extract,approved=True,budget=1)['source_unavailable_or_different'],1)
            self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,extract,approved=True,budget=1)['source_unavailable_or_different'],1)
            out=automatic_recollect(self.root,self.pilot,self.r,extract,approved=True,budget=1)
        self.assertEqual(set(calls),{1,2});self.assertEqual(len(calls),2);self.assertEqual(out['deferred_cooldown'],2)
    def test_batch_rename_preview_conflict_stale_undo(self):
        h=self.add()[0]
        self.go()
        old=self.pub(h)
        self.opt(image_template='家庭_{素材日期}_{素材时间}',date_layout='year',folder_name='new-folder')
        def request(apply=False,undo=False,**kw):
            q=dict(rules=[dict(rule_id=self.r.rule_id,revision=self.r.revision)],undo=undo,**kw)
            with patch('batch_rename.historical_roots',return_value=(self.target,)):
                return self.request('rename_apply' if apply else 'rename_preview',**q)
        preview=request()
        job,=preview['jobs']
        self.assertEqual(job['state'],'ready')
        dst=Path(job['new'])
        self.assertEqual(dst.parent,old.parent)
        self.assertTrue(dst.name.startswith('家庭_'))
        self.assertTrue(old.is_file())
        self.assertFalse(dst.exists())
        with self.assertRaisesRegex(CoreError,'APPROVAL'):request(True,token=preview['token'])
        dst.write_bytes(b'other')
        self.assertEqual(request()['jobs'][0]['state'],'target_conflict')
        with self.assertRaisesRegex(CoreError,'PLAN_CHANGED'):request(True,approved=True,token=preview['token'])
        self.assertEqual(dst.read_bytes(),b'other')
        dst.unlink()
        with patch('batch_rename._backup',side_effect=OSError):
            with self.assertRaises(OSError):request(True,approved=True,token=request()['token'])
        self.assertTrue(old.exists())
        if sys.platform!='win32':return
        done=request(True,approved=True,token=request()['token'])
        self.assertEqual(done['jobs'][0]['state'],'renamed')
        self.assertEqual(self.pub(h),dst)
        self.assertEqual(dst.read_bytes(),b'abc')
        self.assertFalse(old.exists())
        self.assertEqual(request()['jobs'][0]['state'],'unchanged')
        self.assertEqual(len(list(self.pilot.parent.glob('pre-rename-*'))),1)
        back=request(undo=True)
        self.assertEqual(request(True,undo=True,approved=True,token=back['token'])['jobs'][0]['state'],'undone')
        self.assertEqual(self.pub(h),old)
        self.assertEqual(old.read_bytes(),b'abc')
        self.assertFalse(dst.exists())
        self.assertEqual(request(undo=True)['jobs'],[])

    @unittest.skipUnless(sys.platform=='win32','Windows non-overwriting rename')
    def test_batch_rename_three_groups_recovery(self):
        from scan_recovery import RecoveryCollector
        from full_media import MediaPolicy
        from r4d_archive import validate_options
        refs=[]; renamed=[]
        for i in range(3):
            if i:
                self.r=self.store.create(dict(account='a',chat='group'+str(i)+'@chatroom',display_name='群'+str(i),
                    destination=r'C:\Archive\Test',layout=validate_options({})))
                self.c=RecoveryCollector(self.pilot,self.r,'wx')
                self.addCleanup(self.c.close)
                self.c.save_policy(MediaPolicy('local_high','prefer_high'))
            self.c.r4d_ledger=True
            from collection_core import Rule
            from adapter import Message,Result
            from full_media import IMAGE_QUALITIES
            data=bytes([i]);h=hashlib.sha256(data).hexdigest()
            tmp=self.pilot/'staging'/f'multi{i}.jpg';tmp.write_bytes(data)
            m=Message('a',self.r.chat,'s',1,1,'image','sender',1767225600)
            self.c.process(Rule(self.r.rule_id,'a',self.r.chat),m,Result('local_media_verified',IMAGE_QUALITIES['mid'],str(tmp),h,1,original_name='source.jpg'))
            report=self.go()
            self.assertIsNotNone(publication(self.c.db,self.r.rule_id,h),(i,report,list(self.c.db.execute('select state,reason from items'))))
            renamed.append(self.pub(h))
            self.opt(image_template=f'组{i}_{{素材日期}}')
            refs.append(dict(rule_id=self.r.rule_id,revision=self.r.revision))
        def run(apply=False,undo=False,**kw):
            with patch('batch_rename.historical_roots',return_value=(self.target,)):
                return self.request('rename_apply' if apply else 'rename_preview',rules=refs,undo=undo,**kw)
        preview=run()
        self.assertEqual(len(preview['jobs']),3)
        plan=run(True,approved=True,token=preview['token'])
        self.assertEqual([j['state'] for j in plan['jobs']],['renamed']*3)
        # Simulate interruption after the filesystem rename but before undo bookkeeping.
        j=plan['jobs'][0]
        with self.c.db:self.c.db.execute("UPDATE wmf_renames SET state='restoring' WHERE old=?",(j['old'],))
        Path(j['new']).rename(j['old'])
        result=run(True,True,approved=True,token=run(undo=True)['token'])
        self.assertEqual([j['state'] for j in result['jobs']],['undone']*3)
        self.assertEqual([p.read_bytes() for p in renamed],[bytes([i]) for i in range(3)])

    def test_batch_rename_detects_collisions_and_modified_content(self):
        h=self.add()[0]
        self.add(2,b'xyz')
        self.go()
        self.opt(image_template='same')
        def run(apply=False,**kw):
            with patch('batch_rename.historical_roots',return_value=(self.target,)):
                return self.request('rename_apply' if apply else 'rename_preview',
                    rules=[dict(rule_id=self.r.rule_id,revision=self.r.revision)],undo=False,**kw)
        self.assertEqual([x['state'] for x in run()['jobs']],['target_conflict']*2)
        self.opt(image_template='new_{短摘要}')
        old=self.pub(h)
        old.write_bytes(b'bad')
        plan=run()
        if sys.platform!='win32':return
        results=run(True,approved=True,token=plan['token'])
        self.assertEqual(sorted(j['state'] for j in results['jobs']),['changed','renamed'])
        self.assertEqual(old.read_bytes(),b'bad')

    def test_copy_naming_scoped_atomic_and_optional_details(self):
        from r4d_archive import validate_options,NEW_MEDIA_TEMPLATE
        from rule_store import RuleStore
        def make(name,account='a'):
            return self.store.create(dict(account=account,chat=name+'@chatroom',display_name=name,
                destination=r'C:\Archive\Other',layout=validate_options(dict(
                topic_override='原主题',origin_date='2020-04-05',prefix='原前缀',time_policy='send',
                date_layout='year',missing_policy='ask',folder_name=name))))
        one,two,other=make('one'),make('two'),make('other','b')
        ref=lambda r:dict(rule_id=r.rule_id,revision=r.revision)
        get=lambda r:next(x for x in self.store.list() if x.rule_id==r.rule_id)
        draft=dict(image_template=NEW_MEDIA_TEMPLATE,video_template='{主题名}｜{素材时间}',
                   album_sep='_',topic_override='新主题',prefix='新前缀',time_policy='created',
                   subjects=[dict(enabled=True,name='小明',start='',event='2022-04-01',mode='child')])
        args=dict(layout=draft,details=False,targets=[ref(one),ref(two)])
        before=self.store.list()
        view=self.request('naming_preview',**args)
        self.assertEqual(view['changed'],2)
        self.assertIn('原主题',view['rows'][0]['files'][0])
        self.assertEqual(self.store.list(),before)
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('naming_apply',**args)
        def apply(**updates):return self.request('naming_apply',approved=True,**(args|updates))
        for bad in ([],[ref(one)]*2,[ref(self.r)],[ref(one),ref(other)],[ref(one),dict(ref(two),revision=99)]):
            with self.assertRaises(CoreError):apply(targets=bad)
        save=RuleStore._save
        def fail(store,c,r,create):
            if r.rule_id==two.rule_id:raise CoreError('FAULT')
            save(store,c,r,create)
        with patch.object(RuleStore,'_save',fail):
            with self.assertRaisesRegex(CoreError,'FAULT'):apply()
        self.assertEqual(self.store.list(),before)
        self.assertEqual(apply()['changed'],2)
        for r in (one,two):
            after=get(r)
            self.assertEqual(after.layout,r.layout|{k:draft[k] for k in ('image_template','video_template','album_sep')})
            self.assertEqual(after.revision,r.revision+1)
        self.assertEqual(get(self.r),self.r)
        self.assertEqual(get(other),other)
        with self.assertRaisesRegex(CoreError,'REVISION'):apply()
        self.assertEqual(apply(targets=[ref(get(one))])['changed'],0)
        self.assertEqual(apply(targets=[ref(get(one))],details=True)['changed'],1)
        self.assertNotIn('origin_date',get(one).layout)
        self.assertEqual(get(one).layout['subjects'],draft['subjects'])
        self.assertEqual(get(one).layout['topic_override'],'新主题')
        self.assertEqual(get(two).layout['topic_override'],'原主题')

    def test_defaults_not_retroactive(self):
        before=self.store.list();self.assertEqual(self.request('defaults_get')['missing_policy'],'ignore')
        for field in ('image_template','video_template'):
            self.assertEqual(self.request('defaults_get')[field],'{素材日期}｜{主题名}｜{纯时间差}｜{素材时间}')
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('defaults_set',layout={'missing_policy':'ask'})
        with self.assertRaisesRegex(CoreError,'INVALID_DEFAULT_LAYOUT'):self.request('defaults_set',layout={'folder_name':'same'},approved=True)
        self.request('defaults_set',layout={'missing_policy':'ask','by_type':True},approved=True);self.assertEqual(self.request('defaults_get')['missing_policy'],'ask');self.assertTrue(self.request('defaults_get')['by_type']);self.assertEqual(self.store.list(),before)
    def test_quality_summary(self):
        self.add();self.go();info=self.request('quality_overview');self.assertEqual(sum(x['count'] for x in info['archived']),1);self.assertEqual(info['pending'],[])
    def reorg(self):
        h=self.add()[0];self.go();old=self.pub(h);self.opt(by_type=True);p=self.request('reorg_preview',digests=[h]);tid=self.request('reorg_start',digests=[h],plan=p,approved=True)['task_id'];self.request('reorg_step',task_id=tid,approved=True);return h,old,self.pub(h),tid
    def test_cleanup_preview_confirm_and_restore(self):
        h,old,new,tid=self.reorg();plan=self.request('reorg_cleanup_preview',task_id=tid);self.assertEqual(plan['jobs'][0]['state'],'ready');self.assertTrue(old.exists())
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('reorg_cleanup_apply',task_id=tid,plan=plan)
        result=self.request('reorg_cleanup_apply',task_id=tid,plan=plan,approved=True)[0];self.assertEqual(result['state'],'retained');self.assertFalse(old.exists());self.assertEqual(new.read_bytes(),b'abc');self.assertEqual(Path(result['retained_path']).read_bytes(),b'abc');self.assertEqual(self.pub(h),new)
        result=self.request('reorg_cleanup_restore',task_id=tid,approved=True)[0];self.assertEqual(result['state'],'old_restored');self.assertEqual(old.read_bytes(),b'abc');self.assertEqual(self.pub(h),new)
    def test_cleanup_reject_stale_and_shared(self):
        h,old,new,tid=self.reorg();plan=self.request('reorg_cleanup_preview',task_id=tid);old.write_bytes(b'other')
        with self.assertRaisesRegex(CoreError,'PLAN_CHANGED'):self.request('reorg_cleanup_apply',task_id=tid,plan=plan,approved=True)
        old.write_bytes(b'abc')
        with self.c.db:self.c.db.execute('INSERT INTO r4d_publications VALUES(?,?,?,?,?,?,?)',('other',h,str(old),1,3,'saved','x'))
        self.assertEqual(self.request('reorg_cleanup_preview',task_id=tid)['jobs'][0]['state'],'shared_reference');self.assertTrue(old.exists())
    def test_cleanup_reject_new_changed(self):
        h,old,new,tid=self.reorg();new.write_bytes(b'other');plan=self.request('reorg_cleanup_preview',task_id=tid);self.assertEqual(plan['jobs'][0]['state'],'new_not_verified');self.assertEqual(self.request('reorg_cleanup_apply',task_id=tid,plan=plan,approved=True),[]);self.assertTrue(old.exists())

class Dev4PackagingTests(unittest.TestCase):
    def test_matching_bootstrap_action_open_and_version(self):
        project=Path(__file__).resolve().parents[1];p=project/'StartProductR4.ps1';h=hashlib.sha256(p.read_bytes()).hexdigest().upper();action=next((project/'quicker').glob('*DEV4.v2.json'));data=json.loads(action.read_text(encoding='utf-8-sig'));text=action.read_text(encoding='utf-8-sig');self.assertEqual(data['Id'],'a5cde030-ad78-41e0-8ca8-78a2cbc2a04f');self.assertIn(h,text);self.assertIn(h,(project/'OpenProductS4.cmd').read_text(encoding='utf-8-sig'));self.assertIn('S4-R4-D-DEV4',data['Presentation']['Title']);self.assertIn('WMF_RESULT:HANDOFF',text)
        for path in ('src/ProductUI/Program.cs','src/ProductUI/InstanceRouter.cs','src/product_service.py','src/foundation.py','StartProductR4.ps1','VerifyR4D.cmd'):
            self.assertIn('S4-R4-D-DEV4',(project/path).read_text(encoding='utf-8-sig'))

    def test_source_manifest_integrity(self):
        project=Path(__file__).resolve().parents[1];manifest=project/'DEV4.source-manifest.json';data=json.loads(manifest.read_text(encoding='utf-8-sig'));self.assertEqual(data['version'],'S4-R4-D-DEV4');expected={str(p.relative_to(project).as_posix()) for p in (project/'src').rglob('*') if p.is_file() and p.suffix in ('.py','.cs','.csproj') and not {'bin','obj','__pycache__'}&set(p.parts)};self.assertTrue(expected<=set(x['path'] for x in data['files']))
        for x in data['files']:self.assertEqual(hashlib.sha256((project/x['path']).read_bytes()).hexdigest(),x['sha256'],x['path'])
        h=hashlib.sha256(manifest.read_bytes()).hexdigest().upper();self.assertIn(h,next((project/'quicker').glob('*DEV4.v2.json')).read_text(encoding='utf-8-sig'));self.assertIn(h,(project/'OpenProductS4.cmd').read_text(encoding='utf-8-sig'))
