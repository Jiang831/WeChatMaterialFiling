"""Explicit local imports. A filename never establishes a message identity."""
from contextlib import closing
from datetime import datetime
from pathlib import Path
import hashlib
import json
import shutil
import sqlite3
import tempfile

from adapter import Message, Page, Result
from collection_core import CoreError, Rule, digest
from collection_plan import plan
from configured_pilot import rule_fingerprint, ZONE
from full_media import image_check, video_check, media_allowed
from scan_recovery import RecoveryCollector
from target_publish import checked, overlap, publish, MARKER, MARKER_VALUE


def require(ok, code):
    if not ok:
        raise CoreError(code)


def token(rule, message):
    identity = [rule.rule_id, rule.revision, *message.key, message.sort_seq,
                message.create_time, message.kind, message.sender]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()


def queue(db, rule):
    query = """SELECT o.body,i.shard,i.local_id,i.seq,i.reason,i.state,i.digest,i.quality
        FROM items i JOIN observed_messages o USING(rule_id,account,chat,shard,local_id)
        WHERE i.rule_id=? AND i.account=? AND i.chat=? AND
        (i.state='pending' OR (i.state='archived' AND i.quality IN ('manual_image','manual_video')))
        ORDER BY json_extract(o.body,'$.create_time') DESC,i.seq DESC,i.shard,i.local_id"""
    from r4d_archive import publication
    for body, shard, lid, seq, reason, state, h, quality in db.execute(query,(rule.rule_id,rule.account,rule.chat)):
        m = Message(**json.loads(body))
        require((m.shard,m.local_id,m.sort_seq)==(shard,lid,seq),'MESSAGE_IDENTITY_CHANGED')
        if not plan(rule,Page((m,),'OBSERVED'),zone=ZONE)[0]:
            continue
        pub = publication(db,rule.rule_id,h) if h else None
        sent = datetime.fromtimestamp(m.create_time,ZONE).isoformat() if m.create_time else ''
        yield m,dict(token=token(rule,m), kind=m.kind, sender=m.sender or '', sent=sent,
                     number=str(lid), seq=str(seq), reason=reason or '', quality=quality or '',
                     state='pending' if state=='pending' else 'saved' if pub and pub[3]=='saved' else 'unpublished',
                     path=pub[0] if pub and pub[3]=='saved' else '', digest=h)


def mark_expired_videos(pilot,rule,tokens):
    '''Record explicit WeChat notices under the caller's collection lock.'''
    from full_media import VIDEO_EXPIRED
    require(rule.enabled and not rule.deleted and tokens,'RULE_DISABLED')
    require(checked(pilot/MARKER).read_text()==MARKER_VALUE,'PILOT_OWNERSHIP_MISMATCH')
    with closing(sqlite3.connect(checked(pilot/'configured.db').as_uri()+'?mode=rw',uri=True)) as con,con:
        con.execute('BEGIN IMMEDIATE')
        binding=con.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
        require(binding and binding[0]==rule_fingerprint(rule) and binding[1],'RULE_REVISION_CONFLICT')
        found={r['token']:(m,r) for m,r in queue(con,rule) if r['token'] in tokens}
        require(set(found)==set(tokens),'MESSAGE_IDENTITY_CHANGED')
        for m,r in found.values():
            require(m.kind=='video' and r['state']=='pending' and not r['digest'] and r['reason']!='PUBLISH_INTENT','MESSAGE_IDENTITY_CHANGED')
            if r['reason']==VIDEO_EXPIRED:continue
            changed=con.execute('''UPDATE items SET reason=? WHERE rule_id=? AND account=? AND chat=? AND shard=?
                AND local_id=? AND seq=? AND state='pending' AND reason=? AND digest IS NULL''',
                (VIDEO_EXPIRED,rule.rule_id,*m.key,m.sort_seq,r['reason']))
            require(changed.rowcount==1,'MESSAGE_IDENTITY_CHANGED')


