"""E3 regression tests; no actual WeChat or GUI access."""
import unittest
from dataclasses import replace
import test_r4d_archive as fixtures
from r4d_archive import list_records,sent_time
from r4e3_evidence import capture,compare
from collection_core import CoreError
from pathlib import Path

class E3Tests(unittest.TestCase):
    setUp=fixtures.R4DArchiveTests.setUp
    add=fixtures.R4DArchiveTests.add
    go=fixtures.R4DArchiveTests.go
    def test_global_sort_before_page_and_stable_ties(self):
        self.add(1,b'abc','video');self.add(2,b'def','image');self.add(3,b'ghi','file');self.add(4,b'jkl','image');self.go()
        rows=[list_records(self.pilot,self.r,offset=i,limit=1,sort='kind')['rows'][0] for i in range(4)]
        self.assertEqual([x['kind'] for x in rows],['file','image','image','video']);self.assertEqual([x['local_id'] for x in rows],['3','2','4','1'])
    def test_sort_filters_and_page_count(self):
        self.add(1,b'abc','video');self.add(2,b'def','image');self.go()
        for sort in ('newest','oldest','kind','archive_state','quality','publication_state','path'):
            d=list_records(self.pilot,self.r,limit=1,kind_filter='image',sort=sort,publication_filter='saved');self.assertEqual(d['total'],1);self.assertEqual(d['rows'][0]['local_id'],'2')
    def test_sort_invalid_sql_rejected(self):
        with self.assertRaises(CoreError):list_records(self.pilot,self.r,sort='i.seq; DROP TABLE items')
    def test_old_db_sort_no_publication_table(self):
        self.add(1,b'abc','image',legacy=True);self.add(2,b'def','video',legacy=True)
        self.assertEqual(list_records(self.pilot,self.r,sort='path')['total'],2)
    def test_record_time_uses_observation_or_source_and_keeps_conflict_unknown(self):
        _,source,rule=self.add(1,b'abc')
        _,observed,_=self.add(2,b'def',legacy=True)
        self.add(3,b'ghi',legacy=True)
        self.assertEqual(list_records(self.pilot,self.r,sort='oldest')['rows'][0]['sent_at'],
                         sent_time(source.create_time).isoformat())
        self.c.observe(rule,[observed,replace(source,create_time=source.create_time+60)])
        rows=list_records(self.pilot,self.r,sort='oldest')['rows']
        self.assertEqual([row['sent_at'] for row in rows],[None,sent_time(observed.create_time).isoformat(),None])
    def test_evidence_unchanged_and_no_private_fields(self):
        self.add();self.go();before=capture(self.root);after=capture(self.root)
        self.assertEqual(compare(before,after)['result'],'LEGACY_ROWS_UNCHANGED');self.assertEqual(before['legacy_tables']['items']['count'],1);self.assertNotIn('name',before['groups'][0]);self.assertNotIn('rule_id',before['groups'][0])
    def test_evidence_detects_same_count_changed_item(self):
        self.add();self.go();before=capture(self.root)
        with self.c.db:self.c.db.execute("UPDATE items SET reason='changed' WHERE rule_id=?",(self.r.rule_id,))
        after=capture(self.root);d=compare(before,after);self.assertEqual(d['result'],'REVIEW_REQUIRED');self.assertIn('legacy_tables.items',d['changed_tables']);self.assertEqual(d['before_total'],d['after_total']);self.assertEqual(d['production_gate'],'BLOCKED')
    def test_actual_backfill_preserves_legacy_fingerprints(self):
        from r4e_legacy import backfill
        from target_publish import publish
        self.add(legacy=True);publish(self.root,self.pilot,self.r,destination=self.target,approved=True);before=capture(self.root)
        result=backfill(self.root,self.pilot,self.r,{"command":"legacy_backfill_apply","approved":True},roots_override=(self.target,))
        self.assertEqual(result["counts"]["verified_target"],1);after=capture(self.root);self.assertEqual(compare(before,after)["result"],"LEGACY_ROWS_UNCHANGED")
        self.assertEqual(after["groups"][0]["publications"],1)
    def test_evidence_new_ledger_not_legacy_change(self):
        self.add(legacy=True);before=capture(self.root)
        from r4d_archive import init
        with self.c.db:init(self.c.db)
        after=capture(self.root);report=compare(before,after)
        self.assertEqual(report['result'],'LEGACY_ROWS_UNCHANGED')
        self.assertEqual(report['legacy_integrity'],'PASS')
        self.assertEqual(report['archive_initialization'],'TABLES_PRESENT')
        self.assertEqual(report['source_backfill']['after'],0)
        self.assertEqual(report['publication_backfill']['after'],0)
        self.assertEqual(report['media_validation'],'NOT_RUN')
        self.assertEqual(report['production_gate'],'BLOCKED')

class E3StaticTests(unittest.TestCase):
    def test_ui_scope_and_explicit_selection(self):
        s=(Path(__file__).resolve().parents[1]/'src/ProductUI/Program.cs').read_text(encoding='utf-8')
        for token in ('RulePaging()', 'filtered.Skip(ruleOffset).Take(rulePageSize)', 'DataGridViewCheckBoxColumn{Name="marked"','marked.OrderBy','changed?null:marked.ToArray()', 'SortMode=DataGridViewColumnSortMode.NotSortable'):
            self.assertIn(token,s)
