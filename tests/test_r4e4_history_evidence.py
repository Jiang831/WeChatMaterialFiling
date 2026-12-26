import unittest

from foundation import ANCHOR, VERSION
from r4e4_history_evidence import summarize


class TrialEvidenceTests(unittest.TestCase):
    def setUp(self):
        run_id='1'*32
        rule={'status':'PARTIAL','coverage':{'messages':5,'coverage_proven':False,'cursor_committed':False},
              'collection':{'counts':{'archived':1,'pending':2},
                            'pending_reasons':{'ATTACHMENT_TYPE_UNCONFIRMED':1,'LOCAL_PRIVATE_VALUE':1}},
              'publication':{'counts':{'published':1}},'private_message':'never emitted'}
        self.report={'anchor':ANCHOR,'version':VERSION,'run_id':run_id,'status':'COMBINED_PILOT_COLLECTED',
                     'production_gate':'BLOCKED','cursor_committed':False,
                     'pilot':{'cursor_committed':False,'production_enabled':False,'rules':[rule],
                              'executed_rules':1,'rule_count':1}}
        self.worker={'run_id':run_id,'host_version':VERSION.removeprefix('2.0.0-dev.'),'exit_code':3}

    def test_trial_totals_and_allowlisted_pending_reasons(self):
        report=summarize(self.report,self.worker)
        self.assertEqual(report['counts'],{'observations':5,'new_archived':1,'new_published':1,'pending':2})
        self.assertEqual(report['pending_reasons'],{'ATTACHMENT_TYPE_UNCONFIRMED':1,'OTHER_PENDING':1})
        self.assertEqual(report['production_gate'],'BLOCKED')
        self.assertNotIn('PRIVATE',str(report))

    def test_timeout_and_upstream_are_distinct_on_retry(self):
        c=self.report['pilot']['rules'][0]['collection']
        reasons={'UPSTREAM_CALL_FAILED':1,'IMAGE_READ_TIMEOUT':1}
        c.update(pending_reasons=reasons,retry_outcome={'previous':2,'pending':2},
                 retry_by_reason={name:{'pending':1} for name in reasons})
        report=summarize(self.report,self.worker)
        self.assertEqual(report['pending_reasons'],reasons)
        self.assertEqual(report['groups'][0]['retry_by_reason'],c['retry_by_reason'])

    def test_reject_wrong_receipt_and_pending_mismatch(self):
        with self.assertRaisesRegex(ValueError,'identities'):
            summarize(self.report,self.worker|{'run_id':'2'*32})
        self.report['pilot']['rules'][0]['collection']['counts']['pending']=3
        with self.assertRaisesRegex(ValueError,'pending counts'):
            summarize(self.report,self.worker)

    def completed(self):
        rule=self.report['pilot']['rules'][0]
        rule['status']='COMPLETE_OBSERVED'
        rule['coverage'].update(observed_end=True,budget_exhausted=False)
        rule['publication']['status']='PUBLISHED_OBSERVED_ARCHIVES'
        rule['collection'].update(status='COMPLETE_OBSERVED',counts={'archived':1,'excluded':3},
                                  pending_reasons={},nonfile_counts={'reply':1,'mini_program':1,'merged':1})
        self.worker['exit_code']=0
        return rule

    def test_successful_observation_still_blocks_production(self):
        self.completed()
        out=summarize(self.report,self.worker)
        self.assertEqual(out['worker_exit_code'],0)
        self.assertFalse(out['groups'][0]['coverage_proven'])
        self.assertEqual(out['groups'][0]['nonfile_counts']['merged'],1)
        self.assertEqual(out['production_gate'],'BLOCKED')

    def test_reverse_count_or_disappeared_observation_cannot_be_complete(self):
        rule=self.completed()
        good=rule['coverage']|dict(all_local=True,reverse_matched=5,scan_attempts=2,reverse_windows=1,previously_absent=0)
        rule['coverage']=good
        self.assertEqual(summarize(self.report,self.worker)['groups'][0]['history_check']['reverse_matched'],5)
        for change in (dict(reverse_matched=4),dict(previously_absent=1),dict(reverse_windows=0),dict(scan_attempts=True)):
            rule['coverage']=good|change
            with self.assertRaises(ValueError):summarize(self.report,self.worker)

    def test_scoped_inventory_counts_require_two_passes_and_full_history(self):
        rule=self.completed()
        good=rule['coverage']|dict(all_local=True,reverse_matched=5,scan_attempts=1,reverse_windows=1,
                                   previously_absent=0,index_matched=5,index_shards=2,index_passes=2)
        rule['coverage']=good
        self.assertEqual(summarize(self.report,self.worker)['groups'][0]['history_check']['index_matched'],5)
        for change in (dict(index_matched=4),dict(index_shards=0),dict(index_passes=1),dict(all_local=False)):
            rule['coverage']=good|change
            with self.assertRaises(ValueError):summarize(self.report,self.worker)


    def test_local_record_requires_clean_end_and_keeps_production_closed(self):
        rule=self.completed()
        good=rule['coverage']|dict(all_local=True,reverse_matched=5,scan_attempts=1,reverse_windows=1,
            previously_absent=0,index_matched=5,index_shards=2,index_passes=2,local_checkpoint='SAVED',
            history_final_match=True,history_baseline=1,history_late=2)
        rule['coverage']=good
        group=summarize(self.report,self.worker)['groups'][0]
        self.assertEqual(group['history_check']['history_late'],2)
        self.assertFalse(group['cursor_committed'])
        for change in (dict(history_final_match=False),dict(history_missing=1),dict(local_checkpoint='HELD')):
            rule['coverage']=good|change
            with self.assertRaises(ValueError):summarize(self.report,self.worker)

    def test_retry_totals_do_not_leak_or_claim_resolution_on_reason_change(self):
        rule=self.completed()
        c=rule['collection']
        c.update(retry_by_reason={'MEDIA_NOT_AVAILABLE':{'archived':1}},retry_outcome={'previous':1,'archived':1})
        self.assertEqual(summarize(self.report,self.worker)['groups'][0]['retry_by_reason'],c['retry_by_reason'])
        for broken in ({'MEDIA_NOT_AVAILABLE':{'archived':1,'reason_changed':1}},
                       {'PRIVATE':{'archived':1}}, {'MEDIA_DECODE_FAILED':{'excluded':1}}):
            c['retry_by_reason']=broken
            with self.assertRaises(ValueError):summarize(self.report,self.worker)

    def test_reject_unverified_end_wrong_code_and_leaky_categories(self):
        rule=self.completed()
        for bad in (False,3):
            with self.assertRaises(ValueError):summarize(self.report,self.worker|{'exit_code':bad})
        rule['coverage']['observed_end']=False
        with self.assertRaises(ValueError):summarize(self.report,self.worker)
        rule['coverage']['observed_end']=True
        for bad in ({'private':3},{'reply':2},{'merged':True,'reply':2}):
            rule['collection']['nonfile_counts']=bad
            with self.assertRaises(ValueError):summarize(self.report,self.worker)
