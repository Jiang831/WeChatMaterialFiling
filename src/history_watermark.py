"""Full-history receipt verification and transactional cursor protocol.

The product uses the receipt verifier. No live source currently supplies an
independent inventory. No production command initializes or commits a cursor.
"""
from dataclasses import asdict, dataclass
import hashlib
import json
import re

from adapter import Message, Page
from collection_core import CoreError
from collection_plan import plan
from configured_pilot import rule_fingerprint
from full_media import (FORWARDED_FILE, FORWARDED_GROUP, FORWARD_LOCAL_IMAGE, FORWARD_LOCAL_VIDEO, FORWARD_LOCAL_FILE,
                        MediaPolicy, effective_policy, media_allowed, IMAGE_EXACT, IMAGE_QUALITIES, VIDEO_HD, VIDEO_RAW)
from history_checkpoint import decode, fingerprint, token
from r4d_archive import ZONE


def require(condition, reason='HISTORY_RECEIPT_UNVERIFIED'):
    if not condition:
        raise CoreError(reason)


def check_cancelled(cancelled):
    if cancelled and cancelled():
        raise CoreError('SCAN_CANCELLED')


def audit_receipts(db, rule, page, policy, cancelled=None):
    """Check each eligible identity and version, never infer coverage from aggregate counts.

    The caller holds one SQLite read or write transaction. Saved means a successful
    publication receipt, irrespective of subsequent user deletion or relocation.
    """
    require(db.in_transaction)
    selected, details = plan(rule, page, zone=ZONE)
    require(not details['counts'].get('date_unknown'))
    scope = (rule.rule_id, rule.account, rule.chat)
    binding = db.execute('SELECT fingerprint FROM rule_bindings WHERE id=?', scope[:1]).fetchone()
    require(binding == (rule_fingerprint(rule),))
    stored = db.execute('SELECT image,video FROM pilot_media_policy WHERE rule_id=?', scope[:1]).fetchone()
    require(policy == effective_policy(rule, MediaPolicy(*stored).validate() if stored else None))
    require(not db.execute("SELECT 1 FROM items WHERE rule_id=? AND state='pending' LIMIT 1",scope[:1]).fetchone())
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    has_ledger = {'blobs','r4d_publications','r4d_source_versions'} <= tables
    selected_keys = {(m.shard,m.local_id):m for m in selected}
    entries = {}
    for row in db.execute("""SELECT shard,local_id,seq,state,reason,digest,quality FROM items
                 WHERE rule_id=? AND account=? AND chat=?""",scope):
        if row[:2] in selected_keys:
            entries[row[:2]]=row[2:]
    require(len(entries)==len(selected_keys))
    evidence = []
    for i, (key,m) in enumerate(selected_keys.items()):
        if i % 128 == 0:check_cancelled(cancelled)
        seq,state,reason,digest,quality=entries[key]
        require(seq==m.sort_seq)
        file_kind=m.kind in ('file','file_candidate')
        if state=='excluded':
            require(file_kind and reason=='NONFILE_APP_MESSAGE' and not digest and not quality)
            evidence.append(token((key,seq,state,reason)))
            continue
        require(has_ledger)
        if state=='linked':
            require(file_kind and quality==FORWARDED_GROUP and digest is None)
        else:
            require(state=='archived' and digest and (
                quality in ('attachment_message_md5_size',FORWARDED_FILE) if file_kind
                else media_allowed(quality,m.kind,policy,rule.kinds)))
        versions = db.execute("""SELECT v.digest,v.body,b.size,p.size,p.state
            FROM r4d_source_versions v
            LEFT JOIN blobs b ON b.rule_id=v.rule_id AND b.digest=v.digest
            LEFT JOIN r4d_publications p ON p.rule_id=v.rule_id AND p.digest=v.digest
            WHERE v.rule_id=? AND v.account=? AND v.chat=? AND v.shard=? AND v.local_id=?
            AND v.quality=? AND (? IS NULL OR v.digest=?)""", (*scope,*key,quality,digest,digest)).fetchall()
        require(versions)
        positions=set()
        count=None
        for h,body,size,published,state_saved in versions:
            require(state_saved=='saved' and type(size) is int and size>0 and size==published
                    and isinstance(h,str) and re.fullmatch('[a-f0-9]{64}',h))
            source=json.loads(body)
            require(isinstance(source,dict) and source.get('size')==size and source.get('sort_seq')==seq
                    and tuple(source.get(k) for k in ('account','chat','shard','local_id'))==m.key
                    and source.get('create_time')==m.create_time)
            if state=='linked':
                n=source.get('forward_count')
                links=source.get('forward_entries')
                require(type(n) is int and 0<n<=64 and (count is None or n==count)
                        and isinstance(links,list) and links)
                count=n
                for link in links:
                    require(isinstance(link,dict))
                    pos=link.get('position')
                    require(isinstance(pos,list) and pos and all(type(p) is int and p>0 for p in pos)
                            and tuple(pos) not in positions)
                    positions.add(tuple(pos))
                    original=entries.get((link.get('shard'),link.get('local_id')))
                    kind=link.get('source_kind','file')
                    target=selected_keys.get((link.get('shard'),link.get('local_id')))
                    allowed={'file':('attachment_message_md5_size',),
                             'image':(IMAGE_EXACT,IMAGE_QUALITIES['original']),'video':(VIDEO_HD,VIDEO_RAW)}
                    if link.get('local_record') is True:
                        q=source.get('media_quality')
                        local_map={'image':FORWARD_LOCAL_IMAGE,'video':FORWARD_LOCAL_VIDEO,'file':FORWARD_LOCAL_FILE}
                        require(kind in local_map and source.get('media_kind')==kind
                                and source.get('provenance')=='forward_local_record'
                                and q==local_map[kind]
                                and (('file' in rule.kinds) if kind=='file' else media_allowed(q,kind,policy,rule.kinds))
                                and re.fullmatch('[0-9a-f]{32}',str(link.get('md5')))
                                and type(link.get('size')) is int and link['size']>0)
                        continue
                    if link.get('peer') is True:
                        q=source.get('media_quality')
                        require(kind in ('image','video') and source.get('media_kind')==kind
                                and source.get('provenance')=='forward_reference'
                                and q in allowed[kind] and media_allowed(q,kind,policy,rule.kinds)
                                and re.fullmatch('[1-9][0-9]*',str(link.get('server_id')))
                                and re.fullmatch('[0-9a-f]{32}',str(link.get('md5')))
                                and type(link.get('sent')) is int and 0<link['sent']<=m.create_time)
                        continue
                    require(original and original[0]==link.get('seq') and original[1]=='archived'
                            and original[3]==h and original[4] in allowed.get(kind,())
                            and kind==('file' if target.kind=='file_candidate' else target.kind))
            evidence.append(token((key,seq,state,quality,h,size)))
        if state=='linked':require(len(positions)==count)
    check_cancelled(cancelled)
    return len(selected),hashlib.sha256(b''.join(sorted(evidence))).digest()


