"""Windows-only local history drill. Synthetic input, real temporary volumes and ledger."""
from contextlib import closing, ExitStack
from bisect import bisect_right
import sqlite3
from unittest.mock import patch
import ctypes
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace

PROJECT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(PROJECT / '.r4-product/python-deps'), str(PROJECT / 'src')]
from adapter import Adapter, Result
from collection_core import CoreError
from full_media import MediaPolicy, IMAGE_QUALITIES, image_check
from r4d_archive import local_state, validate_options
from rule_store import RuleStore
from scan_recovery import RecoveryCollector, execute_scan, verified_scan
from target_publish import publish, copy_one
from history_checkpoint import LocalHistory


def check(value, reason):
    if not value:
        raise RuntimeError(reason)


def indexed_drill(root,target):
    """Two independent synthetic shards, repeated local IDs, and an oversized tie."""
    from PIL import Image
    rule=RuleStore(root).create(dict(account='fixture',chat='large@chatroom',
        display_name='分片恢复',destination=str(target),layout=validate_options({})))
    table='Msg_'+hashlib.md5(rule.chat.encode(),usedforsecurity=False).hexdigest()
    pilot=root/'work/configured-pilot'
    rows=[]
    labels={}
    with ExitStack() as stack:
        for k in range(2):
            c=stack.enter_context(closing(sqlite3.connect(':memory:')))
            labels[c]=f's{k}'
            c.execute(f'CREATE TABLE {table}(local_id,sort_seq,local_type,create_time,server_id)')
            batch=[]
            for index in range(k,100003,2):
                lid=index//2
                seq=max(0,index-3016)
                kind=3 if index%811==0 or index in (3016,3017,100002) else 1
                batch.append((lid,seq,kind,1767225600,index))
                rows.append(dict(shard=labels[c],local_id=lid,sort_seq=seq,type='图片' if kind==3 else '文本',
                                 create_time=1767225600,sender_username='fixture'))
            c.executemany(f'INSERT INTO {table} VALUES(?,?,?,?,?)',batch)
        rows.sort(key=lambda row:-row['sort_seq'])
        expected={(r['shard'],r['local_id']) for r in rows if r['type']=='图片'}
        ordered=sorted(rows,key=lambda row:row['sort_seq'])
        def ascending(chat,since_seq,limit):
            start=bisect_right(ordered,since_seq,key=lambda row:row['sort_seq'])
            return ordered[start:start+limit]
        db=SimpleNamespace(_run_msg_query=lambda chat,read:read([(c,table) for c in labels]),
            _shard_label=labels.get,_msg_type_name={3:'图片',1:'文本'}.get,get_new_messages=ascending,
            get_messages=lambda chat,limit,offset:rows[offset:offset+limit])
        a=Adapter(rule.account,db)
        checkpoint=LocalHistory(pilot,rule)
        page,coverage=verified_scan(a,rule.chat,max_pages='all_local',indexed=True,history=checkpoint)
        snapshot=a.history_index(rule.chat)
        check(coverage['index_matched']==len(page.messages)==100003 and coverage['index_shards']==2,'INDEX')
        check([(m.shard,m.local_id) for m in page.messages]==[(r['shard'],r['local_id']) for r in rows],'IDENTITY')
    calls=[]
    def extract(m,stage):
        calls.append((m.shard,m.local_id))
        path=stage/'trial.png'
        Image.new('RGB',(8,8),(len(calls),0,0)).save(path)
        return Result('local_media_verified',IMAGE_QUALITIES['mid_png'],str(path),
                      hashlib.sha256(path.read_bytes()).hexdigest(),path.stat().st_size,original_name='trial.png')
    for stopping in (True,False):
        with closing(RecoveryCollector(pilot,rule,'fixture')) as c:
            c.r4d_ledger=True
            c.save_policy(MediaPolicy('local_high','prefer_high'))
            coverage['previously_absent']=c.absent_observations(rule,page)
            report=execute_scan(c,rule,a,page,extract,upgrade=False,cancelled=lambda:stopping and len(calls)>=63)
            if stopping:
                check(report['status']=='CANCELLED' and report['processed']==63,'STOP')
                check(checkpoint.finish(dict(status='CANCELLED',coverage=coverage,collection=report))=='HELD'
                      and not checkpoint.path.exists(),'CANCELLED_CHECKPOINT')
            else:
                check(report['counts']['already_archived']==63 and report['status']=='COMPLETE_OBSERVED','RESUME')
                check(c.db.execute('PRAGMA quick_check').fetchone()==('ok',),'DATABASE')
    check(len(calls)==len(expected) and set(calls)==expected,'EXTRACTION_REPLAY')
    # Interrupt immediately after the target is linked, before the receipt is committed.
    class Interrupted(Exception):pass
    def interrupt(*args):
        copy_one(*args)
        raise Interrupted()
    with patch('target_publish.copy_one',side_effect=interrupt):
        try:publish(root,pilot,rule,approved=True,ledger=True)
        except Interrupted:pass
        else:raise RuntimeError('CRASH_POINT')
    first,=[p for p in target.rglob('*') if p.is_file()]
    stamp=first.stat().st_mtime_ns
    pub=publish(root,pilot,rule,approved=True,ledger=True)
    check(pub['counts'].get('already_present')==1 and pub['counts'].get('published')==len(expected)-1,'INTENT_RECOVERY')
    check(first.stat().st_mtime_ns==stamp,'INTENT_REWROTE_FILE')
    replay=publish(root,pilot,rule,approved=True,ledger=True)
    check(replay['counts']=={'history_skipped':len(expected)},'REPLAY')
    with closing(sqlite3.connect(pilot/'configured.db')) as c:
        receipts=c.execute("SELECT path,digest FROM r4d_publications WHERE state='saved'").fetchall()
    check(len(receipts)==len(expected) and all(hashlib.sha256(Path(p).read_bytes()).hexdigest()==h for p,h in receipts),'DIGEST')
    result=dict(status=report['status'],collection=report,coverage=coverage,publication=pub)
    check(checkpoint.confirm(snapshot) and checkpoint.finish(result)=='SAVED','SAVE_CHECKPOINT')
    boundary=checkpoint.read()
    shards,inventory=snapshot
    lost=LocalHistory(pilot,rule)
    subset=[x for x in inventory if x[1]=='s0']
    check(lost.compare({'s0'},subset) and lost.stats['history_missing_shards']==1
          and lost.stats['history_missing']==len(inventory)-len(subset)
          and lost.finish(result)=='GAP' and lost.read()==boundary,'LOST_SHARD')
    late=LocalHistory(pilot,rule)
    extra=[(s,'s0',100010+i,1,1767225600,200010+i,'other') for i,s in enumerate((0,42,inventory[0][0]))]
    check(late.compare(shards,inventory+extra) and late.stats['history_late']==3,'LATE_INSERT')
    check(late.confirm(snapshot) and late.consistent is False and late.read()==boundary,'CHANGED_AFTER_READ')
    again=LocalHistory(pilot,rule)
    check(again.compare(*snapshot) and again.confirm(snapshot) and again.finish(result)=='UNCHANGED','REPLAY_CHECKPOINT')
    return dict(synthetic_messages=len(rows),shards=2,equal_sequence_bucket=3017,
        checkpoint_bytes=len(boundary),late_detected=late.stats['history_late'],
        missing_detected=lost.stats['history_missing'],missing_shards=lost.stats['history_missing_shards'],
        reverse_windows=coverage['reverse_windows'],index_matched=coverage['index_matched'],
        interrupted_after=63,extractions=len(calls),verified_receipts=len(receipts),
        publication_intent_recovered=True,replay_writes=0,cursor_committed=False)


