import hashlib, json, sys, tempfile, unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src'))
from adapter import Message, Page, Result, Adapter
from collection_core import CoreError, Rule
from rule_store import RuleStore
from full_media import MediaPolicy, IMAGE_QUALITIES
from scan_recovery import scan, verified_scan, RecoveryCollector, execute_scan, ScanCancelled
import foundation as f, scan_cli
from history_checkpoint import LocalHistory


class HistoryCheckpointTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.rule=Rule('test','private-account','private@chatroom')
        self.shards={'private-left','private-empty'}
        self.rows=[(5,'private-left',1,3,100,999,'image'),(0,'private-left',2,1,95,891,'other')]

    def prepare(self,rows=None,shards=None):
        rows=self.rows if rows is None else rows
        shards=self.shards if shards is None else shards
        h=LocalHistory(self.root,self.rule)
        self.assertTrue(h.compare(shards,rows))
        self.assertTrue(h.confirm((shards,rows)))
        n=len(rows)
        self.good=dict(status='COMPLETE_OBSERVED',coverage=dict(index_passes=2,index_shards=len(shards),index_matched=n,
            messages=n,reverse_matched=n,observed_end=True,all_local=True,previously_absent=0,budget_exhausted=False,
            cursor_committed=False,coverage_proven=False),collection=dict(status='COMPLETE_OBSERVED',processed=n,
            selected=n,state={'items':{}}),publication=dict(status='PUBLISHED_OBSERVED_ARCHIVES'))
        return h

    def test_same_sequence_and_older_inserts_are_not_skipped(self):
        h=self.prepare()
        self.assertEqual(h.finish(self.good),'SAVED')
        self.assertNotIn(b'private',h.path.read_bytes())
        self.assertEqual(self.prepare().finish(self.good),'UNCHANGED')
        h=self.prepare(self.rows+[(s,'private-left',i,1,100,200+i,'other') for i,s in enumerate((0,4,5,6),3)])
        self.assertEqual(h.stats['history_late'],3)
        self.assertEqual(h.finish(self.good),'SAVED')
        self.assertFalse(self.good['coverage']['cursor_committed'])
        self.assertNotEqual(h.path,LocalHistory(self.root,Rule('test','other','private@chatroom')).path)

    def test_lost_empty_shard_or_reused_id_preserves_last_record(self):
        h=self.prepare()
        self.assertEqual(h.finish(self.good),'SAVED')
        data=h.read()
        for rows,shards in [(self.rows[:1],self.shards),(self.rows,{'private-left'}),
                           ([self.rows[0],(0,'private-left',2,1,95,123,'other')],self.shards)]:
            new=self.prepare(rows,shards)
            self.assertEqual(new.finish(self.good),'GAP')
            self.assertEqual(h.read(),data)

    def test_cancellation_conflict_corruption_and_replace_failure(self):
        h=self.prepare()
        self.assertFalse(h.compare(self.shards,self.rows,lambda:True))
        h=self.prepare()
        self.assertEqual(h.finish(self.good,lambda:True),'HELD')
        self.assertFalse(h.path.exists())
        self.assertEqual(self.prepare().finish(self.good),'SAVED')
        self.assertEqual(h.finish(self.good),'STALE')
        data=h.read()
        newer=self.prepare(self.rows+[(6,'private-left',3,3,101,1001,'image')])
        with patch('history_checkpoint.os.replace',side_effect=OSError()):
            self.assertEqual(newer.finish(self.good),'UNAVAILABLE')
        self.assertEqual(h.read(),data)
        self.assertFalse(list(self.root.glob('*.partial')))
        h.path.write_bytes(data[:-1])
        self.assertEqual(self.prepare().finish(self.good),'UNAVAILABLE')
        self.assertEqual(h.read(),data[:-1])

    def test_late_source_change_pending_or_failed_publication_freezes_progress(self):
        h=self.prepare()
        for part,changes in [('publication',{'status':'PARTIAL'}),('publication',{'status':'SKIPPED'}),
                             ('coverage',{'budget_exhausted':True}),('coverage',{'previously_absent':1}),
                             ('collection',{'state':{'items':{'pending':1}}}),('collection',{'processed':1}),
                             ('collection',{'recovery':{'unresolved':1}}),('collection',{'missing_recovery':{'recovery_failed':1}})]:
            self.assertEqual(h.finish(self.good|{part:self.good[part]|changes}),'HELD')
        h.confirm((self.shards,self.rows[:1]))
        self.assertEqual(h.finish(self.good),'CHANGED')
        self.assertFalse(h.path.exists())

