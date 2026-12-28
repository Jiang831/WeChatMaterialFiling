"""Windows-only, verified same-directory renames. Product and runtime locks held."""
import hashlib
import json
import os
import sqlite3
import tempfile
import uuid
from collections import Counter
from contextlib import closing
from pathlib import Path

from collection_core import CoreError
from configured_pilot import rule_fingerprint
from r4d_archive import naming_time, now, publication, relative_path
from r4d_maintenance import database, historical_roots
from target_publish import checked, verify


def _rules(store, refs):
    if not isinstance(refs,list) or not refs:raise CoreError('INVALID_SELECTION')
    available={r.rule_id:r for r in store.list()}
    rules={}
    for ref in refs:
        if not isinstance(ref,dict) or not isinstance(ref.get('rule_id'),str):raise CoreError('INVALID_SELECTION')
        rid=ref['rule_id']
        r=available.get(rid)
        if not r or not r.enabled or type(ref.get('revision')) is not int or ref['revision']!=r.revision:
            raise CoreError('RULE_REVISION_CONFLICT')
        if rid in rules:raise CoreError('INVALID_SELECTION')
        rules[rid]=r
    return rules


def _key(p):
    return os.path.normcase(os.path.abspath(p)).casefold()


def _jobs(c,r):
    sql="""WITH active AS (
        SELECT digest FROM items WHERE rule_id=? AND state='archived'
        UNION SELECT v.digest FROM items i JOIN r4d_source_versions v
        USING(rule_id,account,chat,shard,local_id) WHERE i.rule_id=? AND (
            (i.state='linked' AND i.quality=v.quality)
            OR (i.state='pending' AND i.reason='MERGED_MEDIA_NOT_DOWNLOADED' AND v.quality='attachment_forward_links_verified')
        ))
        SELECT p.digest,p.path,p.size FROM r4d_publications p JOIN active a ON a.digest=p.digest
        WHERE p.rule_id=? AND p.state='saved' ORDER BY p.path,p.digest"""
    for h,path,size in c.execute(sql,(r.rule_id,)*3):
        job=dict(rule=r.rule_id,group=r.display_name,digest=h,old=path,size=size,new='',state='ready')
        source=c.execute("""SELECT body FROM r4d_source_versions WHERE rule_id=? AND digest=?
            ORDER BY CASE json_extract(body,'$.provenance') WHEN 'source_file_reference' THEN 3
            WHEN 'peer_media' THEN 2 WHEN 'forward_reference' THEN 2 WHEN 'forward_local_record' THEN 2 WHEN 'legacy_backfill' THEN 1 ELSE 0 END,account,chat,shard,local_id,quality LIMIT 1""",(r.rule_id,h)).fetchone()
        if not source:job['state']='unknown_source_metadata'
        else:
            body=json.loads(source[0])
            kind=body.get('media_kind') or body['kind']
            if kind not in ('image','video'):job['state']='attachment'
            elif not r.layout or r.layout.get('legacy_layout'):job['state']='legacy'
            else:
                try:
                    old=Path(path)
                    name=relative_path(r,r.layout,kind,body,old,h,naming_time(c,r.rule_id,h)).name
                    job['new']=str(old.with_name(name))
                    if _key(old)==_key(job['new']):job['state']='unchanged'
                except (ValueError,CoreError,OSError):job['state']='unknown_source_metadata'
        yield job


def _undo(c,rules):
    marks=','.join('?' for _ in rules)
    found=c.execute(f"""SELECT batch FROM wmf_renames WHERE rule IN ({marks})
        AND state IN ('done','moving','restoring') ORDER BY id DESC LIMIT 1""",tuple(rules)).fetchone()
    if not found:return
    for i,rid,h,old,new,size,state,event in c.execute("""SELECT id,rule,digest,old,new,size,state,event
            FROM wmf_renames WHERE batch=? AND state IN ('done','moving','restoring') ORDER BY id""",found):
        if rid not in rules:continue
        row=publication(c,rid,h)
        latest=c.execute('SELECT max(id) FROM r4d_publication_events WHERE rule_id=? AND digest=?',(rid,h)).fetchone()[0]
        # A crash can occur after the filesystem operation, before the ledger commit.
        expected=old if state=='moving' else new
        valid=row and row[0]==expected and row[2:]==(size,'saved') and latest==event
        yield dict(rule=rid,group=rules[rid].display_name,digest=h,old=new,new=old,size=size,
                   undo=i,interrupted=state=='moving',restoring=state=='restoring',state='ready' if valid else 'stale')


