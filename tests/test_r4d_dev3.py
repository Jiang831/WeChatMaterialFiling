import unittest, sqlite3, json
from pathlib import Path
from unittest.mock import patch
from contextlib import closing
from test_r4d_archive import R4DArchiveTests as Fixture
from product_service import Store,handle
from collection_core import CoreError
from configured_pilot import rule_fingerprint
from r4d_archive import publication,list_records
from r4d_rule_edit import signature
from scan_recovery import RecoveryCollector

class Dev3Tests(unittest.TestCase):
    setUp=Fixture.setUp;add=Fixture.add;go=Fixture.go;opt=Fixture.opt
    def request(self,cmd,**kw):
        with patch('r4d_maintenance.target_for',return_value=self.target):
            return handle(Store(self.root,self.root/'private'),{'command':'legacy','request':dict(command=cmd,rule_id=self.r.rule_id,revision=self.r.revision,**kw)})
    def edit(self,**scope):
        result=self.request('rule_config',layout=self.r.layout,quality_override={'image':'local_high','video':'prefer_high'},approved=True,scope=scope);self.r=self.store.list()[0];return result
    def prepare(self,count=2):
        hashes=[self.add(i+1,bytes([i+1]))[0] for i in range(count)];self.go();self.opt(by_type=True)
        plan=self.request('reorg_preview',digests=hashes);return hashes,plan
    def test_scope_atomic_rebind(self):
        h,_,_=self.add();self.go();old=self.r;path=publication(self.c.db,old.rule_id,h)[0];self.edit(display_name='新名称',kinds=['image'],start_date='2025-01-01')
        self.assertEqual(self.r.rule_id,old.rule_id);self.assertEqual(publication(self.c.db,self.r.rule_id,h)[0],path)
        self.assertEqual(self.c.db.execute('SELECT fingerprint FROM rule_bindings WHERE id=?',(old.rule_id,)).fetchone()[0],rule_fingerprint(self.r))
        self.assertEqual(self.c.db.execute('SELECT signature FROM rules WHERE id=?',(old.rule_id,)).fetchone()[0],signature(self.r))
        with closing(RecoveryCollector(self.pilot,self.r,'wx')) as c:self.assertEqual(c.configured_rule,self.r)
        self.assertEqual(self.go()['counts']['history_skipped'],1)
    def test_scope_reject_stale_binding(self):
        self.add();old=self.r
        with self.c.db:self.c.db.execute("UPDATE rule_bindings SET fingerprint='bad'")
        with self.assertRaisesRegex(CoreError,'MIGRATION_CONFLICT'):self.edit(display_name='new')
        self.assertEqual(self.store.list()[0],old)
    def test_scope_invalid_dates_atomic(self):
        old=self.r
        with self.assertRaises(CoreError):self.edit(start_date='2026-01-03',end_date='2026-01-01')
        self.assertEqual(self.store.list()[0],old)
    def test_scope_no_unauthorized_old_publication(self):
        self.add();self.edit(start_date='2026-02-01');self.assertEqual(self.go()['counts']['date_scope_unverified_or_excluded'],1);self.assertFalse(list(self.target.rglob('*.jpg')))
    def test_reorg_pause_resume(self):
        hs,plan=self.prepare();t=self.request('reorg_start',digests=hs,plan=plan,approved=True);tid=t['task_id'];self.assertEqual(t['done'],0)
        t=self.request('reorg_step',task_id=tid,approved=True);self.assertEqual(t['done'],1)
        self.assertEqual(self.request('reorg_pause',task_id=tid,approved=True)['state'],'paused')
        with self.assertRaisesRegex(CoreError,'PAUSED'):self.request('reorg_step',task_id=tid,approved=True)
        t=self.request('reorg_step',task_id=tid,approved=True,resume=True);self.assertEqual(t['state'],'completed');self.assertEqual(t['done'],2);self.assertEqual(len(list(self.target.rglob('*.jpg'))),4)
        self.assertEqual(self.request('reorg_step',task_id=tid,approved=True)['done'],2)
    def test_reorg_cancel_remaining(self):
        hs,plan=self.prepare();tid=self.request('reorg_start',digests=hs,plan=plan,approved=True)['task_id'];self.request('reorg_step',task_id=tid,approved=True)
        t=self.request('reorg_cancel',task_id=tid,approved=True);self.assertEqual(t['state'],'cancelled');self.assertEqual({s['state'] for s in t['steps']},{'copied_verified','cancelled'});self.assertEqual(len(list(self.target.rglob('*.jpg'))),3)
    def test_reorg_stale_rule(self):
        hs,plan=self.prepare();tid=self.request('reorg_start',digests=hs,plan=plan,approved=True)['task_id'];self.opt(by_sender=True)
        with self.assertRaisesRegex(CoreError,'RULE_CHANGED'):self.request('reorg_step',task_id=tid,approved=True)
        self.assertEqual(self.request('reorg_cancel',task_id=tid,approved=True)['state'],'cancelled')
    def test_reorg_existing_copy_replay(self):
        hs,plan=self.prepare(1);tid=self.request('reorg_start',digests=hs,plan=plan,approved=True)['task_id'];j=plan['jobs'][0];dst=Path(j['new']);dst.parent.mkdir(parents=True,exist_ok=True);dst.write_bytes(Path(j['old']).read_bytes())
        with self.c.db:self.c.db.execute("UPDATE r4d_reorg_steps SET state='running' WHERE task_id=?",(tid,))
        self.assertEqual(self.request('reorg_step',task_id=tid,approved=True)['state'],'completed');self.assertEqual(len(list(self.target.rglob('*.jpg'))),2)
    def test_reorg_conflict_no_overwrite(self):
        hs,plan=self.prepare(1);tid=self.request('reorg_start',digests=hs,plan=plan,approved=True)['task_id'];dst=Path(plan['jobs'][0]['new']);dst.parent.mkdir(parents=True,exist_ok=True);dst.write_bytes(b'other');t=self.request('reorg_step',task_id=tid,approved=True);self.assertEqual(t['state'],'partial');self.assertEqual(dst.read_bytes(),b'other')
    def test_reorg_duplicate_start(self):
        hs,plan=self.prepare();self.request('reorg_start',digests=hs,plan=plan,approved=True)
        with self.assertRaisesRegex(CoreError,'ALREADY_ACTIVE'):self.request('reorg_start',digests=hs,plan=plan,approved=True)
    def test_batch_check_and_filter(self):
        h,_,_=self.add();h2,_,_=self.add(2,b'other',legacy=True);self.go();Path(publication(self.c.db,self.r.rule_id,h)[0]).unlink()
        res=self.request('asset_batch_check',digests=[h,h2]);self.assertEqual([x['state'] for x in res],['missing','unknown_publication'])
        self.assertEqual(self.request('records',publication_filter='unknown')['total'],1);self.assertEqual(self.request('records',query=h[:10])['total'],1);self.assertEqual(self.request('records',sort='oldest',limit=1)['rows'][0]['local_id'],'1')
    def test_legacy_explicit_publish(self):
        h,_,_=self.add(legacy=True);self.go();self.assertIsNone(publication(self.c.db,self.r.rule_id,h))
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.request('legacy_resolve',digest=h,action='publish_legacy')
        t=self.request('legacy_resolve',digest=h,action='publish_legacy',approved=True);self.assertEqual(Path(t['path']).read_bytes(),b'abc');self.assertEqual(self.go()['counts']['history_skipped'],1)
    def test_legacy_verify_existing(self):
        h,_,_=self.add(legacy=True);p=self.target/'moved.jpg';p.write_bytes(b'bad')
        with self.assertRaisesRegex(CoreError,'MISMATCH'):self.request('legacy_resolve',digest=h,action='verify_existing',approved=True,path=str(p))
        p.write_bytes(b'abc');self.request('legacy_resolve',digest=h,action='verify_existing',approved=True,path=str(p));self.assertEqual(publication(self.c.db,self.r.rule_id,h)[0],str(p))
    def test_preview_uses_only_selected_kinds_and_one_group_folder(self):
        before=self.store.list()
        for layout,child in (({},'示例群'),({'folder_name':'自选目录'},'自选目录'),({'group_folder':False},'')):
            fields=dict(display_name='示例群',destination=r'C:\Test\Data',layout=layout,kinds=['video'])
            paths=self.request('draft_preview',fields=fields)['paths']
            self.assertEqual(len(paths),1)
            self.assertEqual(Path(paths[0]).parent,Path(fields['destination'])/child)
            self.assertTrue(paths[0].endswith('.mp4'))
        self.assertEqual(self.store.list(),before)

    def test_draft_preview_no_rule_write(self):
        before=self.store.list();fields=dict(display_name='预览',destination=r'C:\Test\Data',layout={'by_type':True},kinds=['image','video','file'])
        data=self.request('draft_preview',fields=fields);self.assertIn('图片',data['paths'][0]);self.assertEqual(self.store.list(),before)

    def test_automatic_recollect_opt_in_exact(self):
        from r4d_maintenance import automatic_recollect
        from adapter import Result
        from full_media import IMAGE_QUALITIES
        h,m,_=self.add();self.go();p=Path(publication(self.c.db,self.r.rule_id,h)[0]);p.unlink();next((self.pilot/'archive').rglob('*.jpg')).unlink()
        calls=[]
        def extract(msg,stage):
            calls.append(msg);src=stage/'recovered.jpg';src.write_bytes(b'abc');return Result('local_media_verified',IMAGE_QUALITIES['mid'],str(src),h,3)
        with patch('r4d_maintenance.target_for',return_value=self.target):
            self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,extract,approved=True),{});self.assertFalse(calls)
            self.opt(missing_policy='restore');self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,extract),{});self.assertFalse(calls)
            self.request('asset_exclude',digest=h,approved=True,excluded=True);self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,extract,approved=True),{});self.assertFalse(calls)
            self.request('asset_exclude',digest=h,approved=True,excluded=False);self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,extract,approved=True),{'recollected_exact':1});self.assertEqual(calls,[m]);self.assertEqual(p.read_bytes(),b'abc')
    def test_automatic_recollect_rejects_modified_target(self):
        from r4d_maintenance import automatic_recollect
        h,_,_=self.add();self.go();p=Path(publication(self.c.db,self.r.rule_id,h)[0]);p.write_bytes(b'changed');next((self.pilot/'archive').rglob('*.jpg')).unlink();self.opt(missing_policy='restore')
        with patch('r4d_maintenance.target_for',return_value=self.target):self.assertEqual(automatic_recollect(self.root,self.pilot,self.r,lambda *_:self.fail('unexpected source access'),approved=True),{})
        self.assertEqual(p.read_bytes(),b'changed')

    def test_reorg_rollback_binding_only(self):
        hs,plan=self.prepare(1);tid=self.request('reorg_start',digests=hs,plan=plan,approved=True)['task_id'];self.request('reorg_step',task_id=tid,approved=True)
        t=self.request('reorg_rollback',task_id=tid,approved=True);self.assertEqual(t['state'],'rolled_back');self.assertEqual(publication(self.c.db,self.r.rule_id,hs[0])[0],plan['jobs'][0]['old']);self.assertTrue(Path(plan['jobs'][0]['new']).is_file())
    def test_reorg_rollback_refuses_missing_old(self):
        hs,plan=self.prepare(1);tid=self.request('reorg_start',digests=hs,plan=plan,approved=True)['task_id'];self.request('reorg_step',task_id=tid,approved=True);Path(plan['jobs'][0]['old']).unlink()
        t=self.request('reorg_rollback',task_id=tid,approved=True);self.assertEqual(t['state'],'rollback_partial');self.assertEqual(publication(self.c.db,self.r.rule_id,hs[0])[0],plan['jobs'][0]['new'])

del Fixture
