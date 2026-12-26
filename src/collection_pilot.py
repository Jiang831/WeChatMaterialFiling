"""Bounded, authorized group pilot. Only attachments with message MD5+size are published.
No production directory, GUI automation, image/video promotion or cursor commit.
"""
from collections import Counter
from collections.abc import Mapping
from datetime import timezone, timedelta, datetime
from pathlib import Path
import sqlite3, hashlib, re, tempfile, uuid, threading, json, os
from adapter import AdapterError, Result, Message
from adapter.core import call
from collection_core import _ArchiveCollector, Rule, CoreError, digest
from collection_plan import plan
from rule_store import GroupRule

REASONS={'IMAGE_KEY_UNAVAILABLE','IMAGE_READ_TIMEOUT','IMAGE_ORIGINAL_UNCONFIRMED','VIDEO_HIGH_QUALITY_UNCONFIRMED','SOURCE_MISSING','SOURCE_IDENTITY_MISMATCH','ATTACHMENT_TYPE_UNCONFIRMED','ATTACHMENT_METADATA_MISSING','MEDIA_NOT_AVAILABLE','UNSAFE_ARTIFACT_PATH','MESSAGE_METADATA_MISMATCH','UPSTREAM_WARNING','UPSTREAM_CALL_FAILED','ARTIFACT_IO_FAILED','ITEM_EXECUTION_FAILED','QUALITY_POLICY'}

def pending(reason): return Result('pending',retryable=True,reason=reason)

def attachment(adapter,m,stage,*,observed_row=None,observed_info=None):
    if m.kind=='image': return pending('IMAGE_ORIGINAL_UNCONFIRMED')
    if m.kind=='video': return pending('VIDEO_HIGH_QUALITY_UNCONFIRMED')
    if m.kind not in ('file','file_candidate') or m.account!=adapter.account: raise CoreError('RULE_IDENTITY_MISMATCH')
    try:
        row=observed_row if observed_row is not None else call(adapter.db.get_message_row,m.chat,m.local_id,shard=m.shard)
        if row is None: return pending('SOURCE_MISSING')
        if not isinstance(row,Mapping) or (row.get('shard'),row.get('local_id'),row.get('sort_seq'))!=(m.shard,m.local_id,m.sort_seq): return pending('SOURCE_IDENTITY_MISMATCH')
        if row.get('local_type') not in (49,(6<<32)|49): return pending('ATTACHMENT_TYPE_UNCONFIRMED')
        info=observed_info if observed_info is not None else call(adapter.media._file_info,row)
        if not isinstance(info,(tuple,list)) or len(info)!=3: return pending('ATTACHMENT_METADATA_MISSING')
        name,size,md5=info
        if not isinstance(name,str) or not name or type(size) is not int or size<=0 or not isinstance(md5,str) or not re.fullmatch('[0-9a-fA-F]{32}',md5): return pending('ATTACHMENT_METADATA_MISSING')
        if not stage.is_dir() or stage.is_symlink() or any(stage.iterdir()): raise CoreError('FRESH_STAGING_REQUIRED')
        path=call(adapter.media.download_file,m.chat,m.local_id,save_dir=str(stage),shard=m.shard)
        if path is None: return pending('MEDIA_NOT_AVAILABLE')
        p=Path(path); resolved=p.resolve(); base=stage.resolve()
        if not p.is_absolute() or not resolved.is_relative_to(base) or not p.is_file() or any(x.is_symlink() or (hasattr(x,'is_junction') and x.is_junction()) for x in (p,*p.parents) if x.is_relative_to(stage)): return pending('UNSAFE_ARTIFACT_PATH')
        h=hashlib.sha256(); d=hashlib.md5(usedforsecurity=False); n=0
        with resolved.open('rb') as stream:
            while chunk:=stream.read(1024*1024): h.update(chunk);d.update(chunk);n+=len(chunk)
        if n!=size or d.hexdigest()!=md5.lower(): return pending('MESSAGE_METADATA_MISMATCH')
        return Result('message_metadata_verified','attachment_message_md5_size',str(resolved),h.hexdigest(),n,original_name=name)
    except AdapterError as e: return pending(str(e) if str(e) in REASONS else 'UPSTREAM_CALL_FAILED')
    except (OSError,ValueError,TypeError): return pending('ARTIFACT_IO_FAILED')