def _check(job,roots,used,reserved):
    src=checked(job['old'])
    dst=checked(job['new'])
    if src.parent!=dst.parent or not any(src.is_relative_to(p) for p in roots):return 'outside_historical_roots'
    if not src.parent.is_dir():return 'unavailable'
    if not src.is_file():
        if job.get('restoring') and dst.is_file() and not os.path.lexists(src) and used[_key(src)]==1 and not used[_key(dst)]:
            verify(dst,job['digest'],job['size'])
            job['finish_restore']=True
            return 'ready'
        return 'missing'
    stat=src.stat()
    if stat.st_size!=job['size']:return 'changed'
    job['stamp']=[stat.st_mtime_ns,stat.st_ino]
    if job.get('interrupted'):
        if used[_key(src)] or used[_key(dst)]!=1:return 'shared'
    elif used[_key(src)]!=1 or used[_key(dst)]:return 'shared'
    if os.path.lexists(dst) or reserved[_key(dst)]>1:return 'target_conflict'
    return 'ready'


def _plan(c,root,rules,undo):
    tables={x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'items','r4d_publications','r4d_source_versions'}<=tables:return []
    if undo and 'wmf_renames' not in tables:return []
    for rid,rule in rules.items():
        binding=c.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rid,)).fetchone()
        if not binding and not c.execute('SELECT 1 FROM r4d_publications WHERE rule_id=? LIMIT 1',(rid,)).fetchone():continue
        if not binding or not binding[1] or binding[0]!=rule_fingerprint(rule):raise CoreError('RULE_REVISION_CONFLICT')
        if c.execute('SELECT 1 FROM items WHERE rule_id=? AND (account<>? OR chat<>?) LIMIT 1',
                     (rid,rule.account,rule.chat)).fetchone():raise CoreError('RULE_IDENTITY_MISMATCH')
    if 'r4d_reorg_tasks' in tables:
        active={x[0] for x in c.execute("SELECT rule_id FROM r4d_reorg_tasks WHERE state IN ('pending','running','paused')")}
        if active.intersection(rules):raise CoreError('REORG_TASK_ALREADY_ACTIVE')
    jobs=list(_undo(c,rules)) if undo else [j for r in rules.values() for j in _jobs(c,r)]
    used=Counter(_key(row[0]) for row in c.execute("SELECT path FROM r4d_publications WHERE state='saved'"))
    if not undo:
        for j in jobs:
            if j['state']!='ready':continue
            new=Path(j['new'])
            if used[_key(new)] and _key(j['old'])==_key(new.with_name(new.stem+'__'+j['digest'][:16]+new.suffix)):
                j.update(state='disambiguated',new=j['old'])
    reserved=Counter(_key(j['new']) for j in jobs if j['state']=='ready')
    roots={rid:historical_roots(root,r) for rid,r in rules.items()}
    for job in jobs:
        if job['state']!='ready':continue
        try:job['state']=_check(job,roots[job['rule']],used,reserved)
        except (OSError,ValueError,CoreError):job['state']='unavailable'
    return jobs


def _backup(db):
    with tempfile.NamedTemporaryFile(dir=db.parent.parent,prefix='pre-rename-',suffix='.sqlite3',delete=False) as f:
        backup=f.name
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(backup)) as dst:
        src.backup(dst)
        if dst.execute('PRAGMA quick_check').fetchall()!=[('ok',)]:raise CoreError('RENAME_BACKUP_FAILED')


def _move(src,dst):
    # Windows rename refuses an existing destination, including one created after preview.
    if os.name!='nt':raise CoreError('RENAME_WINDOWS_ONLY')
    os.rename(checked(src),checked(dst))


