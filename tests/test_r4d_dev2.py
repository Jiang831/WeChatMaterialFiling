import json, sqlite3, unittest, shutil, subprocess
from pathlib import Path
from dataclasses import replace
from unittest.mock import patch
from test_r4d_archive import R4DArchiveTests as ArchiveFixture
from collection_core import CoreError
from adapter import Result
from full_media import FullMediaCollector, MediaPolicy, effective_policy, IMAGE_QUALITIES
from product_service import Store, handle, scope
from product_plan import validate_plan
from configured_pilot import rule_fingerprint
from r4d_archive import publication, metadata
from r4d_maintenance import maintenance, recollect_exact

# Reuse fixture setup only, not inherited tests (avoid double-counting baseline tests).
class LifecycleTests(unittest.TestCase):
    setUp=ArchiveFixture.setUp
    add=ArchiveFixture.add
    go=ArchiveFixture.go
    opt=ArchiveFixture.opt
    def request(self,cmd,**kw):
        q=dict(command=cmd,rule_id=self.r.rule_id,revision=self.r.revision,**kw)
        with patch('r4d_maintenance.target_for',return_value=self.target):
            return handle(Store(self.root,self.root/'private'),{'command':'legacy','request':q})
    def pub(self,h):return Path(publication(self.c.db,self.r.rule_id,h)[0])
    def test_atomic_policy_layout(self):
        old=self.r;self.request('rule_config',approved=True,layout=old.layout|{'by_type':True},quality_override={'image':'all','video':'all'})
        self.r=self.store.list()[0];self.assertEqual(self.r.revision,old.revision+1);self.assertTrue(self.r.layout['by_type']);self.assertEqual(rule_fingerprint(self.r),rule_fingerprint(old))
        self.assertEqual(scope(self.root)[1]['rules'][0]['media_policy'],{'image':'all','video':'all'})
        self.assertEqual(validate_plan(self.store,scope(self.root)[2])[0],[self.r])
        with __import__('contextlib').closing(FullMediaCollector(self.pilot,self.r,'wx')) as c:self.assertEqual(c.policy,MediaPolicy('all','all'))
    def test_invalid_policy_no_save(self):
        with self.assertRaises(CoreError):self.request('rule_config',approved=True,layout=self.r.layout|{'by_type':True},quality_override={'image':'bad','video':'all'})
        self.assertEqual(self.store.list()[0],self.r)
    def test_stale_policy_no_save(self):
        old=self.r;self.opt(by_type=True)
        with self.assertRaisesRegex(CoreError,'REVISION'):handle(Store(self.root,self.root/'private'),{'command':'legacy','request':{'command':'rule_config','rule_id':old.rule_id,'revision':old.revision,'approved':True,'layout':old.layout,'quality_override':{'image':'all','video':'all'}}})
    def test_policy_disabled_rule(self):
        self.r=self.store.edit(self.r.rule_id,self.r.revision,{'enabled':False})
        self.request('rule_config',approved=True,layout=self.r.layout,quality_override={'image':'all','video':'all'});self.assertFalse(self.store.list()[0].enabled)
    def test_exclude_and_reenable(self):
        h,_,_=self.add();self.go();p=self.pub(h);p.unlink();self.opt(missing_policy='restore')
        self.request('asset_exclude',digest=h,approved=True,excluded=True);self.assertEqual(self.go()['counts']['history_skipped'],1);self.assertFalse(p.exists())
        self.request('asset_exclude',digest=h,approved=True,excluded=False);self.go();self.assertTrue(p.exists())
    def test_manual_restore(self):
        h,_,_=self.add();self.go();p=self.pub(h);p.unlink();self.assertEqual(self.request('asset_check',digest=h)['state'],'missing')
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('asset_restore',digest=h)
        self.assertEqual(self.request('asset_restore',digest=h,approved=True)['state'],'restored');self.assertEqual(p.read_bytes(),b'abc')
    def test_restore_conflicting_content(self):
        h,_,_=self.add();self.go();p=self.pub(h);p.write_bytes(b'bad')
        with self.assertRaisesRegex(CoreError,'TARGET_NOT_CONFIRMED'):self.request('asset_restore',digest=h,approved=True)
        self.assertEqual(p.read_bytes(),b'bad')
    def test_locate_correct_bytes_only(self):
        h,_,_=self.add();self.go();p=self.pub(h);new=self.target/'moved.jpg';p.rename(new);wrong=self.target/'wrong.jpg';wrong.write_bytes(b'bad')
        with self.assertRaisesRegex(CoreError,'LOCATE'):self.request('asset_locate',digest=h,approved=True,path=str(wrong))
        self.request('asset_locate',digest=h,approved=True,path=str(new));self.assertEqual(self.pub(h),new);self.assertFalse(p.exists())
    def test_reorg_command(self):
        h,_,_=self.add();self.go();p=self.pub(h);self.opt(by_type=True);plan=self.request('reorg_preview',digests=[h]);self.assertEqual(plan['jobs'][0]['state'],'ready')
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('reorg_apply',digests=[h],plan=plan)
        self.assertEqual(self.request('reorg_apply',digests=[h],plan=plan,approved=True)[0]['state'],'copied_verified');self.assertTrue(p.exists());self.assertEqual(self.pub(h).parent.name,'图片')
    def test_recollect_exact_and_different(self):
        h,m,_=self.add();self.go();p=self.pub(h);p.unlink();archive=next((self.pilot/'archive').rglob('*.jpg'));archive.unlink()
        def extract(msg,stage):
            self.assertEqual(msg,m);f=stage/'actual.jpg';f.write_bytes(b'abc');return Result('local_media_verified',IMAGE_QUALITIES['mid'],str(f),h,3,original_name='photo.jpg')
        q={'digest':h,'approved':True}
        with patch('r4d_maintenance.target_for',return_value=self.target):
            fail=recollect_exact(self.root,self.pilot,self.r,q,lambda *args:Result('pending'));self.assertEqual(fail['state'],'source_unavailable_or_different');self.assertFalse(p.exists());self.assertEqual(publication(self.c.db,self.r.rule_id,h)[3],'saved')
            self.assertEqual(recollect_exact(self.root,self.pilot,self.r,q,extract)['state'],'recollected_exact');self.assertEqual(p.read_bytes(),b'abc');self.assertEqual(archive.read_bytes(),b'abc')
    def test_recollect_lower_quality_rejected(self):
        h,_,_=self.add();self.go();p=self.pub(h);p.unlink()
        def extract(m,stage):
            f=stage/'actual.jpg';f.write_bytes(b'abc');return Result('local_media_verified',IMAGE_QUALITIES['thumb'],str(f),h,3)
        with patch('r4d_maintenance.target_for',return_value=self.target):self.assertEqual(recollect_exact(self.root,self.pilot,self.r,{'digest':h,'approved':True},extract)['state'],'source_unavailable_or_different')
        self.assertFalse(p.exists())
    def test_preview_actual_engine(self):
        opt=self.r.layout|{'by_type':True,'date_layout':'month'};data=self.request('layout_preview',layout=opt)
        self.assertEqual(len(data['paths']),3);self.assertTrue(all('设计群' in p for p in data['paths']));self.assertIn('图片',data['paths'][0])
    def test_video_generic_creation_not_capture(self):
        fake=type('Result',(),{'stdout':json.dumps({'format':{'tags':{'creation_time':'2021-01-02T00:00:00Z'}},'streams':[]}).encode()})()
        with patch('shutil.which',return_value='ffprobe'),patch('subprocess.run',return_value=fake):
            m=metadata(self.target/'x.mp4','video');self.assertEqual(m['container_creation'],'2021-01-02T00:00:00Z');self.assertNotIn('capture',m)
    def test_video_explicit_capture(self):
        fake=type('Result',(),{'stdout':json.dumps({'format':{'tags':{'com.apple.quicktime.creationdate':'2021-01-02T03:04:05+08:00'}},'streams':[]}).encode()})()
        with patch('shutil.which',return_value='ffprobe'),patch('subprocess.run',return_value=fake):self.assertEqual(metadata(self.target/'x.mov','video')['capture'],'2021-01-02T03:04:05+08:00')

    def test_cross_root_reorg_explicit_history(self):
        from r4d_archive import preview_reorg, execute_reorg
        h,_,_=self.add();self.go();old=self.pub(h);new=self.target.parent/'new';new.mkdir();db=self.pilot/'configured.db'
        self.assertEqual(preview_reorg(db,self.r,new,[h])['jobs'][0]['state'],'outside_historical_roots')
        plan=preview_reorg(db,self.r,new,[h],source_roots=(self.target,new));self.assertEqual(plan['jobs'][0]['state'],'ready')
        result=execute_reorg(db,self.r,new,[h],plan,approved=True,source_roots=(self.target,new));self.assertEqual(result[0]['state'],'copied_verified');self.assertTrue(old.exists());self.assertEqual(self.pub(h).read_bytes(),b'abc');self.assertTrue(self.pub(h).is_relative_to(new))
    def test_legacy_policy_command_updates_authority(self):
        self.request('rule_config',approved=True,layout=self.r.layout,quality_override={'image':'all','video':'all'});self.r=self.store.list()[0]
        self.request('policy',approved=True,account=self.r.account,image='local_high',video='prefer_high');self.r=self.store.list()[0];self.assertEqual(scope(self.root)[1]['rules'][0]['media_policy'],{'image':'local_high','video':'prefer_high'})

del ArchiveFixture