class PilotCollector(_ArchiveCollector):
    marker_name='.wmf-collection-pilot'
    marker_value='authorized-bounded-attachments-v1'
    db_name='pilot.db'
    def __init__(self,root):
        super().__init__(root)
        # Let short-lived readers finish without replaying a media extraction.
        self.db.execute('PRAGMA busy_timeout=30000')
        self.db.execute('CREATE TABLE IF NOT EXISTS pilot_runs(id TEXT PRIMARY KEY, rule_id TEXT, started TEXT, finished TEXT, status TEXT, summary TEXT)');self.db.commit()
    def _accepted(self,result): return isinstance(result,Result) and result.status=='message_metadata_verified'
    def _quality_allowed(self,r,kind,result): return kind=='file' and result.quality=='attachment_message_md5_size'
    def _pending_reason(self,result): return result.reason if isinstance(result,Result) and result.reason in REASONS else 'QUALITY_POLICY'
    def rule_summary(self,r):
        return {'items':dict(self.db.execute('SELECT state,count(*) FROM items WHERE rule_id=? GROUP BY state',(r.rule_id,))), 'pending_reasons':dict(self.db.execute('SELECT reason,count(*) FROM items WHERE rule_id=? AND state=\'pending\' GROUP BY reason',(r.rule_id,))), 'files':self.db.execute('SELECT count(*) FROM blobs WHERE rule_id=?',(r.rule_id,)).fetchone()[0]}

def make_rule(account,chat,display,destination):
    # Fixed pilot rule identity for repeat runs; never modifies user's group rules.
    key=hashlib.sha256(json.dumps([account,chat],ensure_ascii=False).encode()).hexdigest()[:32]
    return GroupRule('pilot-'+key,account,chat,display,destination)

def execute(collector,rule,page,extract,*,cancel=None,progress=None,item_progress=None):
    if not isinstance(collector,PilotCollector): raise CoreError('PILOT_COLLECTOR_REQUIRED')
    selected,planned=plan(rule,page,zone=timezone(timedelta(hours=8)))
    if len(page.messages)>60: raise CoreError('PILOT_PAGE_LIMIT')
    r=Rule(rule.rule_id,rule.account,rule.chat,rule.enabled,rule.kinds,rule.image_policy,rule.by_sender)
    cancel=cancel or threading.Event(); counts=Counter(); reasons=Counter(); errors=Counter(); run=uuid.uuid4().hex
    now=lambda:datetime.now(timezone.utc).isoformat()
    with collector.db:
        collector._rule(r)
        collector.db.execute('INSERT INTO pilot_runs VALUES(?,?,?,NULL,\'running\',NULL)',(run,r.rule_id,now()))
    try:
        interrupted=False
        try:
            for m in selected:
                if cancel.is_set(): interrupted=True; break
                if item_progress:item_progress('item',m,sum(counts.values())+1,len(selected))
                try:
                    if collector.already_archived(r,m): state='already_archived'
                    else:
                        with tempfile.TemporaryDirectory(prefix='item-',dir=collector.root/'staging') as t:
                            try: result=extract(m,Path(t))
                            except (AdapterError,OSError,CoreError): result=pending('ITEM_EXECUTION_FAILED')
                            if item_progress:item_progress('verify',m,sum(counts.values())+1,len(selected))
                            state=collector.process(r,m,result)
                            if state=='pending': reasons[collector._pending_reason(result)]+=1
                    counts[state]+=1
                except (OSError,CoreError) as e:
                    counts['failed']+=1;errors[type(e).__name__]+=1
                if progress: progress(sum(counts.values()),len(selected),dict(counts))
        except KeyboardInterrupt: interrupted=True
        status='CANCELLED' if interrupted else 'PARTIAL' if counts['pending'] or counts['failed'] or planned['counts'].get('date_unknown') else 'COMPLETED_BOUNDED'
        report={'status':status,'task_id':run,'plan':planned,'counts':dict(counts),'pending_reasons':dict(reasons),'error_types':dict(errors),'processed':sum(counts.values()),'selected':len(selected),'state':collector.rule_summary(r),'cursor_committed':False,'production_enabled':False}
        with collector.db: collector.db.execute('UPDATE pilot_runs SET finished=?,status=?,summary=? WHERE id=?',(now(),status,json.dumps(report),run))
        return report
    except Exception as exc:
        # Record the failure separately from the item transaction. Never retry extraction here.
        failure={'status':'ERROR','task_id':run,'processed':sum(counts.values()),'selected':len(selected),
                 'counts':dict(counts),'error_types':{type(exc).__name__:1},'cursor_committed':False,
                 'production_enabled':False}
        if isinstance(exc,sqlite3.Error):
            failure['sqlite_errorcode']=getattr(exc,'sqlite_errorcode',None)
        try:
            if collector.db.in_transaction: collector.db.rollback()
            with collector.db:
                collector.db.execute("UPDATE pilot_runs SET finished=?,status='ERROR',summary=? WHERE id=? AND status='running'",
                                     (now(),json.dumps(failure),run))
        except sqlite3.Error:
            # An unavailable database must not hide the original exception.
            pass
        raise