def set_video_handled(pilot,rule,q):
    """Only a user-confirmed, message-specific disposition. No publication or cursor change."""
    from full_media import VIDEO_EXPIRED, RAW_EXPIRED
    require(q.get('approved') is True and type(q.get('handled')) is bool,'NEED_APPROVAL')
    require(rule.enabled and not rule.deleted and q.get('account')==rule.account
            and q.get('revision')==rule.revision and q.get('rule_id')==rule.rule_id,'RULE_REVISION_CONFLICT')
    items=q.get('items',[q])
    require(isinstance(items,list) and 1<=len(items)<=100,'INVALID_REQUEST')
    require(checked(pilot/MARKER).read_text()==MARKER_VALUE,'PILOT_OWNERSHIP_MISMATCH')
    uri=checked(pilot/'configured.db').as_uri()
    target,previous=('handled','pending') if q['handled'] else ('pending','handled')
    with closing(sqlite3.connect(uri+'?mode=rw',uri=True)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        binding=db.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
        require(binding and binding[0]==rule_fingerprint(rule) and binding[1],'RULE_REVISION_CONFLICT')
        changes=[]
        seen=set()
        for item in items:
            require(isinstance(item,dict) and all(isinstance(item.get(k),str) for k in ('shard','local_id','seq')),
                    'INVALID_REQUEST')
            require(item.get('reason') in (VIDEO_EXPIRED,RAW_EXPIRED),'PENDING_STATE_CHANGED')
            key=(rule.rule_id,rule.account,rule.chat,item['shard'],item['local_id'],item['seq'])
            require(key not in seen,'INVALID_REQUEST')
            seen.add(key)
            row=db.execute("""SELECT i.state,o.body FROM items i JOIN observed_messages o
                USING(rule_id,account,chat,shard,local_id)
                WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.shard=? AND i.local_id=? AND i.seq=?
                AND i.reason=? AND i.digest IS NULL""",(*key,item['reason'])).fetchone()
            require(row and row[0] in (target,previous),'PENDING_STATE_CHANGED')
            msg=Message(**json.loads(row[1]))
            require(msg.kind=='video' and (msg.account,msg.chat,msg.shard,str(msg.local_id),str(msg.sort_seq))==key[1:],
                    'PENDING_STATE_CHANGED')
            if row[0]==previous:
                changes.append((target,*key,previous,item['reason']))
        if not changes:return {'state':target,'changed':False,'count':0}
        # A separate reader snapshots the committed database while the writer reserves the next change.
        try:
            with tempfile.NamedTemporaryFile(dir=pilot.parent,prefix='pre-pending-',suffix='.sqlite3',delete=False) as file:
                backup=file.name
            with closing(sqlite3.connect(uri+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(backup)) as dst:
                src.backup(dst)
                require(dst.execute('PRAGMA quick_check').fetchall()==[('ok',)],'PENDING_BACKUP_FAILED')
        except (OSError,sqlite3.Error) as exc:
            raise CoreError('PENDING_BACKUP_FAILED') from exc
        changed=db.executemany("""UPDATE items SET state=? WHERE rule_id=? AND account=? AND chat=? AND shard=?
            AND local_id=? AND seq=? AND state=? AND reason=? AND digest IS NULL""",changes)
        require(changed.rowcount==len(changes),'PENDING_STATE_CHANGED')
        return {'state':target,'changed':True,'count':len(changes)}


def intake(root,pilot,rule,q):
    require(rule.enabled and not rule.deleted,'RULE_DISABLED')
    db=checked(pilot/'configured.db')
    if not db.is_file() and q['command']=='manual_list':
        return []
    require(checked(pilot/MARKER).read_text()==MARKER_VALUE,'PILOT_OWNERSHIP_MISMATCH')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as con:
        binding=con.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
        if not binding and q['command']=='manual_list':
            return []
        require(binding and binding[0]==rule_fingerprint(rule) and binding[1],'RULE_REVISION_CONFLICT')
        if q['command']=='manual_list':
            return [row for m,row in queue(con,rule)]
        pair=next(((m,row) for m,row in queue(con,rule) if row['token']==q.get('token')),None)
        require(pair,'MESSAGE_IDENTITY_CHANGED')
        m,row=pair
    require(q['command'] in ('manual_preview','manual_apply'),'INVALID_REQUEST')
    apply=q['command']=='manual_apply'
    if apply:
        require(q.get('approved') is True,'NEED_APPROVAL')
    if row['state']=='saved':
        return row
    if row['state']=='unpublished':
        require(apply and q.get('sha256')==row['digest'],'NEED_APPROVAL')
        h=row['digest']
    else:
        require(m.kind in ('image','video') and row['reason']!='PUBLISH_INTENT','MANUAL_MEDIA_ONLY')
        src=checked(Path(q['path']))
        require(src.is_file() and not overlap(src,root),'INVALID_MANUAL_FILE')
        require(0<src.stat().st_size<=(128*1024**2 if m.kind=='image' else 2*1024**3),'MEDIA_SIZE_LIMIT')
        with tempfile.TemporaryDirectory(dir=checked(pilot/'staging'),prefix='manual-') as folder:
            staged=Path(folder)/'selected'
            shutil.copyfile(src,staged)
            if m.kind=='image':
                ext,error=image_check(staged)
            else:
                _,error=video_check(staged,shutil.which('ffmpeg'),shutil.which('ffprobe'))
                ext='.mp4'
            if error:raise CoreError(error)
            staged=staged.rename(staged.with_suffix(ext))
            h=digest(staged)
            quality='manual_'+m.kind
            size=staged.stat().st_size
            with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as con:
                matches=con.execute('SELECT count(*) FROM items WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone()[0]
            if not apply:
                return dict(sha256=h,size=size,extension=ext,duplicates=matches)
            require(q.get('sha256')==h,'MANUAL_FILE_CHANGED')
            collector=RecoveryCollector(pilot,rule,binding[1])
            try:
                collector.r4d_ledger=True
                collector.configure_storage(root)
                require(media_allowed(quality,m.kind,collector.policy,rule.kinds),'QUALITY_POLICY')
                key=Rule(rule.rule_id,rule.account,rule.chat,rule.enabled,rule.kinds,rule.image_policy,rule.by_sender)
                label=('图片' if m.kind=='image' else '视频')+'_'+str(m.local_id)+ext
                result=Result('local_media_verified',quality,str(staged),h,size,original_name=label)
                require(collector.process(key,m,result) in ('archived','duplicate','recovered'),'MANUAL_IMPORT_FAILED')
            finally:
                collector.close()
    publish(root,pilot,rule,approved=True,ledger=True,only_digest=h)
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as con:
        return next(item for _,item in queue(con,rule) if item['token']==row['token'])


def backup_intake(root,pilot,rule,q):
    """Rebuild a single group's plan under the service write lock on apply."""
    from pathlib import PureWindowsPath
    old=checked(Path(q['database']))
    base=checked(Path(q['folder']))
    require(old.name=='configured.db' and old.is_file() and base.is_dir()
            and not overlap(old,root) and not overlap(base,root),'INVALID_MANUAL_FILE')
    db=checked(pilot/'configured.db')
    jobs=[]
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as current, \
         closing(sqlite3.connect(old.as_uri()+'?mode=ro',uri=True)) as prior:
        prior.execute('PRAGMA trusted_schema=OFF')
        for m,row in queue(current,rule):
            if row['state']!='pending' or m.kind not in ('image','video'):continue
            hits=prior.execute("""SELECT o.body,p.path,p.digest,p.size FROM items i
                JOIN observed_messages o USING(rule_id,account,chat,shard,local_id)
                JOIN r4d_publications p ON p.rule_id=i.rule_id AND p.digest=i.digest
                WHERE i.account=? AND i.chat=? AND i.shard=? AND i.local_id=? AND i.seq=?
                AND i.state='archived' AND p.state='saved' LIMIT 2""",
                (m.account,m.chat,m.shard,m.local_id,m.sort_seq)).fetchall()
            if len(hits)!=1:continue
            body,path,h,size=hits[0]
            if Message(**json.loads(body))!=m:continue
            parts=PureWindowsPath(path).parts
            # Only search below the selected archive, never trust an old drive.
            matches=set()
            for i in range(1,len(parts)):
                if any(x in ('.','..') or ':' in x or x.endswith((' ','.')) for x in parts[i:]):continue
                file=checked(base.joinpath(*parts[i:]))
                if file.is_file() and file.resolve().is_relative_to(base.resolve()) and file.stat().st_size==size and digest(file)==h:
                    matches.add(file)
            if len(matches)!=1:continue
            job=dict(token=row['token'],path=str(matches.pop()),sha256=h)
            preview=intake(root,pilot,rule,dict(job,command='manual_preview'))
            require(preview.get('sha256')==h,'MANUAL_FILE_CHANGED')
            jobs.append(job)
    plan=hashlib.sha256(json.dumps([rule.as_dict(),jobs],sort_keys=True).encode()).hexdigest()
    if q['command']=='backup_preview':return dict(plan=plan,count=len(jobs))
    require(q.get('approved') is True and plan==q.get('plan'),'SCOPE_CHANGED_REVIEW_AGAIN')
    saved=0
    for job in jobs:
        result=intake(root,pilot,rule,dict(job,command='manual_apply',approved=True))
        saved+=result['state']=='saved'
    return dict(saved=saved,count=len(jobs))
