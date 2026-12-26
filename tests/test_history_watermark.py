"""Synthetic source, real isolated collector, publication ledger and SQLite crash recovery."""
from contextlib import closing
from dataclasses import replace
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message, Page, Result
from collection_core import CoreError
from history_checkpoint import LocalHistory
from history_watermark import SourceSnapshot, audit_receipts, commit_watermark, compare_snapshot
from rule_store import RuleStore
from scan_recovery import RecoveryCollector, execute_scan
from target_publish import publish


# There is deliberately no live schema migration or switch in this test.
SCHEMA="""
CREATE TABLE IF NOT EXISTS history_watermarks(
    scope BLOB PRIMARY KEY,generation INTEGER NOT NULL,revision INTEGER NOT NULL,
    upper_seq INTEGER NOT NULL,inventory BLOB NOT NULL,policy_id BLOB NOT NULL,proof BLOB NOT NULL);
CREATE TABLE IF NOT EXISTS history_commits(
    run_id TEXT PRIMARY KEY,scope BLOB NOT NULL,request BLOB NOT NULL,
    generation INTEGER NOT NULL,proof BLOB NOT NULL,UNIQUE(scope,generation));
"""


def gather(pilot,rule,rows):
    history=LocalHistory(pilot,rule,remember=True)
    labels=frozenset(('part','empty'))
    assert history.compare(labels,rows) and history.confirm((labels,rows))
    return history


class WatermarkTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name)
        self.root=self.base/'runtime'
        self.pilot=self.root/'work/configured-pilot'
        self.out=self.base/'output'
        self.out.mkdir()
        self.rule=RuleStore(self.root).create(dict(account='fixture',chat='sample@chatroom',
                                                  display_name='test',destination=str(self.out)))
        self.rows=((9,'part',1,49,1767225600,101,'file_candidate'),
                   (0,'part',2,1,1767225599,102,'other'))
        self.page=Page(tuple(Message(self.rule.account,self.rule.chat,s,lid,seq,k,None,time)
                             for seq,s,lid,_,time,_,k in self.rows),'SHORT_PAGE')
        def extract(m,stage):
            p=stage/'sample.txt'
            p.write_bytes(b'fixture')
            return Result('message_metadata_verified','attachment_message_md5_size',str(p),
                          hashlib.sha256(p.read_bytes()).hexdigest(),7,original_name=p.name)
        with closing(RecoveryCollector(self.pilot,self.rule,'test')) as c:
            c.r4d_ledger=True
            self.policy=c.policy
            result=execute_scan(c,self.rule,None,self.page,extract,retry=False,upgrade=False)
        pub=publish(self.root,self.pilot,self.rule,approved=True,ledger=True)
        self.assertEqual(pub['counts'],{'published':1})
        self.assertEqual(len(list(self.out.rglob('*.txt'))),1)
        self.db=sqlite3.connect(self.pilot/'configured.db')
        self.addCleanup(self.db.close)
        with closing(sqlite3.connect(self.base/'before.db')) as backup:
            self.db.backup(backup)
        for _ in range(2):self.db.executescript(SCHEMA)
        self.history=gather(self.pilot,self.rule,self.rows)
        self.snap=SourceSnapshot(self.history.scope,1,frozenset(('part','empty')),self.rows)
        with self.db:
            self.db.execute('BEGIN')
            count,_=audit_receipts(self.db,self.rule,self.page,self.policy)
        self.report=dict(status=result['status'],collection=result,publication=pub,coverage=dict(
            index_passes=2,index_shards=2,index_matched=2,messages=2,reverse_matched=2,
            observed_end=True,all_local=True,previously_absent=0,budget_exhausted=False,
            cursor_committed=False,coverage_proven=False,history_final_match=True,
            receipts_verified=True,verified_identities=count))

    def commit(self,**kwargs):
        args=dict(db=self.db,rule=self.rule,policy=self.policy,history=self.history,
                  result=self.report,snapshot=self.snap,run_id='a'*32,expected_generation=0)
        return commit_watermark(**(args|kwargs))

    def state(self):
        return self.db.execute('SELECT generation,upper_seq FROM history_watermarks').fetchall(),self.db.execute(
            'SELECT count(*) FROM history_commits').fetchone()[0]

    def test_requires_independent_inventory_even_for_undetected_first_gap(self):
        for other in (None,replace(self.snap,scope=bytes(32)),
                      replace(self.snap,shards=self.snap.shards|{'undiscovered'}),
                      replace(self.snap,rows=self.rows+((1,'part',3,1,1,3,'other'),))):
            with self.assertRaises(CoreError):self.commit(snapshot=other)
        self.assertEqual(self.state(),([],0))
        self.assertFalse(self.report['coverage']['cursor_committed'])

    def test_replay_stale_writer_and_ties(self):
        self.assertEqual(self.commit(),1)
        with closing(sqlite3.connect(self.pilot/'configured.db')) as other:
            self.assertEqual(self.commit(db=other),1)
            with self.assertRaisesRegex(CoreError,'STALE_GENERATION'):self.commit(db=other,run_id='b'*32)
        rows=self.rows+((9,'part',3,1,1,3,'other'),(1,'part',4,1,1,4,'other'))
        next_history=gather(self.pilot,self.rule,rows)
        self.assertEqual(next_history.stats['history_late'],2)
        self.report['coverage'].update(messages=4,index_matched=4,reverse_matched=4)
        args=dict(history=next_history,snapshot=replace(self.snap,rows=rows,source_revision=2),expected_generation=1)
        with self.assertRaisesRegex(CoreError,'RUN_CONFLICT'):self.commit(**args)
        self.assertEqual(self.commit(run_id='b'*32,**args),2)
        self.assertEqual(self.state(),([(2,9)],2))
        self.assertEqual(len(list(self.out.rglob('*.txt'))),1)

    def test_simultaneous_writers_only_one_generation_wins(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        ready=Barrier(2)
        def worker(name):
            with closing(sqlite3.connect(self.pilot/'configured.db')) as db:
                ready.wait(timeout=10)
                try:return self.commit(db=db,run_id=name*32)
                except CoreError as e:return str(e)
        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(worker,['c','d']),[1,'HISTORY_STALE_GENERATION'])
        self.assertEqual(self.state(),([(1,9)],1))

    def test_large_authoritative_inventory_late_additions_and_missing_partition(self):
        # Separate registry from the observed history. The catalog defines the
        # expected source population before the simulated reader runs.
        source=sqlite3.connect(':memory:')
        self.addCleanup(source.close)
        source.execute('CREATE TABLE catalog(seq,shard,lid,raw,created,server,kind)')
        source.executemany('INSERT INTO catalog VALUES(?,?,?,?,?,?,?)',self.rows)
        source.executemany('INSERT INTO catalog VALUES(?,?,?,?,?,?,?)',
            ((max(0,i-3016),'part' if i%2 else 'second',i+10,1,1767225600,i+200,'other')
             for i in range(100001)))
        labels=frozenset(('part','empty','second'))
        def capture(revision):
            return SourceSnapshot(self.history.scope,revision,labels,tuple(source.execute('SELECT * FROM catalog')))
        snap=capture(2)
        self.assertEqual(len(snap.rows),100003)
        history=LocalHistory(self.pilot,self.rule,remember=True)
        observed=tuple(source.execute('SELECT * FROM catalog ORDER BY seq DESC'))
        history.compare(labels,observed)
        history.confirm((labels,observed))
        self.report['coverage'].update(index_shards=3,index_matched=100003,messages=100003,reverse_matched=100003)
        self.assertEqual(self.commit(history=history,snapshot=snap),1)
        source.executemany('INSERT INTO catalog VALUES(?,?,?,?,?,?,?)',
            [(s,'second',200000+i,1,1767225600,300000+i,'other') for i,s in enumerate((0,50,96984,96985))])
        next_snapshot=capture(3)
        with self.db:
            self.db.execute('BEGIN')
            change=compare_snapshot(self.db,self.rule,self.policy,next_snapshot)
            self.assertEqual((change.generation,change.late_count,change.policy_changed),(1,3,False))
            self.assertEqual([r[0] for r in change.new_rows],[0,50,96984,96985])
            missing=replace(next_snapshot,shards=labels-{'second'},rows=tuple(r for r in next_snapshot.rows if r[1]!='second'))
            with self.assertRaisesRegex(CoreError,'SNAPSHOT_REGRESSION'):
                compare_snapshot(self.db,self.rule,self.policy,missing)
        self.assertEqual(self.state(),([(1,96984)],1))

    def test_same_revision_substitution_missing_commit_and_corrupt_checkpoint(self):
        self.commit()
        def compare(snap):
            with self.db:
                self.db.execute('BEGIN')
                return compare_snapshot(self.db,self.rule,self.policy,snap)
        for replacement in (self.rows[:-1],self.rows+((2,'part',3,1,1,3,'other'),),
                            (self.rows[0],(0,'part',2,1,1767225599,1000,'other'))):
            with self.assertRaisesRegex(CoreError,'SNAPSHOT_REGRESSION'):
                compare(replace(self.snap,rows=replacement))
        with self.db:self.db.execute("UPDATE history_watermarks SET inventory=x'01'")
        with self.assertRaisesRegex(CoreError,'CHECKPOINT_INVALID'):compare(self.snap)
        with self.db:self.db.execute('DELETE FROM history_commits')
        with self.assertRaisesRegex(CoreError,'COMMIT_MISMATCH'):compare(self.snap)

    def test_receipt_missing_pending_or_wrong_version_cannot_pass_on_summary(self):
        for statement in ("UPDATE r4d_publications SET state='intent'",
                          "UPDATE items SET state='pending'", "UPDATE r4d_publications SET size=size+1",
                          "DELETE FROM r4d_source_versions"):
            with self.db:self.db.execute(statement)
            with self.assertRaisesRegex(CoreError,'RECEIPT_UNVERIFIED'):self.commit()
            self.assertEqual(self.state(),([],0))
            with closing(sqlite3.connect(self.base/'before.db')) as backup:
                backup.backup(self.db)
            self.assertEqual(self.db.execute('PRAGMA quick_check').fetchone(),('ok',))
            self.db.executescript(SCHEMA)
        self.assertEqual(self.commit(),1)

    def test_sqlite_rollback_and_cancel_at_commit_boundary(self):
        self.db.executescript("""CREATE TEMP TRIGGER refuse BEFORE INSERT ON history_commits
                              BEGIN SELECT RAISE(ABORT,'fixture'); END;""")
        with self.assertRaises(sqlite3.IntegrityError):self.commit()
        self.assertEqual(self.state(),([],0))
        self.db.execute('DROP TRIGGER refuse')
        def stop():
            return self.db.execute('SELECT count(*) FROM history_commits').fetchone()[0]>0
        with self.assertRaisesRegex(CoreError,'CANCELLED'):self.commit(cancelled=stop)
        self.assertEqual(self.state(),([],0))

    def test_process_dies_between_cursor_and_receipt_or_after_commit(self):
        # Only an explicit TemporaryDirectory with our synthetic backup is passed to a child.
        for mode,code,expected in [('inside',71,([],0)),('after',72,([(1,9)],1))]:
            child=subprocess.run([sys.executable,'-I','-B',str(Path(__file__).resolve()),
                                  'crash-test',str(self.base),mode],timeout=30,capture_output=True)
            self.assertEqual(child.returncode,code,child.stderr[-500:])
            self.assertEqual(self.state(),expected)
            self.assertEqual(self.db.execute('PRAGMA integrity_check').fetchone(),('ok',))
        self.assertEqual(self.commit(),1)
        self.assertEqual(self.state(),([(1,9)],1))

    def test_interrupted_first_inventory_survives_without_any_successful_cursor(self):
        self.assertFalse(self.history.path.exists())
        again=gather(self.pilot,self.rule,self.rows[:1])
        self.assertEqual(again.stats['history_missing'],1)
        self.assertEqual(again.finish(self.report),'GAP')
        self.assertFalse(again.path.exists())
        self.assertEqual(self.state(),([],0))

    def test_post_publication_insertion_retained_until_independently_seen_again(self):
        extra=(10,'part',3,1,1767225601,103,'other')
        self.history.confirm((self.snap.shards,self.rows+(extra,)))
        self.assertEqual(self.history.finish(self.report),'CHANGED')
        again=gather(self.pilot,self.rule,self.rows)
        self.assertEqual(again.stats['history_missing'],1)
        self.assertEqual(again.finish(self.report),'GAP')
        restored=gather(self.pilot,self.rule,self.rows+(extra,))
        self.report['coverage'].update(index_matched=3,messages=3,reverse_matched=3)
        self.assertEqual(restored.finish(self.report),'SAVED')
        self.assertEqual(self.state(),([],0))

    def test_summary_cannot_hide_a_missing_identity_or_a_changed_policy(self):
        for value in (None,False,True,0,2):
            self.report['coverage']['verified_identities']=value
            self.assertEqual(self.history.finish(self.report),'UNVERIFIED')
        self.report['coverage']['verified_identities']=1
        with self.assertRaisesRegex(CoreError,'RECEIPT_UNVERIFIED'):
            self.commit(policy=replace(self.policy,image='all'))
        self.assertEqual(self.state(),([],0))


