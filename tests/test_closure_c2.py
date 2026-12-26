import hashlib, json, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message, Page, Result
from collection_core import CoreError,Rule
from collection_pilot import pending
from rule_store import RuleStore
from full_media import MediaPolicy,IMAGE_QUALITIES
from scan_recovery import RecoveryCollector,execute_scan
from retry_schedule import RetrySchedule
from destination_migration import rebind_destination
from target_publish import publish
import foundation as f,closure_cli

class ClosureTests(unittest.TestCase):
    def setUp(self):
        t=tempfile.TemporaryDirectory();self.addCleanup(t.cleanup);self.root=Path(t.name)/'runtime';self.target=Path(t.name)/'target';self.target.mkdir();self.store=RuleStore(self.root)
        self.rule=self.store.create(dict(account='a',chat='g@chatroom',display_name='test',destination=r'C:\Archive\Test'))
        self.pilot=self.root/'work/configured-pilot';self.c=RecoveryCollector(self.pilot,self.rule,'wx');self.addCleanup(lambda:self.c.close());self.c.save_policy(MediaPolicy('local_high','prefer_high'))
        self.m=Message('a','g@chatroom','s',1,1,'image','x',1767225600)
        self.r=Rule(self.rule.rule_id,'a','g@chatroom')
        self.a=SimpleNamespace(account='a',db=SimpleNamespace(get_message_row=lambda chat,i,**kw:dict(shard='s',local_id=i,sort_seq=i,local_type=3,sender_username='x',create_time=1767225600)))
    def artifact(self,p,data=b'a',tier='mid'):
        q=p/'image.jpg';q.write_bytes(data);return Result('local_media_verified',IMAGE_QUALITIES[tier],str(q),hashlib.sha256(data).hexdigest(),len(data),original_name='image.jpg')
    def run_scan(self,extract,now,*,force=False,empty=False,upgrade=True):
        return execute_scan(self.c,self.rule,self.a,Page(() if empty else (self.m,),'SHORT_PAGE'),extract,schedule=RetrySchedule(self.c,now=now,force=force),upgrade=upgrade)
    def no_extract(self,*args):self.fail('unexpected extraction')
    def test_long_scan_does_not_expire_newly_recorded_failure(self):
        with patch('retry_schedule.time.time',return_value=100) as clock:
            schedule=RetrySchedule(self.c)
            clock.return_value=3600
            schedule.mark(self.m,'pending',transient=True)
            clock.return_value=3629
            self.assertFalse(schedule.due(self.m.key,self.m.sort_seq,'pending'))
            self.assertFalse(RetrySchedule(self.c).due(self.m.key,self.m.sort_seq,'pending'))
            clock.return_value=3630
            self.assertTrue(schedule.due(self.m.key,self.m.sort_seq,'pending'))

    def test_pending_cooldown_persists(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100)
        self.c.close();self.c=RecoveryCollector(self.pilot,self.rule,'wx')
        r=self.run_scan(self.no_extract,101);self.assertEqual(r['deferred'],{'pending':1});self.assertEqual(r['status'],'PARTIAL');self.assertEqual(r['state']['items'],{'pending':1})
        r=self.run_scan(lambda m,p:self.artifact(p),3700);self.assertEqual(r['counts'],{'archived':1})
    def test_pending_outside_page_deferred(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100)
        r=self.run_scan(self.no_extract,101,empty=True);self.assertEqual(r['recovery'],{'deferred':1});self.assertEqual(r['status'],'PARTIAL')
    def test_force(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100)
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p),101,force=True)['counts'],{'archived':1})
    def test_policy_change(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100);self.c.save_policy(MediaPolicy('all','all'))
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p),101)['counts'],{'archived':1})
    def test_new_item_unthrottled(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100)
        self.m=Message('a','g@chatroom','s',2,2,'image','x',1767225600)
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p),101)['counts'],{'archived':1})
    def test_upgrade_cooldown(self):
        self.run_scan(lambda m,p:self.artifact(p),100)
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p),101)['upgrade'],{'not_improved':1})
        r=self.run_scan(self.no_extract,102);self.assertEqual(r['deferred'],{'upgrade':1});self.assertEqual(r['counts'],{'already_archived':1})
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p,b'b','original'),86501)['upgrade'],{'upgraded_image':1})
    def test_publish_intent_not_deferred(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100)
        with self.c.db:self.c._item(self.r,self.m,'pending','PUBLISH_INTENT')
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p),101,empty=True)['counts'],{'archived':1})
    def test_clock_backwards(self):
        self.run_scan(lambda m,p:pending('MEDIA_NOT_AVAILABLE'),100)
        self.assertEqual(self.run_scan(lambda m,p:self.artifact(p),99)['counts'],{'archived':1})
    def test_publish_repeat_after_scan(self):
        self.run_scan(lambda m,p:self.artifact(p),100)
        for expected in ('published','already_present'):
            result=publish(self.root,self.pilot,self.rule,destination=self.target,approved=True);self.assertEqual(result['counts'],{expected:1})
    def test_destination_rebind_preserves_state(self):
        self.run_scan(lambda m,p:self.artifact(p),100);self.c.close()
        self.rule=self.store.edit(self.rule.rule_id,1,{'destination':r'D:\New\Archive'})
        self.assertEqual(rebind_destination(self.root,self.pilot,self.rule,approved=True),'DESTINATION_REBOUND')
        self.assertEqual(rebind_destination(self.root,self.pilot,self.rule,approved=True),'ALREADY_BOUND')
        self.c=RecoveryCollector(self.pilot,self.rule,'wx')
        self.assertEqual(self.run_scan(self.no_extract,101,upgrade=False)['counts'],{'already_archived':1})
        self.assertEqual(publish(self.root,self.pilot,self.rule,destination=self.target,approved=True)['counts'],{'published':1})
    def test_non_destination_change_rejected(self):
        new=self.store.edit(self.rule.rule_id,1,{'display_name':'changed','destination':r'D:\New\Archive'})
        with self.assertRaisesRegex(CoreError,'NON_DESTINATION'):rebind_destination(self.root,self.pilot,new,approved=True)
    def test_rebind_requires_approval(self):
        with self.assertRaisesRegex(CoreError,'APPROVAL'):rebind_destination(self.root,self.pilot,self.rule)
    def test_report_version_and_gate(self):
        with patch.object(sys,'argv',['closure','--child','--root',str(self.root)]),patch.object(closure_cli,'child',side_effect=f.Blocked('TEST')):self.assertEqual(closure_cli.main(),2)
        report=f.load(self.root/'logs'/closure_cli.FILENAME);self.assertEqual(report['version'],f.VERSION);self.assertFalse(report['cursor_committed']);self.assertEqual(report['production_gate'],'BLOCKED')
    def test_combined_publication_approval_and_cancel(self):
        for approved,status in ((False,'PARTIAL'),(True,'CANCELLED'),(True,'BLOCKED')):
            with patch.object(closure_cli,'publish') as pub:
                self.assertEqual(closure_cli.publish_after_scan(self.root,self.pilot,self.rule,{'status':status},approved),{'status':'SKIPPED'});pub.assert_not_called()
    def test_combined_publication_actual_archive(self):
        r=self.run_scan(lambda m,p:self.artifact(p),100)
        def local_publish(root,pilot,rule,**kw):return publish(root,pilot,rule,destination=self.target,**kw)
        with patch.object(closure_cli,'publish',side_effect=local_publish):
            self.assertEqual(closure_cli.publish_after_scan(self.root,self.pilot,self.rule,r,True)['counts'],{'published':1})
            self.assertEqual(closure_cli.publish_after_scan(self.root,self.pilot,self.rule,r,True)['counts'],{'already_present':1})
    def test_combined_revised_rule_blocks(self):
        self.store.edit(self.rule.rule_id,1,{'enabled':False})
        with patch.object(closure_cli,'publish') as pub:
            self.assertEqual(closure_cli.publish_after_scan(self.root,self.pilot,self.rule,{'status':'PARTIAL'},True),{'status':'BLOCKED','reason':'RULE_REVISION_CONFLICT'});pub.assert_not_called()
    def test_stale_migration_revision_rejected(self):
        self.store.edit(self.rule.rule_id,1,{'destination':r'D:\New\Archive'})
        with self.assertRaisesRegex(CoreError,'RULE_REVISION_CONFLICT'):rebind_destination(self.root,self.pilot,self.rule,approved=True)