def drill(root, target):
    from PIL import Image
    rule = RuleStore(root).create(dict(account='fixture', chat='history@chatroom',
        display_name='本地验收', destination=str(target), layout=validate_options({})))
    pilot = root/'work/configured-pilot'
    samples = {1, 2000, 2001, 20000, 20001, 20017}
    rows = [dict(shard='s'+str(i % 2), local_id=i, sort_seq=max(0, 17700-i), sender_username='fixture',
                 type='图片' if i in samples else '文本', create_time=1767225600) for i in range(1, 20018)]
    ascending=sorted(rows,key=lambda r:r['sort_seq'])
    db = SimpleNamespace(get_messages=lambda chat, limit, offset: rows[offset:offset+limit],
        get_new_messages=lambda chat,since_seq,limit: [r for r in ascending if r['sort_seq']>since_seq][:limit])
    adapter = Adapter(rule.account, db)
    hashes = set()
    calls = []

    def extract(m, stage):
        calls.append(m.local_id)
        path = stage/'sample.jpg'
        image = Image.new('RGB', (64, 64), ('red', 'green', 'blue', 'white','orange','black','purple')[sorted(samples).index(m.local_id)])
        exif = Image.Exif()
        if m.local_id == 20018:
            exif[36867] = '2020:03:04 05:06:07'
        image.save(path, quality=100, exif=exif)
        check(not image_check(path)[1], 'INVALID_FIXTURE')
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        hashes.add(digest)
        return Result('local_media_verified', IMAGE_QUALITIES['mid'], str(path), digest,
                      path.stat().st_size, original_name=path.name)

    for pages, expected in ((20, 2), (200, 4), ('all_local', 6), ('all_local', 6)):
        page, coverage = verified_scan(adapter, rule.chat, max_pages=pages)
        check(coverage['observed_end'] == (pages == 'all_local') and not coverage['coverage_proven'], 'COVERAGE')
        check(coverage['reverse_matched']==len(page.messages)==(len(rows) if pages=='all_local' else pages*100),'REVERSE')
        with closing(RecoveryCollector(pilot, rule, 'fixture')) as collector:
            collector.r4d_ledger = True
            collector.save_policy(MediaPolicy('local_high', 'prefer_high'))
            result = execute_scan(collector, rule, adapter, page, extract, upgrade=False)
            check(not result['cursor_committed'] and not result['state']['items'].get('pending'), 'STATE')
        publication = publish(root, pilot, rule, approved=True, ledger=True)
        print(json.dumps(dict(pages=pages, reverse_matched=coverage['reverse_matched'], collected=result['counts'], errors=result['error_types'],
                              pending=result['pending_reasons'], published=publication['counts'],
                              reasons=publication.get('reasons'), attempts=len(calls), unique=len(hashes))))
        files = list(target.rglob('*.jpg'))
        check(len(files) == len(hashes) == expected == len(calls), 'DUPLICATE_OR_MISSING')
        check(hashes == {hashlib.sha256(p.read_bytes()).hexdigest() for p in files}, 'BYTES')

    first, second = files[:2]
    raw = first.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    import _winapi
    handle = _winapi.CreateFile(str(first), 0x80000000, 0, 0, 3, 0, 0)
    try:
        check(local_state(target, first, digest, len(raw)) == 'unavailable', 'LOCK_NOT_DETECTED')
    finally:
        _winapi.CloseHandle(handle)
    check(local_state(target, first, digest, len(raw)) == 'present', 'LOCK_RECOVERY')
    try:
        copy_one(first, second, digest, len(raw))
    except CoreError:
        pass
    else:
        raise RuntimeError('COLLISION_ACCEPTED')
    check(hashlib.sha256(second.read_bytes()).hexdigest() in hashes - {digest}, 'OVERWRITE')
    first.unlink()  # Only the file created in this drill's private temporary directory.
    replay = publish(root, pilot, rule, approved=True, ledger=True)
    check(not first.exists() and replay['counts']['history_skipped'] == 6, 'DELETION_NOT_PRESERVED')
    # Simulate manual filing, a new arrival, then a second click after a restart.
    moved = target / 'manually-filed.bin'
    second_hash = hashlib.sha256(second.read_bytes()).hexdigest()
    second.rename(moved)
    samples.add(20018)
    new_message = dict(rows[0], local_id=20018, sort_seq=20018, create_time=1780000000)
    rows.insert(0, new_message)
    ascending.append(new_message)
    for expected_new in (1, 0):
        page, _ = verified_scan(adapter, rule.chat, max_pages=20)
        with closing(RecoveryCollector(pilot, rule, 'fixture')) as collector:
            collector.r4d_ledger = True
            collector.save_policy(MediaPolicy('local_high', 'prefer_high'))
            result = execute_scan(collector, rule, adapter, page, extract, upgrade=False)
            check(result['counts'].get('archived', 0) == expected_new and len(calls) == 7, 'REEXTRACTION')
        counts = publish(root, pilot, rule, approved=True, ledger=True)['counts']
        check(counts.get('published', 0) == expected_new and counts['history_skipped'] == 7-expected_new, 'APPEND')
        check(not first.exists() and not second.exists() and hashlib.sha256(moved.read_bytes()).hexdigest() == second_hash, 'USER_CHANGES')
        check(len(list(target.rglob('*.jpg'))) == 5 and len(list(target.rglob('20200304_050607.jpg'))) == 1, 'CAPTURE_NAME')
    return dict(synthetic_messages=len(rows), initial=2, after_history=4, after_all_local=6, extractions=len(calls),
                moved_preserved=True, appended=1, replay_writes=0, capture_name=True,
                cross_volume=root.drive != target.drive, hash_match=True, lock_recovery=True,
                collision_rejected=True, deletion_preserved=True, production_gate='BLOCKED')


if __name__ == '__main__':
    if sys.platform != 'win32':
        sys.exit('Windows required')
    for parent in (PROJECT, Path(tempfile.gettempdir())):
        check(ctypes.windll.kernel32.GetDriveTypeW(parent.anchor) == 3, 'LOCAL_VOLUME_REQUIRED')
    with tempfile.TemporaryDirectory(prefix='wmf-ledger-') as base, tempfile.TemporaryDirectory(
            prefix='wmf-local-output-', dir=PROJECT) as output:
        report = drill(Path(base)/'runtime', Path(output))
    print(json.dumps(report))
    with tempfile.TemporaryDirectory(prefix='wmf-large-history-') as base, tempfile.TemporaryDirectory(
            prefix='wmf-large-output-',dir=PROJECT) as target:
        print(json.dumps(indexed_drill(Path(base)/'runtime',Path(target))))
