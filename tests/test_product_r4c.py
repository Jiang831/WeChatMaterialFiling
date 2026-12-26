import json, tempfile, unittest, uuid, threading, sqlite3, sys, io
from pathlib import Path
from unittest.mock import patch
import foundation as f
import product_service as svc
import closure_cli as cli
import runtime_manager as rm
from rule_store import RuleStore
from collection_core import CoreError
from full_media import FullMediaCollector,MediaPolicy

class ProductR4C(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=f.initialize(Path(self.tmp.name)/'runtime');self.private=Path(self.tmp.name)/'private'
        self.store=RuleStore(self.root)
        self.rule=self.store.create({'account':'account-A','chat':'123@chatroom','display_name':'Test','destination':r'D:\Archive'})
        self.s=svc.Store(self.root,self.private);self.key=self.s.review(False)['scope_digest']
    def runid(self):return uuid.uuid4().hex
    def fake(self,rid,plan):return 'partial','TRIAL_ONLY'
    def collect(self,**kw):return self.s.collect(self.runid(),kw.pop('key',self.key),kw.pop('force',False),kw.pop('grant',True),kw.pop('runner',self.fake),**kw)
    def test_unapproved_blocked(self):
        with self.assertRaisesRegex(CoreError,'NEED_APPROVAL'):self.collect(grant=False)
        self.assertEqual(self.s.tasks(),[])
    def test_approval_persist(self):
        r=self.collect();self.assertEqual(r['state'],'partial');self.assertEqual(r['seq'],3)
        s=svc.Store(self.root,self.private);self.assertTrue(s.review(False)['approved']);self.assertEqual(s.collect(self.runid(),self.key,False,False,self.fake)['state'],'partial')
    def test_scope_revision(self):
        self.collect();self.store.edit(self.rule.rule_id,1,{'display_name':'Changed'})
        with self.assertRaisesRegex(CoreError,'SCOPE_CHANGED'):self.collect(grant=False)
        review=self.s.review(False)
        self.assertTrue(review['approved'])
        self.assertEqual(self.collect(key=review['scope_digest'],grant=False)['state'],'partial')
    def test_filename_changes_reuse_but_recovery_policy_does_not(self):
        rule=self.store.edit(self.rule.rule_id,1,{'layout':{}})
        self.collect(key=self.s.review(False)['scope_digest'])
        rule=self.store.edit(rule.rule_id,rule.revision,{'layout':{'prefix':'试用','image_template':'{前缀}_{发送日期}'}})
        self.assertTrue(self.s.review(False)['approved'])
        self.store.edit(rule.rule_id,rule.revision,{'layout':{'missing_policy':'restore'}})
        self.assertFalse(self.s.review(False)['approved'])
    def test_legacy_approval_exact_match_preserves_age(self):
        self.s.grant(self.key)
        with self.s.conn() as db:
            original=db.execute('SELECT granted FROM approvals WHERE scope=?',(self.key,)).fetchone()['granted']
        self.collect(grant=False)
        with self.s.conn() as db:
            self.assertEqual([row['granted'] for row in db.execute('SELECT granted FROM approvals')],[original,original])
        self.store.edit(self.rule.rule_id,1,{'display_name':'Changed'})
        self.assertTrue(self.s.review(False)['approved'])
    def test_changed_destination_dates_types_and_membership_require_confirmation(self):
        self.collect()
        for changes in ({'destination':r'D:\Other'}, {'start_date':'2026-11-01'}, {'kinds':('image',)}):
            original=self.store.list()[0]
            edited=self.store.edit(original.rule_id,original.revision,changes)
            self.assertFalse(self.s.review(False)['approved'])
            self.store.edit(edited.rule_id,edited.revision,{k:getattr(original,k) for k in changes})
        self.store.create({'account':'account-A','chat':'456@chatroom','display_name':'Second','destination':r'D:\Archive'})
        self.assertFalse(self.s.review(False)['approved'])
    def test_scope_policy(self):
        self.collect();c=FullMediaCollector(self.root/'work'/'configured-pilot',self.rule,'wx');c.save_policy(MediaPolicy('all','all'));c.close()
        self.assertNotEqual(self.s.review(False)['scope_digest'],self.key)
    def test_force_never_persistent(self):
        key=self.s.review(True)['scope_digest'];self.collect(key=key,force=True)
        self.assertFalse(self.s.review(True)['approved'])
        with self.assertRaisesRegex(CoreError,'NEED_APPROVAL'):self.collect(key=key,force=True,grant=False)
    def test_revoke(self):
        self.collect();svc.handle(self.s,{'command':'revoke'});self.assertFalse(self.s.review(False)['approved'])
    def test_expired(self):
        self.s.grant(self.key)
        with self.s.conn() as c:c.execute("UPDATE approvals SET granted='2000-01-01T00:00:00+00:00'")
        self.assertFalse(self.s.approved(self.key))
    def test_recover_interrupted_not_rerun(self):
        rid=self.runid();self.s.create(rid,self.key);self.s.transition(rid,'running');self.s.recover();self.assertEqual(self.s.snapshot(rid)['state'],'interrupted')
    def test_runtime_busy_recovery(self):
        rid=self.runid();self.s.create(rid,self.key)
        with rm.mutex(self.root):
            with self.assertRaisesRegex(f.Blocked,'RUNTIME_MANAGER_BUSY'):self.s.recover()
        self.assertEqual(self.s.snapshot(rid)['state'],'queued')
    def test_writer_conflict_read_only(self):
        with self.s.exclusive(),rm.mutex(self.root):
            self.assertEqual(len(svc.handle(self.s,{'command':'legacy','request':{'command':'list'}})),1)
            with self.assertRaisesRegex(CoreError,'TASK_CONFLICT'):self.collect()
            with self.assertRaisesRegex(CoreError,'TASK_CONFLICT'):svc.handle(self.s,{'command':'legacy','request':{'command':'toggle','rule_id':self.rule.rule_id,'revision':1,'enabled':False}})
    def test_cancel_not_terminal_until_safe(self):
        def runner(rid,plan):
            x=self.s.cancel(rid);self.assertEqual(x['state'],'cancel_requested');self.assertEqual(self.s.cancel(rid)['seq'],x['seq']);return 'cancelled','SAFE_RULE_BOUNDARY'
        r=self.collect(runner=runner);self.assertEqual(r['state'],'cancelled');self.assertEqual(r['seq'],4)
        with self.assertRaisesRegex(CoreError,'TASK_NOT_CANCELLABLE'):self.s.cancel(r['id'])
    def test_cancel_race_late(self):
        def runner(rid,plan):self.s.cancel(rid);return 'partial','ALREADY_FINISHED'
        self.assertEqual(self.collect(runner=runner)['state'],'partial')
    def test_worker_failure(self):
        def runner(rid,plan):raise RuntimeError('private')
        r=self.collect(runner=runner);self.assertEqual(r['state'],'failed');self.assertEqual(r['reason'],'RuntimeError')
    def test_unknown_request(self):
        for q in ({'command':'unknown'},{'command':'review','force':False,'approved':True},{'command':'runtime','args':['select','bad']}):
            with self.assertRaises(CoreError):svc.handle(self.s,q)
    def test_scope_no_enabled(self):
        self.store.edit(self.rule.rule_id,1,{'enabled':False})
        with self.assertRaisesRegex(CoreError,'NO_ENABLED_RULES'):self.s.review(False)
    def test_task_history_searches_older_than_recent_list(self):
        older='0'*32
        body={'mode':'normal','rules':[dict(self.rule.as_dict(),display_name='Ältere 群聊_%')]}
        self.s.create(older,self.key,body)
        with self.s.conn() as con:
            con.execute("UPDATE tasks SET updated='2020-01-01' WHERE id=?",(older,))
            con.executemany('INSERT INTO tasks(id,scope,state,seq,updated) VALUES(?,?,?,?,?)',
                            [(f'{i:032x}',self.key,'partial',1,'2021-01-01') for i in range(1,206)])
        self.assertNotIn(older,[row['id'] for row in self.s.tasks()])
        result=svc.handle(self.s,dict(command='task_history',query='ältere 群聊_%',state='all',sort='newest',offset=0,limit=25))
        self.assertEqual((result['total'],result['rows'][0]['id']),(1,older))
        page=self.s.task_history('','partial','oldest',1000,50)
        self.assertEqual((page['total'],page['offset']), (205,200))
        self.assertEqual([r['id'] for r in page['rows']],[f'{i:032x}' for i in range(201,206)])
        self.assertIsNone(page['rows'][0]['snapshot'])
        with self.s.conn() as con:
            con.execute("UPDATE tasks SET state='failed' WHERE id=?",(older,))
        issues=self.s.task_history('ältere 群聊_%','issues','newest',0,25)
        self.assertEqual(issues['groups'],['Ältere 群聊_%'])
        self.assertEqual([r['id'] for r in issues['rows']],[older])
        self.assertEqual(self.s.task_history('群聊','ended','oldest',0,25)['total'],0)
        self.assertEqual(self.s.task_history('','ended','oldest',0,25)['rows'][0]['id'],older)
    def test_task_history_rejects_out_of_contract_inputs(self):
        request=dict(command='task_history',query='',state='all',sort='newest',offset=0,limit=25)
        for invalid in (dict(query='a'*161),dict(state='invalid'),dict(sort='invalid'),dict(offset=True),dict(limit=200)):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(CoreError,'INVALID_TASK_HISTORY_QUERY'):
                svc.handle(self.s,request|invalid)
    def test_invalid_id(self):
        with self.assertRaisesRegex(CoreError,'INVALID_RUN_ID'):self.s.snapshot('../abc')
    def test_report_mismatch(self):
        def run(cmd,**kw):
            rid=cmd[cmd.index('--run-id')+1];p=self.root/'logs'/'runs'/rid/'report.json';f.atomic_json(p,{'run_id':'wrong'});return type('P',(),{'returncode':0})()
        with patch.object(svc.subprocess,'run',side_effect=run):r=self.s.collect(self.runid(),self.key,False,True)
        self.assertEqual(r['reason'],'REPORT_MISMATCH')
    def test_report_partial_and_unique(self):
        def run(cmd,**kw):
            rid=cmd[cmd.index('--run-id')+1];plan=json.loads(kw['input']);f.atomic_json(self.root/'logs'/'runs'/rid/'report.json',{'run_id':rid,'version':f.VERSION,'production_gate':'BLOCKED','cursor_committed':False,'r4_scope_plan':svc.digest(plan),'status':'COMBINED_PILOT_COLLECTED','pilot':{'cancelled':False,'rules':[{'status':'COMPLETE_OBSERVED'}],'rule_count':1,'executed_rules':1}});return type('P',(),{'returncode':0})()
        with patch.object(svc.subprocess,'run',side_effect=run):
            a=self.s.collect(self.runid(),self.key,False,True);b=self.s.collect(self.runid(),self.key,False,False)
        self.assertEqual(a['state'],'partial');self.assertEqual(b['state'],'partial');self.assertNotEqual(a['id'],b['id']);self.assertTrue((self.root/'logs'/'runs'/a['id']/'report.json').is_file())
    def test_report_missing(self):
        with patch.object(svc.subprocess,'run',return_value=type('P',(),{'returncode':0})()):r=self.s.collect(self.runid(),self.key,False,True)
        self.assertEqual(r['state'],'interrupted');self.assertEqual(r['reason'],'REPORT_MISSING')
    def test_r4_cli_report_path_isolated(self):
        rid=self.runid();p=self.root/'logs'/'runs'/rid;p.mkdir(parents=True);legacy=self.root/'logs'/cli.PRODUCT_FILENAME;legacy.write_text('old')
        _,_,plan=svc.scope(self.root)
        with patch.object(sys,'argv',['closure','--child','--root',str(self.root),'--plan-stdin','--r4-run','--run-id',rid]),patch.object(sys,'stdin',io.StringIO(json.dumps(plan))),patch.object(cli,'child',side_effect=f.Blocked('TEST')):self.assertEqual(cli.main(),2)
        r=f.load(p/'report.json');self.assertEqual(r['run_id'],rid);self.assertEqual(r['r4_scope_plan'],svc.digest(plan));self.assertEqual(legacy.read_text(),'old')
    def test_read_does_not_initialize_rules(self):
        other=f.initialize(Path(self.tmp.name)/'empty');self.assertEqual(svc.read_rules(other),[])
        with f.database(other) as c:self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='group_rules'").fetchone())
    def test_cross_user_store_lock(self):
        other=svc.Store(self.root,Path(self.tmp.name)/'other')
        with self.s.exclusive():
            with self.assertRaisesRegex(CoreError,'TASK_CONFLICT'):other.collect(self.runid(),self.key,False,True,self.fake)

    def test_review_challenge_one_use(self):
        review=self.s.review(False);ch=review['challenge_id'];self.assertTrue(ch)
        r=self.s.collect(self.runid(),self.key,False,True,self.fake,challenge=ch);self.assertEqual(r['state'],'partial')
        with self.assertRaisesRegex(CoreError,'APPROVAL_CHALLENGE_INVALID'):self.s.collect(self.runid(),self.key,False,True,self.fake,challenge=ch)
    def test_external_boolean_rejected(self):
        with self.assertRaisesRegex(CoreError,'INVALID_REQUEST'):svc.handle(self.s,{'command':'collect','run_id':self.runid(),'scope_digest':self.key,'force':False,'confirmed':True})
    def test_expired_challenge(self):
        ch=self.s.review(False)['challenge_id']
        with self.s.conn() as c:c.execute("UPDATE challenges SET expires='2000-01-01T00:00:00+00:00'")
        with self.assertRaisesRegex(CoreError,'APPROVAL_CHALLENGE_INVALID'):self.s.collect(self.runid(),self.key,False,True,self.fake,challenge=ch)