class ScanTests(unittest.TestCase):
    def test_full_inventory_exposes_cross_run_loss_even_when_all_readers_agree(self):
        a,rows,c,table=self.indexed(550)
        with tempfile.TemporaryDirectory() as folder:
            h=LocalHistory(folder,Rule('r','a','g@chatroom'))
            _,coverage=verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True,history=h)
            self.assertFalse(coverage['cursor_committed'])
            self.assertEqual(h.stats,{'history_baseline':0})
            h.path.write_bytes(h.candidate)
            c.execute(f'DELETE FROM {table} WHERE local_id=1')
            rows[:]=[r for r in rows if (r['shard'],r['local_id'])!=('left',1)]
            _,coverage=verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True,history=h)
            self.assertEqual(coverage['index_matched'],1099)
            self.assertEqual(h.stats['history_missing'],1)
    def indexed(self,n=1104):
        import sqlite3
        from bisect import bisect_right
        chat='g@chatroom'
        table='Msg_'+hashlib.md5(chat.encode(),usedforsecurity=False).hexdigest()
        shards={}
        rows=[]
        for name in ('left','right'):
            conn=sqlite3.connect(':memory:')
            self.addCleanup(conn.close)
            shards[conn]=name
            conn.execute(f'CREATE TABLE {table}(local_id,sort_seq,local_type,create_time,server_id)')
            batch=[(i,max(0,i-530),3,1767225600,i) for i in range(n)]
            conn.executemany(f'INSERT INTO {table} VALUES(?,?,?,?,?)',batch)
            rows.extend(dict(shard=name,local_id=lid,sort_seq=seq,create_time=t,type='图片') for lid,seq,_,t,_ in batch)
        rows.sort(key=lambda m:-m['sort_seq'])
        def ascending(user,since_seq,limit):
            ordered=sorted(rows,key=lambda m:m['sort_seq'])
            offset=bisect_right(ordered,since_seq,key=lambda m:m['sort_seq'])
            return ordered[offset:offset+limit]
        db=SimpleNamespace(get_messages=lambda user,limit,offset:rows[offset:offset+limit],
            get_new_messages=ascending,_shard_label=shards.get,_msg_type_name={3:'图片',8594229559345:'红包'}.get,
            _run_msg_query=lambda user,read:read([(c,table) for c in shards]))
        return Adapter('a',db),rows,next(iter(shards)),table

    def test_independent_shard_inventory_handles_large_ties_and_empty(self):
        for n in (0,1104):
            a,rows,_,_=self.indexed(n)
            page,c=verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True)
            self.assertEqual((len(page.messages),c['index_matched'],c['index_shards'],c['index_passes']),(2*n,2*n,2,2))
            self.assertEqual([(m.shard,m.local_id) for m in page.messages],[(r['shard'],r['local_id']) for r in rows])
            self.assertFalse(c['coverage_proven'] or c['cursor_committed'] or page.can_commit)
        with self.assertRaisesRegex(CoreError,'INVALID_SCAN_BUDGET'):
            verified_scan(a,'g@chatroom',max_pages=20,indexed=True)

    def test_shard_cursor_short_read_fails_even_if_paging_agrees(self):
        from adapter import AdapterError
        a,rows,c,t=self.indexed(5)
        class ShortReader:
            def execute(self,sql):
                return c.execute(sql if 'count(*)' in sql else sql+' LIMIT 4')
        a.db._shard_label=lambda conn:'left'
        a.db._run_msg_query=lambda chat,read:read([(ShortReader(),t)])
        with self.assertRaisesRegex(AdapterError,'SCAN_INDEX_COUNT_MISMATCH'):
            a.history_index('g@chatroom')

    def test_index_blocks_shared_reader_gap_and_equal_count_substitution(self):
        a,rows,_,_=self.indexed()
        lost=rows.pop(780)
        self.assertEqual(len(verified_scan(a,'g@chatroom',max_pages='all_local')[0].messages),len(rows))
        for replace in (False,True):
            if replace:rows.insert(780,dict(lost,local_id=99999))
            with self.assertRaisesRegex(CoreError,'SCAN_INDEX_MISMATCH'):
                verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True)

    def test_explicit_wrapper_label_overrides_generic_low_bits(self):
        a,rows,c,t=self.indexed(1)
        c.execute(f'UPDATE {t} SET local_type=8594229559345')
        rows[0]['type']='红包'
        page,_=verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True)
        self.assertEqual([m.kind for m in page.messages],['other','image'])

    def test_index_retries_transient_missing_row_and_rejects_server_id_reuse(self):
        a,rows,c,t=self.indexed()
        original=a.db.get_new_messages
        def gap(*args,**kw):
            a.db.get_new_messages=original
            return original(*args,**kw)[1:]
        a.db.get_new_messages=gap
        self.assertEqual(verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True)[1]['scan_attempts'],2)
        def change(phase,i,n):
            if phase=='reverse' and i==1:c.execute(f'UPDATE {t} SET server_id=6000 WHERE local_id=1')
        with self.assertRaisesRegex(CoreError,'SCAN_RETRY_LOST_MESSAGES'):
            verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True,progress=change)

    def test_index_stops_on_cancellation_wrong_group_missing_or_duplicate_shard(self):
        from adapter import AdapterError
        a,rows,c,t=self.indexed()
        stop=[]
        with self.assertRaises(ScanCancelled):
            verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True,
                progress=lambda phase,i,n:stop.append(phase),cancelled=lambda:bool(stop))
        with self.assertRaisesRegex(AdapterError,'SCAN_INDEX_UNAVAILABLE'):
            verified_scan(a,'other@chatroom',max_pages='all_local',indexed=True)
        for invalid in (None,[],[(c,t),(c,t)]):
            a.db._run_msg_query=lambda chat,read:None if invalid is None else read(invalid)
            with self.assertRaisesRegex(AdapterError,'SCAN_INDEX_UNAVAILABLE'):
                verified_scan(a,'g@chatroom',max_pages='all_local',indexed=True)
    def adapter(self,n):
        rows=[dict(shard='s'+str(i%2),local_id=i,sort_seq=i//2,type='图片',sender_username='x',create_time=1767225600) for i in range(n,0,-1)]
        return Adapter('a',SimpleNamespace(get_messages=lambda chat,limit,offset:rows[offset:offset+limit])),rows
    def two_way(self,n):
        a,rows=self.adapter(n)
        def ascending(chat,since_seq,limit):
            self.assertEqual(chat,'g@chatroom')
            return sorted((r for r in rows if r['sort_seq']>since_seq),key=lambda r:r['sort_seq'])[:limit]
        a.db.get_new_messages=ascending
        return a,rows

    def test_local_history_passes_old_ceiling_and_preserves_zero(self):
        a,rows=self.two_way(20017)
        for budget,n in [(20,2000),(200,20000),('all_local',20017)]:
            page,c=verified_scan(a,'g@chatroom',max_pages=budget)
            self.assertEqual([m.local_id for m in page.messages],[x['local_id'] for x in rows[:n]])
            self.assertEqual(c['reverse_matched'],n)
            self.assertEqual(c['observed_end'],budget=='all_local')
            self.assertFalse(c['coverage_proven'] or c['cursor_committed'] or page.can_commit)
        self.assertEqual(page.messages[-1].sort_seq,0)

    def test_large_tie_never_advances_past_unread_rows(self):
        a,rows=self.two_way(2317)
        for row in rows:row['sort_seq']=42
        for budget,n in [(20,2000),('all_local',2317)]:
            p,c=verified_scan(a,'g@chatroom',max_pages=budget)
            self.assertEqual(c['reverse_matched'],n)
            self.assertEqual(len(p.messages),n)
        rows[1200]['shard']='another-shard'
        rows[1200]['local_id']=rows[1199]['local_id']
        self.assertEqual(verified_scan(a,'g@chatroom',max_pages='all_local')[1]['reverse_matched'],2317)

    def test_stable_internal_gap_and_metadata_difference_are_detected(self):
        a,rows=self.two_way(1060)
        for changed in (rows[:666]+rows[667:],rows[:666]+[dict(rows[666],type='视频')]+rows[667:],[]):
            a.db.get_messages=lambda chat,limit,offset:changed[offset:offset+limit]
            self.assertTrue(scan(a,'g@chatroom')[1]['observed_end'])
            with self.assertRaisesRegex(CoreError,'SCAN_REVERSE_MISMATCH'):
                verified_scan(a,'g@chatroom',max_pages='all_local')

    def test_changed_window_restarts_once_then_matches(self):
        a,rows=self.two_way(508)
        cut=rows[:50]+rows[51:]
        a.db.get_messages=lambda chat,limit,offset:(cut if limit==500 else rows)[offset:offset+limit]
        events=[]
        page,c=verified_scan(a,'g@chatroom',max_pages='all_local',progress=lambda phase,i,n:events.append(phase))
        self.assertEqual(events.count('restart'),1)
        self.assertEqual((len(page.messages),c['scan_attempts']),(508,2))
        self.assertEqual(c['page_size'],400)

    def test_reverse_cancellation_and_concurrent_head_change(self):
        a,rows=self.two_way(781)
        steps=[]
        with self.assertRaises(ScanCancelled):
            verified_scan(a,'g@chatroom',max_pages='all_local',progress=lambda phase,i,n:steps.append(phase),
                          cancelled=lambda:'reverse' in steps)
        def changed(phase,i,n):
            if phase=='reverse' and n==len(rows):rows.insert(0,dict(rows[0],local_id=len(rows)+1,sort_seq=len(rows)+1))
        with self.assertRaisesRegex(CoreError,'SCAN_CHANGED_DURING_RECHECK'):
            verified_scan(a,'g@chatroom',max_pages='all_local',progress=changed)

    def test_retry_cannot_hide_loss_common_to_both_readers(self):
        a,rows=self.two_way(20)
        a.db.get_messages=lambda chat,limit,offset:rows[1:][offset:offset+limit]
        def drop(phase,i,n):
            if phase=='restart':
                rows.pop(0)
                a.db.get_messages=lambda chat,limit,offset:rows[offset:offset+limit]
        with self.assertRaisesRegex(CoreError,'SCAN_RETRY_LOST_MESSAGES'):
            verified_scan(a,'g@chatroom',max_pages='all_local',progress=drop)

    def test_bounded_reverse_never_reads_older_items(self):
        a,rows=self.two_way(2350)
        old=a.db.get_new_messages
        def guarded(chat,since_seq,limit):
            result=old(chat,since_seq,limit)
            self.assertTrue(all(x['local_id']>350 for x in result))
            return result
        a.db.get_new_messages=guarded
        self.assertTrue(verified_scan(a,'g@chatroom',max_pages=20)[1]['budget_exhausted'])

    def test_empty_needs_both_readers(self):
        from adapter import AdapterError
        a,_=self.two_way(0)
        self.assertEqual(verified_scan(a,'g@chatroom',max_pages='all_local')[1]['reverse_matched'],0)
        del a.db.get_new_messages
        with self.assertRaisesRegex(AdapterError,'SCAN_REVERSE_UNAVAILABLE'):
            verified_scan(a,'g@chatroom',max_pages='all_local')
    def test_tied_incremental_boundary_and_extended_history(self):
        a,rows=self.adapter(2317)
        for row in rows:row['sort_seq']=42
        a.db.get_new_messages=lambda chat,since_seq,limit:[r for r in rows if r['sort_seq']>since_seq][:limit]
        first=a.incremental('g@chatroom',41)
        self.assertEqual(len(first.messages),200)
        self.assertEqual(a.incremental('g@chatroom',first.messages[-1].sort_seq).messages,())
        bounded,c=scan(a,'g@chatroom',max_pages=20)
        self.assertEqual(len(bounded.messages),2000)
        self.assertTrue(c['budget_exhausted'])
        extended,c=scan(a,'g@chatroom',max_pages=200)
        self.assertEqual([m.local_id for m in extended.messages],list(range(2317,0,-1)))
        self.assertTrue(c['equal_sequence_observed'] and c['observed_end'])
        self.assertFalse(c['coverage_proven'] or c['cursor_committed'])
        self.assertEqual(c['seams_checked'],23)
        self.assertTrue(c['end_checked'])

    def test_stable_offset_omission_across_ties_is_rejected(self):
        a,rows=self.adapter(9)
        for row in rows:row['sort_seq']=10
        def get(chat,limit,offset):
            start=offset+int(limit==4 and offset>=4)
            return rows[start:start+limit]
        a.db.get_messages=get
        with self.assertRaisesRegex(CoreError,'SCAN_BOUNDARY_MISMATCH'):scan(a,'g@chatroom',limit=4)

    def test_stable_premature_short_page_is_rejected(self):
        a,rows=self.adapter(5)
        a.db.get_messages=lambda chat,limit,offset:rows[offset:offset+min(limit,2)]
        with self.assertRaisesRegex(CoreError,'SCAN_BOUNDARY_MISMATCH'):scan(a,'g@chatroom',limit=4)

    def test_seam_checks_cannot_expand_scan_budget(self):
        a,rows=self.adapter(17)
        def bounded(chat,limit,offset):
            self.assertLessEqual(offset+limit,8)
            return rows[offset:offset+limit]
        a.db.get_messages=bounded
        page,c=scan(a,'g@chatroom',limit=4,max_pages=2)
        self.assertEqual(len(page.messages),8)
        self.assertEqual(c['seams_checked'],1)
        self.assertFalse(c['end_checked'])

    def test_stop_at_page_boundary_then_restart(self):
        from scan_recovery import ScanCancelled
        a,_=self.adapter(207)
        for at in (1,4,6):
            calls=[]
            with self.assertRaises(ScanCancelled):
                scan(a,'g@chatroom',progress=lambda *args:calls.append(args),cancelled=lambda:len(calls)>=at)
            self.assertEqual(len(calls),at)
            self.assertEqual(len(scan(a,'g@chatroom')[0].messages),207)

    def test_insert_between_pages_rejected(self):
        a,rows=self.adapter(204)
        def update(phase,i,n):
            if phase=='read' and i==1:rows.insert(0,dict(rows[0],local_id=999,sort_seq=999))
        with self.assertRaisesRegex(CoreError,'SCAN_PAGE_OVERLAP'):scan(a,'g@chatroom',progress=update)
        self.assertEqual(len(scan(a,'g@chatroom')[0].messages),205)

    def test_beyond_sixty(self):
        a,_=self.adapter(261);p,e=scan(a,'g@chatroom',limit=100,max_pages=5);self.assertEqual(len(p.messages),261);self.assertEqual(e['pages'],3);self.assertTrue(e['observed_end']);self.assertFalse(p.can_commit);self.assertFalse(e['coverage_proven'])
    def test_budget(self):
        a,_=self.adapter(261);p,e=scan(a,'g@chatroom',limit=100,max_pages=2);self.assertEqual(len(p.messages),200);self.assertTrue(e['budget_exhausted']);self.assertFalse(e['observed_end'])
    def test_ties(self):
        a,_=self.adapter(4);p,e=scan(a,'g@chatroom',limit=2,max_pages=3);self.assertTrue(e['equal_sequence_observed']);self.assertEqual(len(p.messages),4)
    def test_empty(self):
        a,_=self.adapter(0);p,e=scan(a,'g@chatroom');self.assertEqual(len(p.messages),0);self.assertTrue(e['observed_end']);self.assertFalse(e['coverage_proven'])
    def test_overlap(self):
        a,rows=self.adapter(4);a.db.get_messages=lambda chat,limit,offset:rows[:limit]
        with self.assertRaisesRegex(CoreError,'SCAN_PAGE_OVERLAP'):scan(a,'g@chatroom',limit=2)
    def test_changed(self):
        a,rows=self.adapter(3);n=0
        def get(chat,limit,offset):
            nonlocal n;n+=1
            return [dict(r,create_time=42) for r in rows] if n>1 else rows
        a.db.get_messages=get
        with self.assertRaisesRegex(CoreError,'SCAN_CHANGED'):scan(a,'g@chatroom')

class RecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)/'runtime';self.store=RuleStore(self.root)
        self.rule=self.store.create(dict(account='a',chat='g@chatroom',display_name='test',destination=r'C:\Archive\Test'))
        self.path=self.root/'work'/'configured-pilot';self.c=RecoveryCollector(self.path,self.rule,'wx');self.addCleanup(lambda:self.c.close());self.c.save_policy(MediaPolicy('local_high','prefer_high'))
        self.m=Message('a','g@chatroom','s',1,1,'image','x',1767225600)
        self.r=Rule(self.rule.rule_id,'a','g@chatroom');self.raw={1:dict(shard='s',local_id=1,sort_seq=1,local_type=3,sender_username='x',create_time=1767225600)}
        self.a=SimpleNamespace(account='a',db=SimpleNamespace(get_message_row=lambda chat,i,**kw:self.raw.get(i)))
    def result(self,stage,data,quality='mid'):
        p=stage/'image.jpg';p.write_bytes(data);return Result('local_media_verified',IMAGE_QUALITIES[quality],str(p),hashlib.sha256(data).hexdigest(),len(data),original_name='image.jpg')
    def run_page(self,messages,extract,**kw):return execute_scan(self.c,self.rule,self.a,Page(tuple(messages),'SHORT_PAGE'),extract,**kw)
    def test_previously_visible_absence_preserves_archive(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a','mid'))
        self.assertEqual(self.c.absent_observations(self.rule,Page((),'EMPTY_PAGE')),1)
        self.assertEqual(self.c.absent_observations(self.rule,Page((self.m,),'SHORT_PAGE')),0)
        self.assertTrue(self.c.already_archived(self.r,self.m))
    def test_interrupted_before_first_item_is_still_a_prior_observation(self):
        self.c.observe(self.rule,[self.m])
        self.assertEqual(self.c.absent_observations(self.rule,Page((),'EMPTY_PAGE')),1)
    def test_retry_by_reason_separates_new_pending_from_old(self):
        from dataclasses import replace
        from collection_pilot import pending
        self.run_page([self.m],lambda m,p:pending('MEDIA_NOT_AVAILABLE'))
        other=replace(self.m,local_id=2,sort_seq=2)
        r=self.run_page([self.m,other],lambda m,p:self.result(p,b'old') if m==self.m else pending('MEDIA_NOT_AVAILABLE'))
        self.assertEqual(r['retry_by_reason'],{'MEDIA_NOT_AVAILABLE':{'archived':1}})
        self.assertEqual(r['counts']['pending'],1)
    def test_raw_video_tied_to_exact_row(self):
        from full_media import extract_media, VIDEO_RAW
        m=Message('a','g@chatroom','s',1,1,'video','x',1767225600)
        data=b'raw'
        checksum=hashlib.md5(data,usedforsecurity=False).hexdigest()
        xml=f'<msg><videomsg rawlength="3" rawmd5="{checksum}"/></msg>'
        key='a'*32
        base=self.root/'a'
        self.a.db.account_dir=base
        path=base/'msg/video/2026-01'/(key+'_raw.mp4')
        path.parent.mkdir(parents=True)
        row=self.raw[1]
        row.update(local_type=43,packed_info=key.encode(),content=xml)
        def read(policy=self.c.policy):
            with tempfile.TemporaryDirectory() as stage:
                return extract_media(self.a,m,Path(stage),policy,video_tier=VIDEO_RAW)
        with patch('full_media.video_check',return_value=({'display_width':1920,'display_height':1080},None)) as check:
            self.assertNotEqual(read().quality,VIDEO_RAW)
            for bad in (b'bad',b'partial'):
                path.write_bytes(bad)
                self.assertEqual(read().reason,'MESSAGE_METADATA_MISMATCH')
            path.write_bytes(data)
            for field,value in [('content','<msg/>'),('packed_info',b'b'*32),('packed_info',key.encode()+b' '+b'b'*32),('compress_content',xml.replace(checksum,'0'*32)),('sort_seq',2)]:
                with patch.dict(row,{field:value}):
                    self.assertNotEqual(read().quality,VIDEO_RAW)
            self.assertNotEqual(read(MediaPolicy()).quality,VIDEO_RAW)
            check.assert_not_called()
            result=read()
            self.assertEqual((result.quality,result.sha256),(VIDEO_RAW,hashlib.sha256(data).hexdigest()))
            check.return_value=(None,'MEDIA_DECODE_FAILED')
            self.assertEqual(read().reason,'MEDIA_DECODE_FAILED')

    def test_strict_raw_video_checks_both_identity_and_short_edge(self):
        from full_media import extract_media,VIDEO_HD,VIDEO_RAW
        from target_publish import allowed
        m=Message('a','g@chatroom','s',1,1,'video','x',1767225600)
        self.a.db.account_dir=self.root/'a'
        path=self.a.db.account_dir/'msg/video/2026-01'/('a'*32+'_raw.mp4')
        path.parent.mkdir(parents=True)
        path.write_bytes(b'raw')
        md=hashlib.md5(b'raw',usedforsecurity=False).hexdigest()
        self.raw[1].update(local_type=43,packed_info=b'a'*32,content=f'<msg><videomsg rawlength="3" rawmd5="{md}"/></msg>')
        def read(policy=MediaPolicy(),tier=None):
            with tempfile.TemporaryDirectory() as stage:
                return extract_media(self.a,m,Path(stage),policy,video_tier=tier,upgrade_only=True)
        with patch('full_media.video_check',return_value=({'display_width':1080,'display_height':1920},None)) as check:
            self.assertEqual(read().quality,VIDEO_HD)
            self.assertTrue(allowed(VIDEO_HD,MediaPolicy(),['video']))
            self.assertFalse(allowed(VIDEO_RAW,MediaPolicy(),['video']))
            check.return_value=({'display_width':720,'display_height':1920},None)
            self.assertEqual(read().status,'pending')
            self.assertEqual(read(self.c.policy).quality,VIDEO_RAW)
            self.assertEqual(read(self.c.policy,VIDEO_HD).status,'pending')
            check.return_value=({'display_width':1080,'display_height':1920},None)
            path.write_bytes(b'bad')
            self.assertEqual(read().status,'pending')

    def test_exact_original_requires_consistent_source_size_and_digest(self):
        from full_media import IMAGE_EXACT,extract_media
        from target_publish import allowed
        data=b'jpeg'
        md=hashlib.md5(data,usedforsecurity=False).hexdigest()
        xml=f'<msg><img hdlength="4" md5="{md}" originsourcemd5="{md}"/></msg>'
        self.raw[1].update(content=xml)
        def download(*args,save_dir,**kw):
            return self.result(Path(save_dir),data).path
        self.a.media=SimpleNamespace(image_status=lambda *a,**kw:dict(tiers={'original':1}),download_image=download)
        def read(policy=MediaPolicy(),tier=None):
            with tempfile.TemporaryDirectory() as stage,patch('full_media.image_check',return_value=('.jpg',None)):
                return extract_media(self.a,self.m,Path(stage),policy,image_tier=tier)
        self.assertEqual(read().quality,IMAGE_EXACT)
        self.assertTrue(allowed(IMAGE_EXACT,MediaPolicy(),['image']))
        self.assertEqual(read(self.c.policy,IMAGE_QUALITIES['original']).quality,IMAGE_QUALITIES['original'])
        for bad in (xml.replace(md,'b'*32),xml.replace('"4"','"5"'),xml.replace('originsourcemd5','unknown'),'<msg/>','<!DOCTYPE msg>'+xml):
            with patch.dict(self.raw[1],compress_content=bad):
                self.assertEqual(read().status,'pending')
                if bad in (xml.replace(md,'b'*32),xml.replace('"4"','"5"')):
                    self.assertEqual(read(self.c.policy).reason,'MESSAGE_METADATA_MISMATCH')
                else:self.assertEqual(read(self.c.policy).quality,IMAGE_QUALITIES['original'])

    def peer_fixture(self):
        from dataclasses import replace
        self.c.r4d_ledger=True
        other=replace(self.m,local_id=2,sort_seq=2,create_time=self.m.create_time+86400)
        md=hashlib.md5(b'test',usedforsecurity=False).hexdigest()
        origin='a'*32
        self.raw[1].update(content=f'<msg><img originsourcemd5="{origin}"/></msg>')
        self.raw[2]=dict(self.raw[1],local_id=2,sort_seq=2,create_time=other.create_time,
                         content=f'<msg><img originsourcemd5="{origin}" md5="{md}" hdlength="4"/></msg>')
        self.a.media=SimpleNamespace(image_status=lambda chat,i,**kw:dict(tiers={'original':1} if i==2 else {}),
            download_image=lambda chat,i,save_dir,**kw:self.result(Path(save_dir),b'test').path)
        return other

    def test_peer_original_requires_same_date_scope_and_consensus(self):
        from full_media import extract_media,PEER_IMAGE
        from scan_recovery import SourceFiles
        from dataclasses import replace
        other=self.peer_fixture()
        def read(policy=self.c.policy):
            with tempfile.TemporaryDirectory() as d,patch('full_media.image_check',return_value=('.jpg',None)):
                return extract_media(self.a,self.m,Path(d),policy,source_files=SourceFiles(self.c,self.a,Page((self.m,other),'test')))
        found=read()
        self.assertEqual(found.quality,PEER_IMAGE)
        self.assertEqual(found.source,other)
        self.assertNotIn('source',found.public())
        self.assertEqual(read(MediaPolicy()).status,'pending')
        with patch.object(self.c,'configured_rule',replace(self.rule,end_date='2026-01-01')):
            self.assertEqual(read().status,'pending')
        with patch.dict(self.raw[1],compress_content=self.raw[1]['content'].replace('a'*32,'b'*32)):
            self.assertEqual(read().status,'pending')
        with patch.dict(self.raw[2],content=self.raw[2]['content'].replace('"4"','"5"')):
            self.assertEqual(read().status,'pending')

    def test_peer_exact_restore_uses_original_message_and_rejects_changed_content(self):
        from full_media import extract_media
        from scan_recovery import SourceFiles
        from target_publish import publish
        from r4d_maintenance import recollect_exact
        other=self.peer_fixture()
        index=SourceFiles(self.c,self.a,Page((self.m,other),'test'))
        with patch('full_media.image_check',return_value=('.jpg',None)):
            self.run_page([self.m],lambda m,d:extract_media(self.a,m,d,self.c.policy,source_files=index),upgrade=False)
        target=self.root.parent/'trial';target.mkdir()
        publish(self.root,self.path,self.rule,destination=target,approved=True,ledger=True)
        h,path=self.c.db.execute('SELECT digest,path FROM blobs').fetchone()
        saved,=[p for p in target.rglob('*') if p.is_file()]
        saved.unlink();(self.path/path).unlink()
        def read(m,stage,image_tier):
            self.assertEqual((m,image_tier),(other,IMAGE_QUALITIES['original']))
            return self.result(stage,data,'original')
        with patch('r4d_maintenance.target_for',return_value=target):
            for data,state in [(b'fake','source_unavailable_or_different'),(b'test','recollected_exact')]:
                res=recollect_exact(self.root,self.path,self.rule,dict(digest=h,approved=True),None,image_extract=read)
                self.assertEqual(res['state'],state)
        self.assertEqual(saved.read_bytes(),b'test')

    def source_fixture(self):
        from scan_recovery import SourceFiles
        from full_media import extract_media
        from dataclasses import replace
        self.c.r4d_ledger=True
        self.c.save_policy(MediaPolicy())
        file=replace(self.m,kind='file_candidate',local_id=2,sort_seq=2)
        data=b'file'
        md=hashlib.md5(data,usedforsecurity=False).hexdigest()
        self.raw[1]['content']=f'<msg><img originsourcemd5="{md}"/></msg>'
        self.raw[2]=dict(self.raw[1],local_id=2,sort_seq=2,local_type=49,content='<msg><appmsg><type>6</type></appmsg></msg>')
        self.a.media=SimpleNamespace(_file_info=lambda row:('test.jpg',4,md),image_status=lambda *a,**kw:dict(tiers={}))
        page=Page((self.m,file),'test')
        sources=SourceFiles(self.c,self.a,page)
        def extract(m,stage):
            if m==file:
                return replace(self.result(stage,data),status='message_metadata_verified',quality='attachment_message_md5_size',original_name='test.jpg')
            return extract_media(self.a,m,stage,self.c.policy,source_files=sources)
        with patch('scan_recovery.image_check',return_value=('.jpg',None)):
            result=self.run_page(page.messages,extract,source_files=sources,upgrade=False)
        self.assertEqual(result['counts'].get('duplicate'),1)
        return sources,md,file

    def test_source_file_first_pass_publication_once_and_exact_record(self):
        from full_media import SOURCE_FILE
        from target_publish import allowed,publish
        self.source_fixture()
        self.assertEqual(self.c.db.execute('SELECT count(*) FROM blobs').fetchone(),(1,))
        q=SOURCE_FILE['image']
        self.assertTrue(allowed(q,MediaPolicy(),['file','image']))
        self.assertFalse(allowed(q,MediaPolicy(),['image']))
        self.assertFalse(allowed(q,MediaPolicy(),['file','video']))
        body,=self.c.db.execute('SELECT body FROM r4d_source_versions WHERE quality=?',(q,)).fetchone()
        self.assertEqual(json.loads(body)['provenance'],'source_file_reference')
        target=self.root.parent/'out';target.mkdir()
        for _ in range(2):
            result=publish(self.root,self.path,self.rule,destination=target,approved=True,ledger=True)
            self.assertEqual(result['eligible_unique_files'],1)
        self.assertEqual([p.read_bytes() for p in target.rglob('*') if p.is_file()],[b'file'])

    def test_source_file_rejects_off_scope_ambiguous_corrupt_and_invalid_format(self):
        from dataclasses import replace
        from scan_recovery import SourceFiles
        sources,md,file=self.source_fixture()
        with tempfile.TemporaryDirectory() as work:
            def read(index=sources,m=self.m):
                with tempfile.TemporaryDirectory(dir=work) as d:return index.resolve(m,md,Path(d),None,None)
            self.assertIsNone(read(m=replace(self.m,chat='another')))
            self.assertIsNone(read(SourceFiles(self.c,self.a,Page((self.m,),'test'))))
            with self.assertRaises(CoreError):SourceFiles(self.c,self.a,Page((self.m,replace(file,account='other')),'test'))
            with patch('scan_recovery.image_check',return_value=(None,'MEDIA_DECODE_FAILED')):
                self.assertIsNone(read())
            with patch('scan_recovery.image_check',return_value=('.jpg',None)):
                self.assertIsNotNone(read())
                with patch.dict(sources.index[md],{'other':None}):self.assertIsNone(read())
                path,=self.c.db.execute('SELECT path FROM blobs').fetchone()
                (self.path/path).write_bytes(b'fake')
                self.assertIsNone(read())

    def test_upgrade_timeout_is_partial_and_preserves_previous_file(self):
        from collection_pilot import pending
        self.run_page([self.m],lambda m,p:self.result(p,b'old'),upgrade=False)
        before=self.c.db.execute('SELECT state,quality,digest FROM items').fetchall()
        failed=self.run_page([self.m],lambda *a:pending('IMAGE_READ_TIMEOUT'))
        self.assertEqual(failed['status'],'PARTIAL')
        self.assertEqual(failed['upgrade'],{'failed':1})
        self.assertEqual(failed['upgrade_reasons'],{'IMAGE_READ_TIMEOUT':1})
        self.assertEqual(before,self.c.db.execute('SELECT state,quality,digest FROM items').fetchall())
        path=self.c.db.execute('SELECT path FROM blobs').fetchone()[0]
        self.assertEqual((self.path/path).read_bytes(),b'old')

    def test_timeout_does_not_discard_next_item_or_lose_retry(self):
        from dataclasses import replace
        from collection_pilot import pending
        other=replace(self.m,local_id=2,sort_seq=2)
        first=self.run_page([self.m,other],lambda m,p:pending('IMAGE_READ_TIMEOUT') if m==self.m else self.result(p,b'next'),upgrade=False)
        self.assertEqual(first['status'],'PARTIAL')
        self.assertEqual(first['pending_reasons'],{'IMAGE_READ_TIMEOUT':1})
        self.assertEqual(first['counts'].get('archived'),1)
        retry=self.run_page([self.m,other],lambda m,p:self.result(p,b'recovered'),upgrade=False)
        self.assertEqual(retry['retry_by_reason'],{'IMAGE_READ_TIMEOUT':{'archived':1}})
        self.assertEqual(self.c.db.execute("SELECT count(*) FROM items WHERE state='archived'").fetchone()[0],2)

    def test_upgrade_decode_failure_is_visible_and_old_file_survives(self):
        from collection_pilot import pending
        self.run_page([self.m],lambda m,p:self.result(p,b'old'),upgrade=False)
        failed=self.run_page([self.m],lambda *a:pending('MEDIA_DECODE_FAILED'))
        self.assertEqual(failed['status'],'PARTIAL')
        self.assertEqual(failed['upgrade'],{'failed':1})
        self.assertEqual(failed['state']['archived_quality'],{IMAGE_QUALITIES['mid']:1})
        self.assertEqual(self.run_page([self.m],lambda *a:pending('MEDIA_NOT_AVAILABLE'))['upgrade'],{'not_improved':1})

    def test_png_is_an_upgrade_but_never_an_original(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'jpeg'),upgrade=False)
        upgraded=self.run_page([self.m],lambda m,p:self.result(p,b'png','mid_png'))
        self.assertEqual(upgraded['upgrade'],{'upgraded_image':1})
        self.assertEqual(upgraded['upgrade_remaining']['lower_image_tier'],1)
        again=self.run_page([self.m],lambda m,p:self.result(p,b'jpeg'))
        self.assertEqual(again['upgrade'],{'not_improved':1})
        better=self.run_page([],lambda m,p:self.result(p,b'orig','original'))
        self.assertEqual(better['upgrade'],{'upgraded_image':1})
        self.assertEqual(better['state']['files'],3)
        self.assertEqual(self.c.db.execute('select count(*) from media_versions').fetchone()[0],3)

    def test_video_duplicate_upgrade_one_source_only(self):
        from full_media import VIDEO_RAW
        from collection_pilot import pending
        ms=[Message('a','g@chatroom','s',i,i,'video','x',1767225600) for i in (1,2)]
        def video(stage,data,quality):
            p=stage/'video.mp4';p.write_bytes(data)
            return Result('local_media_verified',quality,str(p),hashlib.sha256(data).hexdigest(),len(data),original_name='video.mp4')
        def unexpected(*args):self.fail('unexpected extraction')
        def raw(m,p):
            return video(p,b'raw',VIDEO_RAW) if m.local_id==1 else pending('VIDEO_HIGH_QUALITY_UNCONFIRMED')
        first=self.run_page(ms,lambda m,p:video(p,b'shared','video_cache_decoded'),video_upgrade=unexpected)
        self.assertEqual(first['state']['files'],1)
        self.assertEqual(self.run_page(ms,unexpected)['upgrade'],{})
        self.assertEqual(self.run_page([],unexpected,video_upgrade=unexpected)['upgrade'],{})
        result=self.run_page(ms,unexpected,video_upgrade=raw)
        self.assertEqual(result['upgrade'],{'upgraded_video':1,'not_improved':1})
        self.assertEqual(result['state']['files'],2)
        self.assertEqual(self.c.db.execute('SELECT local_id,quality FROM items ORDER BY local_id').fetchall(),[(1,VIDEO_RAW),(2,'video_cache_decoded')])
        self.assertEqual(self.run_page(ms,unexpected,video_upgrade=raw)['upgrade'],{'not_improved':1})

    def test_video_preference_and_exact_restore_do_not_cross_tiers(self):
        from full_media import extract_media, VIDEO_RAW
        from target_publish import allowed
        m=Message('a','g@chatroom','s',1,1,'video','x',1767225600)
        self.raw[1]['local_type']=43
        def ordinary(chat,lid,save_dir,shard):
            p=Path(save_dir)/'cache.mp4';p.write_bytes(b'cache')
            return str(p)
        self.a.media=SimpleNamespace(download_video=ordinary)
        raw=Result('local_media_verified',VIDEO_RAW,original_name='raw.mp4')
        def read(tier):
            with tempfile.TemporaryDirectory() as stage:
                return extract_media(self.a,m,Path(stage),self.c.policy,video_tier=tier)
        with patch('full_media.local_raw_video',return_value=raw) as high,patch('full_media.video_check',return_value=({'display_width':1280,'display_height':720},None)):
            self.assertEqual(read(None),raw)
            self.assertEqual(read('video_cache_decoded').quality,'video_cache_decoded')
            high.assert_called_once()
            high.return_value=None
            self.assertEqual(read(VIDEO_RAW).status,'pending')
            self.assertEqual(read(None).quality,'video_cache_decoded')
        self.assertTrue(allowed(VIDEO_RAW,self.c.policy,['video']))
        self.assertFalse(allowed(VIDEO_RAW,MediaPolicy(),['video']))
        self.assertFalse(allowed(VIDEO_RAW,self.c.policy,['file']))

    def test_no_off_page_archived_lookup_when_upgrade_disabled(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        with patch.object(self.a.db,'get_message_row') as lookup:
            self.run_page([],lambda *_:self.fail('unexpected extraction'),upgrade=False)
            lookup.assert_not_called()

    def test_long_batch(self):
        ms=[Message('a','g@chatroom','s',i,i,'image',None,1767225600) for i in range(100)]
        r=self.run_page(ms,lambda m,p:self.result(p,str(m.local_id).encode()),upgrade=False);self.assertEqual(r['counts'],{'archived':100});self.assertEqual(r['state']['files'],100);self.assertFalse(r['cursor_committed'])
    def test_legacy_pending_outside_page(self):
        from collection_pilot import pending
        self.c.process(self.r,self.m,pending('MEDIA_NOT_AVAILABLE'))
        r=self.run_page([],lambda m,p:self.result(p,b'a'),upgrade=False);self.assertEqual(r['recovery']['recovered_identity'],1);self.assertEqual(r['counts'],{'archived':1})
    def test_unavailable_first_identity_does_not_starve_following_pending(self):
        from dataclasses import replace
        from collection_pilot import pending
        from retry_schedule import RetrySchedule
        second=replace(self.m,local_id=2,sort_seq=2)
        self.run_page([self.m,second],lambda m,p:pending('MEDIA_NOT_AVAILABLE'),upgrade=False)
        self.raw[2]=dict(self.raw.pop(1),local_id=2,sort_seq=2)
        def recover(now):
            return self.c.recover_messages(self.rule,self.a,set(),budget=1,upgrade=False,
                                           schedule=RetrySchedule(self.c,now=now,force=True))
        found,rec=recover(10)
        self.assertEqual(found,())
        self.assertEqual((rec['source_missing'],rec['budget_exhausted']),(1,1))
        found,rec=recover(11)
        self.assertEqual(found,(second,))
    def test_recovery_refuses_changed_time_or_type(self):
        from collection_pilot import pending
        self.run_page([self.m],lambda m,p:pending('MEDIA_NOT_AVAILABLE'),upgrade=False)
        original=self.raw[1]
        for change in ({'create_time':1},{'local_type':49}):
            self.raw[1]=original|change
            r=self.run_page([],lambda m,p:self.fail('identity mismatch'),upgrade=False)
            self.assertEqual(r['recovery']['identity_unconfirmed'],1)
            self.assertEqual(r['retry_outcome'],{'previous':1,'pending':1})
    def test_observation_interrupted(self):
        self.c.observe(self.rule,[self.m]);r=self.run_page([],lambda m,p:self.result(p,b'a'),upgrade=False);self.assertEqual(r['counts'],{'archived':1})

    def test_cancel_between_items_reopen_and_finish_without_reextracting(self):
        from dataclasses import replace
        messages=[replace(self.m,local_id=i,sort_seq=i) for i in range(1,127)]
        calls=[]
        def extract(m,p):
            calls.append(m.local_id)
            return self.result(p,b'same')
        self.c.r4d_ledger=True
        result=self.run_page(messages,extract,cancelled=lambda:len(calls)>=63,upgrade=False)
        self.assertEqual((result['status'],result['processed']),('CANCELLED',63))
        self.c.close();self.c=RecoveryCollector(self.path,self.rule,'wx');self.c.r4d_ledger=True
        result=self.run_page(messages,extract,upgrade=False)
        self.assertEqual(result['counts'],{'already_archived':63,'duplicate':63})
        self.assertEqual(calls,list(range(1,127)))
        self.assertEqual(self.c.db.execute('SELECT count(*) FROM blobs').fetchone(),(1,))

    def test_interrupted_observations_honor_date_scope_and_retry_cooldown(self):
        from dataclasses import replace
        from retry_schedule import RetrySchedule
        self.c.observe(self.rule,[self.m])
        with patch.object(self.a.db,'get_message_row',return_value=None) as read:
            later=replace(self.rule,start_date='2026-01-02')
            self.assertEqual(self.c.recover_messages(later,self.a,set())[1]['out_of_scope'],1)
            read.assert_not_called()
            for now,category in [(10,'source_missing'),(11,'deferred'),(3610,'source_missing')]:
                r=self.c.recover_messages(self.rule,self.a,set(),schedule=RetrySchedule(self.c,now=now))
                self.assertEqual(r[1][category],1)
            self.assertEqual(read.call_count,2)

    def test_reused_identity_does_not_replace_previous_observation(self):
        from dataclasses import replace
        self.c.observe(self.rule,[self.m])
        for change in (dict(kind='video'),dict(create_time=1),dict(sender='other')):
            with self.assertRaisesRegex(CoreError,'MESSAGE_IDENTITY_CHANGED'):
                self.c.observe(self.rule,[replace(self.m,**change)])
        self.assertEqual(self.c.recover_messages(self.rule,self.a,set())[0],(self.m,))
    def test_missing_identity(self):
        self.c.observe(self.rule,[self.m]);self.raw[1]['sort_seq']=2
        r=self.run_page([],lambda m,p:self.fail('must not extract'));self.assertEqual(r['recovery']['unresolved'],1);self.assertEqual(r['status'],'PARTIAL')
    def test_no_duplicate_on_replay(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        r=self.run_page([self.m],lambda m,p:self.fail('must not extract'),upgrade=False);self.assertEqual(r['counts'],{'already_archived':1});self.assertEqual(r['state']['files'],1)
    def test_upgrade_retains_previous(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        r=self.run_page([],lambda m,p:self.result(p,b'better','original'));self.assertEqual(r['upgrade'],{'upgraded_image':1});self.assertEqual(r['state']['files'],2);self.assertEqual(r['state']['archived_quality'],{IMAGE_QUALITIES['original']:1});self.assertEqual(self.c.db.execute('select count(*) from media_versions').fetchone()[0],2)
        self.assertEqual({p.read_bytes() for p in (self.path/'archive').rglob('*.jpg')},{b'a',b'better'})
    def test_no_lower_quality_replacement(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        self.c.save_policy(MediaPolicy('all','all'));r=self.run_page([self.m],lambda m,p:self.result(p,b'lower','thumb'));self.assertEqual(r['upgrade'],{'not_improved':1});self.assertEqual(r['state']['files'],1)
    def test_upgrade_failure_retains_old(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        def bad(m,p):return Result('pending',reason='MEDIA_NOT_AVAILABLE')
        r=self.run_page([self.m],bad);self.assertEqual(r['upgrade'],{'not_improved':1});self.assertEqual(r['state']['files'],1)
    def test_upgrade_disabled(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False);r=self.run_page([self.m],lambda m,p:self.fail('must not extract'),upgrade=False);self.assertEqual(r['upgrade'],{})
    def test_upgrade_same_bytes_no_extra_file(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        r=self.run_page([self.m],lambda m,p:self.result(p,b'a','original'))
        self.assertEqual(r['upgrade'],{'tier_evidence_updated':1});self.assertEqual(r['state']['files'],1)
    def test_reopen_recovers_pending_observation(self):
        self.c.observe(self.rule,[self.m]);self.c.close();self.c=RecoveryCollector(self.path,self.rule,'wx')
        r=self.run_page([],lambda m,p:self.result(p,b'a'),upgrade=False)
        self.assertEqual(r['recovery']['recovered_identity'],1);self.assertEqual(r['counts'],{'archived':1})
    def test_upgrade_changed_archive_blocks(self):
        self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False)
        next((self.path/'archive').rglob('*.jpg')).write_bytes(b'changed')
        r=self.run_page([self.m],lambda m,p:self.result(p,b'better','original'))
        self.assertEqual(r['counts'],{'failed':1});self.assertEqual(r['upgrade'],{'failed':1});self.assertEqual(r['state']['files'],1)
    def test_rule_isolation(self):
        other=self.store.create(dict(account='a',chat='other@chatroom',display_name='second',destination=r'C:\Archive\Other'))
        self.c.observe(self.rule,[self.m]);c=RecoveryCollector(self.path,other,'wx')
        try:
            r=execute_scan(c,other,self.a,Page((),'EMPTY_PAGE'),lambda m,p:self.fail('foreign message'))
            self.assertEqual(r['selected'],0);self.assertEqual(r['state']['files'],0)
        finally:c.close()
    def test_cross_account_rejected(self):
        m=Message('b','g@chatroom','s',1,1,'image',None)
        with self.assertRaises(CoreError):self.c.observe(self.rule,[m])
    def test_report_redacted(self):
        r=self.run_page([self.m],lambda m,p:self.result(p,b'a'),upgrade=False);s=json.dumps(r);self.assertNotIn(str(self.path),s);self.assertNotIn(self.rule.rule_id,s)
    def test_distinct_report(self):
        with patch.object(sys,'argv',['scan','--child','--root',str(self.root)]),patch.object(scan_cli,'child',side_effect=f.Blocked('TEST')):self.assertEqual(scan_cli.main(),2)
        r=f.load(self.root/'logs'/scan_cli.FILENAME);self.assertEqual(r['version'],f.VERSION);self.assertFalse(r['cursor_committed']);self.assertEqual(r['reason'],'TEST')
