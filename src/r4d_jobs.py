"""Durable, explicitly approved copy-only reorganization. No deletion or implicit recovery.
One step per invocation under the existing product/runtime writer locks.
"""
import json, sqlite3, uuid, re
from pathlib import Path
from contextlib import closing
from collection_core import CoreError
from target_publish import checked, copy_one, verify
from r4d_archive import preview_reorg, publication, local_state, now


def _schema(c):
    c.execute('CREATE TABLE IF NOT EXISTS r4d_reorg_tasks(id TEXT PRIMARY KEY,rule_id TEXT,revision INTEGER,plan TEXT,state TEXT,updated TEXT)')
    c.execute('CREATE TABLE IF NOT EXISTS r4d_reorg_steps(task_id TEXT,ordinal INTEGER,body TEXT,state TEXT,reason TEXT,PRIMARY KEY(task_id,ordinal))')
    if 'event_id' not in {x[1] for x in c.execute('PRAGMA table_info(r4d_reorg_steps)')}:c.execute('ALTER TABLE r4d_reorg_steps ADD COLUMN event_id INTEGER')
    c.commit()


def _load(c,rule,tid):
    if not isinstance(tid,str) or not re.fullmatch('[a-f0-9]{32}',tid):raise CoreError('INVALID_REORG_TASK')
    row=c.execute('SELECT revision,plan,state,updated FROM r4d_reorg_tasks WHERE id=? AND rule_id=?',(tid,rule.rule_id)).fetchone()
    if not row:raise CoreError('REORG_TASK_NOT_FOUND')
    return row


def _snapshot(c,rule,tid):
    rev,plan,state,updated=_load(c,rule,tid)
    steps=[dict(ordinal=i,state=s,reason=r,**{'job':json.loads(b)}) for i,b,s,r in c.execute('SELECT ordinal,body,state,reason FROM r4d_reorg_steps WHERE task_id=? ORDER BY ordinal',(tid,))]
    return dict(task_id=tid,revision=rev,state=state,updated=updated,total=len(steps),done=sum(x['state'] not in ('pending','running') for x in steps),steps=steps)