@dataclass(frozen=True)
class SourceSnapshot:
    """Trusted provider input. Never reconstruct this from a worker report or its observed page."""
    scope: bytes
    source_revision: int
    shards: frozenset
    rows: tuple


def snapshot_bytes(history,snapshot,cancelled):
    require(isinstance(snapshot,SourceSnapshot) and snapshot.scope==history.scope
            and type(snapshot.source_revision) is int and 0<=snapshot.source_revision<2**63
            and isinstance(snapshot.shards,frozenset) and isinstance(snapshot.rows,tuple),
            'HISTORY_INDEPENDENT_SNAPSHOT_REQUIRED')
    check_cancelled(cancelled)
    raw=fingerprint(snapshot.scope,snapshot.shards,snapshot.rows,cancelled)
    require(raw is not None and raw==history.candidate,'HISTORY_SNAPSHOT_MISMATCH')
    return raw


@dataclass(frozen=True)
class HistoryDelta:
    generation: int
    new_rows: tuple
    late_count: int
    policy_changed: bool


def compare_snapshot(db,rule,policy,snapshot,cancelled=None):
    """Find additions from a complete independent inventory, including ties and backfills.

    A delta is not permission to bypass receipt checks, retries or quality review.
    Read the cursor and its last receipt under the same transaction.
    """
    scope=token((rule.rule_id,rule.account,rule.chat))
    require(db.in_transaction and isinstance(snapshot,SourceSnapshot) and snapshot.scope==scope
            and type(snapshot.source_revision) is int and 0<=snapshot.source_revision<2**63
            and isinstance(snapshot.shards,frozenset) and snapshot.shards and isinstance(snapshot.rows,tuple),
            'HISTORY_INDEPENDENT_SNAPSHOT_REQUIRED')
    old=db.execute('SELECT generation,revision,upper_seq,inventory,policy_id,proof FROM history_watermarks WHERE scope=?',
                   (scope,)).fetchone()
    latest=db.execute('SELECT generation,proof FROM history_commits WHERE scope=? ORDER BY generation DESC LIMIT 1',
                      (scope,)).fetchone()
    require(latest==((old[0],old[5]) if old else None),'HISTORY_COMMIT_MISMATCH')
    if old:
        generation,revision,upper,inventory,old_policy,_=old
        high,shards,prior=decode(inventory,scope)
        labels={hashlib.sha256(scope+token(s)).digest() for s in snapshot.shards}
        require(upper==high and revision<=snapshot.source_revision and shards<=labels,'HISTORY_SNAPSHOT_REGRESSION')
        changed=old_policy!=token((asdict(rule),asdict(policy)))
    else:
        generation,high,prior,changed=0,-1,set(),True
    additions=[]
    identities=set()
    late=0
    for i,row in enumerate(snapshot.rows):
        if i%512==0:check_cancelled(cancelled)
        require(len(row)==7 and type(row[0]) is int and 0<=row[0]<2**63 and row[1] in snapshot.shards
                and type(row[2]) is int and row[2]>=0 and row[1:3] not in identities,'SCAN_INDEX_INVALID')
        identities.add(row[1:3])
        key=hashlib.sha256(scope+token(row)).digest()
        if key in prior:
            prior.remove(key)
        else:
            additions.append(row)
            late+=int(row[0]<=high)
    require(not prior and (not old or snapshot.source_revision>revision or not additions and shards==labels),
            'HISTORY_SNAPSHOT_REGRESSION')
    return HistoryDelta(generation,tuple(additions),late,changed)