def _apply(c,rule,job,batch):
    src,dst=Path(job['old']),Path(job['new'])
    h,size=job['digest'],job['size']
    rid=rule.rule_id
    row=publication(c,rid,h)
    expected=dst if job.get('interrupted') else src
    if not row or row[0]!=str(expected) or row[2:]!=(size,'saved'):return 'stale'
    finish=job.get('finish_restore',False)
    if finish:
        if os.path.lexists(src):return 'target_conflict'
    elif os.path.lexists(dst):return 'target_conflict'
    try:
        verify(dst if finish else src,h,size)
        if not finish:
            stat=src.stat()
            if [stat.st_mtime_ns,stat.st_ino]!=job['stamp']:return 'changed'
    except (CoreError,OSError):return 'changed'
    undo=job.get('undo')
    if not undo:
        event=c.execute('SELECT max(id) FROM r4d_publication_events WHERE rule_id=? AND digest=?',(rid,h)).fetchone()[0]
        with c:
            ident=c.execute("""INSERT INTO wmf_renames(batch,rule,digest,old,new,size,state,event)
                VALUES(?,?,?,?,?,?,'moving',?)""",(batch,rid,h,str(src),str(dst),size,event)).lastrowid
    elif not job.get('interrupted'):
        with c:c.execute("UPDATE wmf_renames SET state='restoring' WHERE id=?",(undo,))
    try:
        if not finish:_move(src,dst)
    except (CoreError,OSError):
        if not undo:
            with c:c.execute("UPDATE wmf_renames SET state='failed' WHERE id=?",(ident,))
        return 'move_failed'
    try:
        verify(dst,h,size)
        with c:
            if not job.get('interrupted'):
                c.execute('UPDATE r4d_publications SET path=?,revision=?,updated=? WHERE rule_id=? AND digest=?',
                          (str(dst),rule.revision,now(),rid,h))
                event=c.execute("INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,'saved',?)",
                                (rid,h,str(dst),now())).lastrowid
            if undo:
                c.execute("UPDATE wmf_renames SET state='undone' WHERE id=?",(undo,))
                if not job.get('interrupted'):
                    c.execute("""UPDATE wmf_renames SET event=? WHERE id=(SELECT max(id) FROM wmf_renames
                              WHERE rule=? AND digest=? AND state='done' AND new=?)""",(event,rid,h,str(dst)))
            else:c.execute("UPDATE wmf_renames SET state='done',event=? WHERE id=?",(event,ident))
    except (CoreError,OSError,sqlite3.Error):
        if finish:return 'needs_review'
        try:
            verify(dst,h,size)
            _move(dst,src)
        except (CoreError,OSError):return 'needs_review'
        if not undo:
            with c:c.execute("UPDATE wmf_renames SET state='failed' WHERE id=?",(ident,))
        return 'move_failed'
    return 'undone' if undo else 'renamed'


def run(store,pilot,q):
    rules=_rules(store,q.get('rules'))
    undo=q.get('undo')
    if type(undo) is not bool:raise CoreError('INVALID_REQUEST')
    apply=q['command']=='rename_apply'
    if apply and q.get('approved') is not True:raise CoreError('RENAME_APPROVAL_REQUIRED')
    db=database(pilot)
    with closing(sqlite3.connect(db.as_uri()+('?mode=rw' if apply else '?mode=ro'),uri=True)) as c:
        c.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        jobs=_plan(c,store.root,rules,undo)
        token=hashlib.sha256(json.dumps([q['rules'],undo,jobs],sort_keys=True).encode()).hexdigest()
        if apply:
            if token!=q.get('token'):raise CoreError('REORG_PLAN_CHANGED')
            if any(j['state']=='ready' for j in jobs):
                _backup(db)
                with c:
                    c.execute("""CREATE TABLE IF NOT EXISTS wmf_renames(id INTEGER PRIMARY KEY,batch TEXT,
                        rule TEXT,digest TEXT,old TEXT,new TEXT,size INTEGER,state TEXT,event INTEGER)""")
                batch=uuid.uuid4().hex
                for job in jobs:
                    if job['state']=='ready':job['state']=_apply(c,rules[job['rule']],job,batch)
        return dict(token=token,jobs=[{k:j[k] for k in ('group','old','new','state')} for j in jobs])
