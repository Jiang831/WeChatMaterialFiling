import unittest,json,sqlite3
from pathlib import Path
from dataclasses import replace,asdict
from unittest.mock import patch
from test_r4d_archive import R4DArchiveTests as Fixture
from r4e_legacy import backfill,held,locations
from r4d_archive import publication
from collection_core import CoreError
from target_publish import publish
from scan_recovery import execute_scan
from adapter import Page

class LegacyTests(unittest.TestCase):
    setUp=Fixture.setUp
    add=Fixture.add;go=Fixture.go;opt=Fixture.opt
    def run_backfill(self,apply=True,**kw):
        return backfill(self.root,self.pilot,self.r,{'command':'legacy_backfill_apply' if apply else 'legacy_backfill_preview','approved':True}|kw,roots_override=(self.target,))
    def old_target(self):return publish(self.root,self.pilot,self.r,destination=self.target,approved=True)
    def test_preview_read_only(self):
        self.add(legacy=True);self.old_target();db=self.pilot/'configured.db';before=db.read_bytes();r=self.run_backfill(False)
        self.assertEqual(r['counts']['verified_target'],1);self.assertEqual(before,db.read_bytes());self.assertFalse(publication(self.c.db,self.r.rule_id,r['rows'][0]['digest']))
    def test_backfill_source_and_target_idempotent(self):
        h,m,_=self.add(legacy=True);self.c.observe(self.r,[m]);self.old_target();p=next(self.target.rglob('*.jpg'));before=p.read_bytes();r=self.run_backfill();self.assertEqual(r['counts']['source_versions_added'],1);self.assertEqual(r['counts']['verified_target'],1)
        body=json.loads(self.c.db.execute('SELECT body FROM r4d_source_versions').fetchone()[0]);self.assertEqual(body['create_time'],m.create_time);self.assertEqual(body['provenance'],'legacy_backfill');self.assertIsNone(body['original_name']);self.assertIsNone(body['obtained']);self.assertTrue(body['observation_verified']);self.assertEqual(p.read_bytes(),before)
        self.assertEqual(self.run_backfill()['counts']['source_versions_added'],0);self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_publication_events').fetchone()[0],1);self.assertEqual(publication(self.c.db,self.r.rule_id,h)[3],'saved')
    def test_missing_history_never_republished(self):
        h,m,r=self.add(legacy=True);self.run_backfill();self.assertTrue(held(self.c.db,self.r.rule_id,h));self.assertEqual(self.go()['counts']['legacy_unknown'],1);self.assertFalse(list(self.target.rglob('*.jpg')))
        next((self.pilot/'archive').rglob('*.jpg')).unlink();self.assertTrue(self.c.already_archived(r,m));self.assertEqual(self.go()['counts']['legacy_unknown'],1)
    def test_existing_new_acquisition_not_held(self):
        h,_,_=self.add();self.assertEqual(self.run_backfill()['counts']['current_source_preserved'],1);self.assertFalse(held(self.c.db,self.r.rule_id,h));self.assertEqual(self.go()['counts']['published'],1)
    def test_conflicting_target_not_overwritten(self):
        h,_,_=self.add(legacy=True);self.old_target();p=next(self.target.rglob('*.jpg'));p.write_bytes(b'changed');self.run_backfill();self.assertTrue(held(self.c.db,self.r.rule_id,h));self.assertEqual(p.read_bytes(),b'changed');self.assertEqual(self.go()['counts']['legacy_unknown'],1)
    def test_pagination_distinct_digests_and_sources(self):
        self.add(1,legacy=True);self.add(2,legacy=True);self.add(3,b'xyz',legacy=True);self.old_target();a=self.run_backfill(limit=1);b=self.run_backfill(limit=1,after=a['next_after']);self.assertIsNone(b['next_after']);self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_source_versions').fetchone()[0],3);self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_publications').fetchone()[0],2)
    def test_ambiguous_historical_target(self):
        import shutil
        h,_,_=self.add(legacy=True);self.old_target();other=self.target.parent/'other';shutil.copytree(self.target,other);r=backfill(self.root,self.pilot,self.r,{'command':'legacy_backfill_apply','approved':True},roots_override=(self.target,other));self.assertEqual(r['counts']['ambiguous_target'],1);self.assertTrue(held(self.c.db,self.r.rule_id,h));self.assertIsNone(publication(self.c.db,self.r.rule_id,h))
    def test_unapproved_no_write(self):
        self.add(legacy=True)
        with self.assertRaisesRegex(CoreError,'APPROVAL'):self.run_backfill(approved=False)
        self.assertFalse(self.c.db.execute("SELECT 1 FROM sqlite_master WHERE name='r4e_legacy_evidence'").fetchone())
    def test_migrated_missing_target_does_not_upgrade(self):
        h,m,r=self.add(legacy=True);self.old_target();self.run_backfill();next(self.target.rglob('*.jpg')).unlink()
        # normal collect uses current root; inject real native target only for the read check.
        class Adapter: account='a'
        with patch('r4d_archive.local_state',return_value='missing'):
            result=execute_scan(self.c,self.r,Adapter(),Page((m,),'test'),lambda *_:self.fail('unexpected extraction'),retry=False)
        self.assertEqual(result['deferred']['upgrade_preserve_missing'],1)
    def test_locations_legacy_folder_not_shared_root(self):
        self.add(legacy=True);self.old_target();r=replace(self.r,destination=str(self.target),layout=None)
        with patch('r4e_legacy.historical_roots',return_value=(self.target,)):
            found=locations(self.root,self.pilot,r)
        self.assertEqual(len(found),1);self.assertNotEqual(found[0]['path'],str(self.target));self.assertTrue(Path(found[0]['path']).is_dir())
    def test_bad_binding_refused(self):
        self.add(legacy=True)
        with self.c.db:self.c.db.execute('UPDATE rule_bindings SET fingerprint=?',('wrong',))
        with self.assertRaisesRegex(CoreError,'MIGRATION_REQUIRED'):self.run_backfill()
    def test_retained_quality_version_backfill(self):
        from full_media import IMAGE_QUALITIES
        h,m,_=self.add(1,legacy=True);h2,m2,_=self.add(2,b'xyz',legacy=True)
        with self.c.db:self.c.db.execute('INSERT INTO media_versions VALUES(?,?,?,?,?,?,?)',(self.r.rule_id,*m.key,h2,IMAGE_QUALITIES['mid']))
        self.run_backfill();self.assertEqual(self.c.db.execute('SELECT count(*) FROM r4d_source_versions').fetchone()[0],3)
    def test_preserve_pending_excluded_and_observations(self):
        h,m,r=self.add(legacy=True);self.c.observe(self.r,[m]);
        with self.c.db:
            for i,state in [(2,'pending'),(3,'excluded')]:self.c.db.execute('INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,?)',(self.r.rule_id,'a','g@chatroom','s',i,i,state,'test',None,None))
        before=self.c.db.execute('SELECT * FROM items').fetchall();obs=self.c.db.execute('SELECT * FROM observed_messages').fetchall();self.run_backfill();self.assertEqual(before,self.c.db.execute('SELECT * FROM items').fetchall());self.assertEqual(obs,self.c.db.execute('SELECT * FROM observed_messages').fetchall())
del Fixture