def commit_watermark(db, rule, policy, history, result, snapshot, *, run_id, expected_generation, cancelled=None):
    """Commit one verified revision and its replay receipt in the same transaction.

    Requires an already provisioned ledger and independent source snapshot.
    The sequence upper bound is informational. Never use it as an exclusive
    pagination predicate: older and tied inserts are compared by identity.
    """
    require(not db.in_transaction and getattr(db,'autocommit',None) is not True
            and type(expected_generation) is int and expected_generation>=0
            and isinstance(run_id,str) and re.fullmatch('[0-9a-f]{32}',run_id),'HISTORY_TRANSACTION_INVALID')
    require(rule.enabled and not rule.deleted and history.scope==token((rule.rule_id,rule.account,rule.chat)) and history.remember
            and history.readiness(result,cancelled)=='READY','HISTORY_NOT_READY')
    raw=snapshot_bytes(history,snapshot,cancelled)
    scope=history.scope
    revision=snapshot.source_revision
    policy_id=token((asdict(rule),asdict(policy)))
    request=token((scope.hex(),expected_generation,revision,raw[-32:].hex(),policy_id.hex()))
    page=Page(tuple(Message(rule.account,rule.chat,s,lid,seq,kind,None,created)
                    for seq,s,lid,_,created,_,kind in snapshot.rows),'SHORT_PAGE')
    with db:
        db.execute('BEGIN IMMEDIATE')
        check_cancelled(cancelled)
        replay=db.execute('SELECT request,generation FROM history_commits WHERE run_id=?',(run_id,)).fetchone()
        if replay:
            require(replay[0]==request,'HISTORY_RUN_CONFLICT')
            return replay[1]
        delta=compare_snapshot(db,rule,policy,snapshot,cancelled)
        require(delta.generation==expected_generation,'HISTORY_STALE_GENERATION')
        require(history.read(history.seen_path)==history.seen and history.read()==history.before,
                'HISTORY_STALE_GENERATION')
        upper=max((r[0] for r in snapshot.rows),default=-1)
        count,proof=audit_receipts(db,rule,page,policy,cancelled)
        require(result['collection']['selected']==count,'HISTORY_RECEIPT_UNVERIFIED')
        generation=expected_generation+1
        db.execute("""INSERT INTO history_watermarks(scope,generation,revision,upper_seq,inventory,policy_id,proof)
                      VALUES(?,?,?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET
                      generation=excluded.generation,revision=excluded.revision,upper_seq=excluded.upper_seq,
                      inventory=excluded.inventory,policy_id=excluded.policy_id,proof=excluded.proof""",
                   (scope,generation,revision,upper,raw,policy_id,proof))
        db.execute('INSERT INTO history_commits(run_id,scope,request,generation,proof) VALUES(?,?,?,?,?)',
                   (run_id,scope,request,generation,proof))
        check_cancelled(cancelled)
    return generation
