"""Explicit old-copy retirement. Keep recoverable bytes, never erase permanently.
Caller holds product and runtime writer locks. A journal precedes filesystem rename.
"""
import json, os, sqlite3, uuid
from pathlib import Path
from contextlib import closing
from collection_core import CoreError
from target_publish import checked, relative_blob, verify, copy_one
from r4d_archive import publication, local_state, now
from r4d_jobs import _load


def key(path):
    return str(path).replace('\\','/').casefold().rstrip('/')


def schema(c):
    c.execute('CREATE TABLE IF NOT EXISTS r4d_retired_copies(task_id TEXT,ordinal INTEGER,old_path TEXT,retained_path TEXT,state TEXT,updated TEXT,PRIMARY KEY(task_id,ordinal))')
    c.commit()


def plan(root,db,rule,target,roots,tid):
    from rule_store import RuleStore
    from r4d_maintenance import historical_roots
    # Include deleted rules and all historical configured destinations for legacy references.
    all_roots={r.rule_id:historical_roots(root,r) for r in RuleStore(root).list(include_deleted=True)}
    with closing(sqlite3.connect(db)) as c:
        rev,_,state,_=_load(c,rule,tid)
        if rev!=rule.revision or state not in ('completed','partial','cancelled'):raise CoreError('REORG_CLEANUP_NOT_TERMINAL_OR_RULE_CHANGED')
        if c.execute("SELECT 1 FROM r4d_reorg_tasks WHERE rule_id=? AND state IN ('pending','running','paused')",(rule.rule_id,)).fetchone():raise CoreError('REORG_TASK_ALREADY_ACTIVE')
        pubs=list(c.execute('SELECT rule_id,digest,path FROM r4d_publications'))
        events=list(c.execute('SELECT rule_id,digest,path FROM r4d_publication_events'))
        legacy=[]
        for rid,h,path in c.execute('SELECT rule_id,digest,path FROM blobs'):
            for folder in all_roots.get(rid,()):
                try:legacy.append((rid,h,key(folder/relative_blob(path,rid))))
                except CoreError:raise CoreError('LEGACY_PATH_UNVERIFIED')
        journal=c.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_retired_copies'").fetchone()
        output=[]
        for ordinal,body,event in c.execute("SELECT ordinal,body,event_id FROM r4d_reorg_steps WHERE task_id=? AND state='copied_verified' ORDER BY ordinal",(tid,)):
            j=json.loads(body);h=j['digest'];size=j['size'];old=Path(j['old']);new=Path(j['new']);why='ready'
            old_roots=[p for p in roots if old.is_relative_to(p)];base=max(old_roots,key=lambda x:len(x.parts)) if old_roots else None
            retired=c.execute('SELECT retained_path,state FROM r4d_retired_copies WHERE task_id=? AND ordinal=?',(tid,ordinal)).fetchone() if journal else None
            quarantine=Path(retired[0]) if retired else None
            try:
                checked(old);checked(new)
                row=publication(c,rule.rule_id,h)
                last=c.execute('SELECT max(id) FROM r4d_publication_events WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone()[0]
                if base is None or not new.is_relative_to(target) or key(old)==key(new):why='outside_or_same_path'
                elif event is None or last!=event or row!=(str(new),rev,size,'saved'):why='mapping_changed'
                elif local_state(target,new,h,size)!='present':why='new_not_verified'
                elif any(key(p)==key(old) for _,_,p in pubs):why='shared_reference'
                elif any(key(p)==key(old) and (rid,d)!=(rule.rule_id,h) for rid,d,p in events) or any(p==key(old) and (rid,d)!=(rule.rule_id,h) for rid,d,p in legacy):why='shared_reference'
                elif quarantine and (not quarantine.is_relative_to(base/'.wmf-retained'/tid) or quarantine.name!=old.name):why='unsafe_retained_path'
                elif retired and local_state(base,old,h,size)=='missing' and local_state(base,quarantine,h,size)=='present':why='retained'
                elif local_state(base,old,h,size)!='present':why='old_not_verified'
                elif retired and quarantine.exists():why='retained_conflict'
            except (CoreError,OSError):why='unavailable'
            output.append({'ordinal':ordinal,'digest':h,'size':size,'old':str(old),'new':str(new),'state':why,'retained_path':str(quarantine) if quarantine else None})
        return {'task_id':tid,'revision':rev,'jobs':output}


def apply(root,db,rule,target,roots,q):
    if q.get('approved') is not True:raise CoreError('REORG_CLEANUP_APPROVAL_REQUIRED')
    tid=q.get('task_id');current=plan(root,db,rule,target,roots,tid)
    if current!=q.get('plan'):raise CoreError('REORG_CLEANUP_PLAN_CHANGED')
    results=[]
    for job in current['jobs']:
        if job['state'] not in ('ready','retained'):continue
        i=job['ordinal'];old=Path(job['old']);new=Path(job['new']);h=job['digest'];size=job['size']
        # Recheck mapping and references before each move, independent of earlier steps.
        fresh=next(x for x in plan(root,db,rule,target,roots,tid)['jobs'] if x['ordinal']==i)
        if fresh!=job:results.append(dict(job,state='plan_changed'));continue
        base=max((p for p in roots if old.is_relative_to(p)),key=lambda x:len(x.parts))
        try:
            with closing(sqlite3.connect(db)) as c:
                schema(c)
                if job['state']=='ready':
                    if job['retained_path']:retained=checked(job['retained_path'])
                    else:
                        folder=checked(base/'.wmf-retained'/tid/(str(i)+'-'+uuid.uuid4().hex));folder.mkdir(parents=True,exist_ok=False);retained=checked(folder/old.name)
                        with c:c.execute('INSERT INTO r4d_retired_copies VALUES(?,?,?,?,?,?)',(tid,i,str(old),str(retained),'intent',now()))
                    verify(old,h,size);verify(new,h,size)
                    if retained.exists():raise CoreError('RETAINED_PATH_CONFLICT')
                    # Unique sibling-vault directory on the original root; if rename is unsupported,
                    # do not fall back to deletion. No permanent delete anywhere in this workflow.
                    os.rename(old,retained)
                    try:verify(retained,h,size);verify(new,h,size)
                    except (CoreError,OSError):
                        # Keep every available copy; if old path is still absent, restore it.
                        if not old.exists() and retained.exists():
                            try:os.rename(retained,old)
                            except OSError:pass
                        raise
                else:retained=checked(job['retained_path']);verify(retained,h,size);verify(new,h,size)
                with c:c.execute("UPDATE r4d_retired_copies SET state='retained',updated=? WHERE task_id=? AND ordinal=?",(now(),tid,i))
                results.append(dict(job,state='retained',retained_path=str(retained)))
        except (CoreError,OSError,sqlite3.Error) as e:results.append(dict(job,state='failed',reason=str(e) if isinstance(e,CoreError) else type(e).__name__))
    return results


def restore(root,db,rule,target,roots,q):
    if q.get('approved') is not True:raise CoreError('REORG_CLEANUP_APPROVAL_REQUIRED')
    current=plan(root,db,rule,target,roots,q.get('task_id'));results=[]
    for job in current['jobs']:
        if job['state']!='retained':continue
        try:
            copy_one(checked(job['retained_path']),checked(job['old']),job['digest'],job['size'])
            results.append(dict(job,state='old_restored'))
        except (CoreError,OSError) as e:results.append(dict(job,state='failed',reason=str(e) if isinstance(e,CoreError) else type(e).__name__))
    return results