def dispatch(db,rule,target,roots,q):
    cmd=q['command']
    with closing(sqlite3.connect(checked(db))) as c:
        _schema(c)
        if cmd=='reorg_tasks':
            return [_snapshot(c,rule,x[0]) for x in c.execute('SELECT id FROM r4d_reorg_tasks WHERE rule_id=? ORDER BY updated DESC LIMIT 50',(rule.rule_id,))]
        if cmd=='reorg_start':
            if q.get('approved') is not True:raise CoreError('REORG_APPROVAL_REQUIRED')
            plan=preview_reorg(db,rule,target,q.get('digests'),source_roots=roots)
            if plan!=q.get('plan'):raise CoreError('REORG_PLAN_CHANGED')
            # Prevent concurrent plans for the same rule, including interrupted work.
            if c.execute("SELECT 1 FROM r4d_reorg_tasks WHERE rule_id=? AND state IN ('pending','running','paused')",(rule.rule_id,)).fetchone():raise CoreError('REORG_TASK_ALREADY_ACTIVE')
            tid=uuid.uuid4().hex
            with c:
                c.execute('INSERT INTO r4d_reorg_tasks VALUES(?,?,?,?,?,?)',(tid,rule.rule_id,rule.revision,json.dumps(plan,ensure_ascii=False),'pending',now()))
                for i,job in enumerate(plan['jobs']):c.execute('INSERT INTO r4d_reorg_steps(task_id,ordinal,body,state,reason) VALUES(?,?,?,?,NULL)',(tid,i,json.dumps(job,ensure_ascii=False),'pending' if job['state']=='ready' else job['state']))
            return _snapshot(c,rule,tid)
        tid=q.get('task_id');rev,_,state,_=_load(c,rule,tid)
        if cmd=='reorg_get':return _snapshot(c,rule,tid)
        if q.get('approved') is not True:raise CoreError('REORG_APPROVAL_REQUIRED')
        def status(value):c.execute('UPDATE r4d_reorg_tasks SET state=?,updated=? WHERE id=?',(value,now(),tid))
        if cmd=='reorg_pause':
            if state in ('pending','running'):
                with c:status('paused')
            return _snapshot(c,rule,tid)
        if cmd=='reorg_cancel':
            if state in ('pending','running','paused'):
                with c:
                    c.execute("UPDATE r4d_reorg_steps SET state='cancelled' WHERE task_id=? AND state IN ('pending','running')",(tid,));status('cancelled')
            return _snapshot(c,rule,tid)
        if cmd=='reorg_rollback':
            if state not in ('completed','partial','cancelled','rollback_partial','rolled_back'):raise CoreError('REORG_NOT_TERMINAL')
            if rev!=rule.revision:raise CoreError('REORG_RULE_CHANGED_CANCEL_AND_PREVIEW')
            if c.execute("SELECT 1 FROM r4d_reorg_tasks WHERE rule_id=? AND state IN ('pending','running','paused')",(rule.rule_id,)).fetchone():raise CoreError('REORG_TASK_ALREADY_ACTIVE')
            for i,body,event in c.execute("SELECT ordinal,body,event_id FROM r4d_reorg_steps WHERE task_id=? AND state='copied_verified' ORDER BY ordinal",(tid,)).fetchall():
                job=json.loads(body);h=job['digest'];size=job['size'];src=Path(job['old']);dst=Path(job['new'])
                try:
                    checked(src);checked(dst)
                    if not any(src.is_relative_to(p) for p in roots) or not dst.is_relative_to(target):raise CoreError('REORG_OUTSIDE_ROOT')
                    row=publication(c,rule.rule_id,h);last=c.execute('SELECT max(id) FROM r4d_publication_events WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone()[0]
                    if event is None or event!=last or not row or row!=(str(dst),rev,size,'saved'):raise CoreError('REORG_MAPPING_CHANGED')
                    verify(src,h,size);verify(dst,h,size)
                    with c:
                        c.execute('UPDATE r4d_publications SET path=?,updated=? WHERE rule_id=? AND digest=?',(str(src),now(),rule.rule_id,h))
                        c.execute('INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,?,?)',(rule.rule_id,h,str(src),'saved',now()))
                        c.execute("UPDATE r4d_reorg_steps SET state='rolled_back',reason=NULL WHERE task_id=? AND ordinal=?",(tid,i))
                except (CoreError,OSError,sqlite3.Error) as e:
                    with c:c.execute('UPDATE r4d_reorg_steps SET reason=? WHERE task_id=? AND ordinal=?',(str(e) if isinstance(e,CoreError) else type(e).__name__,tid,i))
            with c:status('rollback_partial' if c.execute("SELECT 1 FROM r4d_reorg_steps WHERE task_id=? AND state='copied_verified'",(tid,)).fetchone() else 'rolled_back')
            return _snapshot(c,rule,tid)
        if cmd!='reorg_step':raise CoreError('UNSUPPORTED_REORG_COMMAND')
        if state not in ('pending','running','paused'):return _snapshot(c,rule,tid)
        if rev!=rule.revision:raise CoreError('REORG_RULE_CHANGED_CANCEL_AND_PREVIEW')
        if state=='paused' and q.get('resume') is not True:raise CoreError('REORG_PAUSED')
        step=c.execute("SELECT ordinal,body FROM r4d_reorg_steps WHERE task_id=? AND state IN ('pending','running') ORDER BY ordinal LIMIT 1",(tid,)).fetchone()
        if step:
            i,body=step;job=json.loads(body);h=job['digest'];size=job['size'];src=Path(job['old']);dst=Path(job['new'])
            with c:
                status('running');c.execute("UPDATE r4d_reorg_steps SET state='running' WHERE task_id=? AND ordinal=?",(tid,i))
            try:
                checked(src);checked(dst)
                if not any(src.is_relative_to(p) for p in roots) or not dst.is_relative_to(target):raise CoreError('REORG_OUTSIDE_ROOT')
                row=publication(c,rule.rule_id,h)
                if not row or row[3]!='saved' or row[2]!=size or row[0] not in (str(src),str(dst)):raise CoreError('REORG_MAPPING_CHANGED')
                if row[0]==str(src):
                    verify(src,h,size);copy_one(src,dst,h,size)
                verify(dst,h,size)
                # Mapping and step completion share one transaction. If copy was interrupted,
                # rerun verifies the existing destination rather than writing a duplicate.
                with c:
                    c.execute('UPDATE r4d_publications SET path=?,revision=?,updated=? WHERE rule_id=? AND digest=?',(str(dst),rule.revision,now(),rule.rule_id,h))
                    event=None
                    if row[0]!=str(dst):event=c.execute('INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,?,?)',(rule.rule_id,h,str(dst),'saved',now())).lastrowid
                    c.execute("UPDATE r4d_reorg_steps SET state='copied_verified',reason=NULL,event_id=? WHERE task_id=? AND ordinal=?",(event,tid,i))
            except (OSError,CoreError,sqlite3.Error) as e:
                with c:c.execute("UPDATE r4d_reorg_steps SET state='failed',reason=? WHERE task_id=? AND ordinal=?",(str(e) if isinstance(e,CoreError) else type(e).__name__,tid,i))
        if not c.execute("SELECT 1 FROM r4d_reorg_steps WHERE task_id=? AND state IN ('pending','running')",(tid,)).fetchone():
            with c:status('partial' if c.execute("SELECT 1 FROM r4d_reorg_steps WHERE task_id=? AND state NOT IN ('copied_verified','unchanged')",(tid,)).fetchone() else 'completed')
        return _snapshot(c,rule,tid)