def crash_fixture(base,mode):
    from full_media import MediaPolicy
    assert base.parent.resolve()==Path(tempfile.gettempdir()).resolve() and (base/'before.db').is_file()
    rule,=RuleStore(base/'runtime').list()
    assert rule.account=='fixture' and rule.chat=='sample@chatroom'
    pilot=base/'runtime/work/configured-pilot'
    rows=((9,'part',1,49,1767225600,101,'file_candidate'),(0,'part',2,1,1767225599,102,'other'))
    h=gather(pilot,rule,rows)
    source=SourceSnapshot(h.scope,1,frozenset(('part','empty')),rows)
    report=dict(status='COMPLETE_OBSERVED',collection=dict(status='COMPLETE_OBSERVED',processed=1,selected=1),
                publication=dict(status='PUBLISHED_OBSERVED_ARCHIVES'),coverage=dict(index_passes=2,index_shards=2,
                index_matched=2,messages=2,reverse_matched=2,observed_end=True,all_local=True,previously_absent=0,
                budget_exhausted=False,cursor_committed=False,coverage_proven=False,history_final_match=True,
                receipts_verified=True,verified_identities=1))
    with closing(sqlite3.connect(pilot/'configured.db')) as db:
        if mode=='inside':
            db.create_function('crash',0,lambda:os._exit(71))
            db.executescript('CREATE TEMP TRIGGER quit BEFORE INSERT ON history_commits BEGIN SELECT crash(); END;')
        commit_watermark(db,rule,MediaPolicy(rule.image_policy),h,report,source,run_id='a'*32,expected_generation=0)
        os._exit(72)


if __name__=='__main__' and len(sys.argv)==4 and sys.argv[1]=='crash-test':
    crash_fixture(Path(sys.argv[2]),sys.argv[3])
