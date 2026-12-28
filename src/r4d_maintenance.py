"""Explicit local maintenance. No source deletion, broad search, or watermarks.
All writes invoked under product writer and runtime locks. Existing copies retained.
"""
import re, sqlite3
from contextlib import closing
from pathlib import Path
from collection_core import CoreError
from target_publish import checked, overlap, MARKER, MARKER_VALUE, relative_blob, verify, copy_one
from r4d_archive import init, publication, put, local_state, preview_reorg, execute_reorg, validate_options, relative_path

def database(pilot):
    db=checked(pilot/'configured.db')
    if not db.is_file() or not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_DATABASE_MISSING')
    return db

def selected(q):
    h=q.get('digest')
    if not isinstance(h,str) or not re.fullmatch('[a-f0-9]{64}',h):raise CoreError('INVALID_DIGEST')
    return h

def target_for(root,rule):
    target=checked(rule.destination)
    if overlap(target,root):raise CoreError('TARGET_OVERLAPS_RUNTIME')
    return target

def historical_roots(root,rule):
    import foundation as f
    import json
    from rule_store import GroupRule
    paths={Path(rule.destination)}
    with f.database(root) as c:
        for body, in c.execute('SELECT body FROM group_rule_history WHERE id=? AND revision<=?',(rule.rule_id,rule.revision)):
            old=GroupRule.from_dict(json.loads(body))
            if (old.account,old.chat)==(rule.account,rule.chat):paths.add(Path(old.destination))
    return tuple(p for p in sorted(paths,key=str) if p.is_absolute() and not overlap(p,root))

def known_state(roots,path,h,size):
    # Use the most specific recorded root. An offline historic root is not missing.
    matches=[r for r in roots if path.is_relative_to(r)]
    if not matches:return 'outside_current_root'
    return local_state(max(matches,key=lambda r:len(r.parts)),path,h,size)

def missing_page(db,rule,roots,q):
    after=q.get('after','');limit=q.get('limit',50)
    if not isinstance(after,str) or (after and not re.fullmatch('[a-f0-9]{64}',after)) or type(limit) is not int or not 1<=limit<=100:raise CoreError('INVALID_PAGE')
    with closing(sqlite3.connect(db)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_publications'").fetchone():return {'rows':[],'next_after':None}
        result=[];cursor=None;scanned=0
        # Exclusions only affect automatic/ask discovery, not explicit manual maintenance.
        for h,path,size in c.execute("SELECT digest,path,size FROM r4d_publications p WHERE rule_id=? AND state='saved' AND digest>? AND NOT EXISTS (SELECT 1 FROM r4d_restore_exclusions e WHERE e.rule_id=p.rule_id AND e.digest=p.digest) ORDER BY digest",(rule.rule_id,after)):
            scanned+=1;state=known_state(roots,Path(path),h,size)
            if state!='present':result.append({'digest':h,'path':path,'state':state})
            if len(result)==limit or scanned>=200:cursor=h;break
        return {'rows':result,'next_after':cursor}

def hashes_from(q):
    hashes=q.get('digests')
    if not isinstance(hashes,list) or not 1<=len(hashes)<=100 or any(not isinstance(h,str) or not re.fullmatch('[a-f0-9]{64}',h) for h in hashes) or len(set(hashes))!=len(hashes):raise CoreError('INVALID_SELECTION')
    return hashes

def maintenance(root,pilot,rule,q):
    cmd=q['command']
    if cmd=='layout_preview':return layout_preview(rule,q.get('layout'))
    if cmd=='asset_missing' and not (pilot/'configured.db').exists():return {'rows':[],'next_after':None}
    db=database(pilot);target=target_for(root,rule)
    roots=tuple(set(historical_roots(root,rule))|{target})
    if cmd in ('reorg_cleanup_preview','reorg_cleanup_apply','reorg_cleanup_restore'):
        import r4d_cleanup as cleanup
        if cmd=='reorg_cleanup_preview':return cleanup.plan(root,db,rule,target,roots,q.get('task_id'))
        return (cleanup.apply if cmd=='reorg_cleanup_apply' else cleanup.restore)(root,db,rule,target,roots,q)
    if cmd=='asset_missing':return missing_page(db,rule,roots,q)
    if cmd=='asset_batch_restore':
        if q.get('approved') is not True:raise CoreError('MAINTENANCE_APPROVAL_REQUIRED')
        hashes=hashes_from(q);result=[]
        for h in hashes:
            try:
                item=maintenance(root,pilot,rule,{'command':'asset_restore','digest':h,'approved':True})
                result.append(dict(item,digest=h))
            except (CoreError,OSError,sqlite3.Error) as e:result.append({'digest':h,'state':'failed','reason':str(e) if isinstance(e,CoreError) else type(e).__name__})
        return result
    if cmd in ('reorg_preview','reorg_apply'):
        roots=tuple(set(historical_roots(root,rule))|{target})
        if cmd=='reorg_preview':return preview_reorg(db,rule,target,q.get('digests'),source_roots=roots)
        return execute_reorg(db,rule,target,q.get('digests'),q.get('plan'),approved=q.get('approved') is True,source_roots=roots)
    if cmd in ('reorg_start','reorg_tasks','reorg_get','reorg_step','reorg_pause','reorg_cancel','reorg_rollback'):
        from r4d_jobs import dispatch
        return dispatch(db,rule,target,tuple(set(historical_roots(root,rule))|{target}),q)
    if cmd=='asset_batch_check':
        hashes=hashes_from(q)
        result=[]
        with closing(sqlite3.connect(db)) as c:
            for h in hashes:
                selected({'digest':h});row=publication(c,rule.rule_id,h)
                result.append({'digest':h,'state':known_state(roots,Path(row[0]),h,row[2]) if row and row[3]=='saved' else 'unknown_publication','path':row[0] if row else None})
        return result
    if cmd=='legacy_resolve':
        # Explicitly reconcile only an unverified legacy blob. Never manufacture a
        # historical success record for an absent target. Never rewrite source facts.
        h=selected(q)
        if q.get('approved') is not True:raise CoreError('MAINTENANCE_APPROVAL_REQUIRED')
        with closing(sqlite3.connect(db)) as c:
            init(c);c.commit()
            if publication(c,rule.rule_id,h):raise CoreError('PUBLICATION_ALREADY_RECORDED')
            blob=c.execute("SELECT b.path,b.size FROM blobs b WHERE b.rule_id=? AND b.digest=? AND EXISTS (SELECT 1 FROM items i WHERE i.rule_id=b.rule_id AND i.digest=b.digest AND i.state='archived')",(rule.rule_id,h)).fetchone()
            if not blob:raise CoreError('ARCHIVE_RECORD_MISSING')
            rel=relative_blob(blob[0],rule.rule_id);size=blob[1];action=q.get('action')
            if action=='verify_existing':
                dst=checked(q.get('path','')) if q.get('path') else checked(target/rel)
                if known_state(roots,dst,h,size)!='present':raise CoreError('LOCATE_CONTENT_OR_ROOT_MISMATCH')
            elif action=='publish_legacy':
                # Legacy path is deliberately used: absent source metadata cannot be guessed.
                dst=checked(target/rel);src=checked(pilot/'archive'/rel)
                if local_state(target,dst,h,size) not in ('missing','present'):raise CoreError('TARGET_NOT_CONFIRMED_MISSING')
                verify(src,h,size);copy_one(src,dst,h,size)
            else:raise CoreError('INVALID_LEGACY_RESOLUTION')
            put(c,rule,h,dst,size,'saved');return {'state':'saved','path':str(dst)}
    h=selected(q)
    with closing(sqlite3.connect(db)) as c:
        row=publication(c,rule.rule_id,h)
        if not row or row[3]!='saved':raise CoreError('SUCCESSFUL_PUBLICATION_REQUIRED')
        dst=Path(row[0]);size=row[2];state=known_state(roots,dst,h,size)
        if cmd=='asset_check':return {'state':state,'path':str(dst),'digest':h}
        if q.get('approved') is not True:raise CoreError('MAINTENANCE_APPROVAL_REQUIRED')
        if cmd=='asset_exclude':
            if type(q.get('excluded')) is not bool:raise CoreError('INVALID_EXCLUSION')
            with c:
                init(c)
                if q['excluded']:c.execute('INSERT OR IGNORE INTO r4d_restore_exclusions VALUES(?,?)',(rule.rule_id,h))
                else:c.execute('DELETE FROM r4d_restore_exclusions WHERE rule_id=? AND digest=?',(rule.rule_id,h))
            return {'excluded':q['excluded']}
        if cmd=='asset_locate':
            new=checked(q.get('path',''))
            if known_state(roots,new,h,size)!='present':raise CoreError('LOCATE_CONTENT_OR_ROOT_MISMATCH')
            put(c,rule,h,new,size,'saved');return {'state':'located','path':str(new)}
        if cmd=='asset_restore':
            if state=='present':return {'state':'already_present','path':str(dst)}
            if state!='missing':raise CoreError('TARGET_NOT_CONFIRMED_MISSING')
            blob=c.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone()
            if not blob or blob[1]!=size:raise CoreError('INTERNAL_ARCHIVE_UNAVAILABLE')
            if blob[0].startswith('outbox/'):return {'state':'no_backup','path':str(dst)}
            src=pilot/'archive'/relative_blob(blob[0],rule.rule_id)
            verify(src,h,size);copy_one(src,dst,h,size);put(c,rule,h,dst,size,'saved');return {'state':'restored','path':str(dst)}
    raise CoreError('UNSUPPORTED_MAINTENANCE_COMMAND')

def recollect_exact(root,pilot,rule,q,extract,*,image_extract=None):
    """Read only recorded source identities. Repair exact bytes, never lower quality.
    Use the recorded tier for exact restoration, including legacy ordinary JPEGs.
    """
    from dataclasses import fields
    from adapter import Message, Result
    import json, tempfile
    from collection_plan import plan
    from adapter import Page
    from r4d_archive import ZONE
    if q.get('approved') is not True or not rule.enabled:raise CoreError('RECOLLECT_APPROVAL_REQUIRED')
    h=selected(q);db=database(pilot);target=target_for(root,rule)
    with closing(sqlite3.connect(db)) as c:
        row=publication(c,rule.rule_id,h)
        if not row or row[3]!='saved':raise CoreError('SUCCESSFUL_PUBLICATION_REQUIRED')
        dst=Path(row[0]);size=row[2];state=known_state(tuple(set(historical_roots(root,rule))|{target}),dst,h,size)
        if state not in ('missing','present'):raise CoreError('TARGET_NOT_CONFIRMED_MISSING')
        blob=c.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone()
        if not blob or blob[1]!=size:raise CoreError('ARCHIVE_RECORD_MISSING')
        archive=checked(pilot/'archive'/relative_blob(blob[0],rule.rule_id))
        archive_state=local_state(pilot/'archive',archive,h,size)
        if archive_state not in ('present','missing'):raise CoreError('ARCHIVE_CHANGED_OR_UNAVAILABLE')
        sources=c.execute('SELECT body,quality FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND digest=? ORDER BY CASE WHEN quality=\'attachment_message_md5_size\' THEN 0 ELSE 1 END,shard,local_id LIMIT 100',(rule.rule_id,rule.account,rule.chat,h)).fetchall()
        for body,quality in sources:
            record=json.loads(body)
            if record.get('provenance')=='source_file_reference':continue
            if record.get('provenance')=='legacy_backfill' and not record.get('observation_verified'):continue
            m=Message(**{x.name:record[x.name] for x in fields(Message)})
            if (m.account,m.chat)!=(rule.account,rule.chat) or not plan(rule,Page((m,),'EXACT_RECOLLECT'),zone=ZONE)[0]:continue
            if record.get('provenance')=='peer_media':
                from full_media import PEER_IMAGE,PEER_VIDEO,IMAGE_QUALITIES,VIDEO_HD
                peer=Message(**record['peer'])
                if peer.kind!=m.kind or (peer.account,peer.chat)!=(rule.account,rule.chat):continue
                if not plan(rule,Page((peer,),'EXACT_RECOLLECT'),zone=ZONE)[0]:continue
                pair=quality,record.get('peer_quality')
                if pair not in ((PEER_IMAGE,IMAGE_QUALITIES['original']),(PEER_VIDEO,VIDEO_HD)):continue
                m,quality=peer,pair[1]
            with tempfile.TemporaryDirectory(prefix='recollect-',dir=pilot/'staging') as work:
                if record.get('provenance')=='forward_local_record':
                    from full_media import ForwardLinks
                    expected_quality=record.get('media_quality')
                    want_md5s={e.get('md5') for e in record.get('forward_entries',[]) if isinstance(e,dict) and e.get('md5')}
                    group=extract(m,Path(work))
                    result=None
                    if isinstance(group,ForwardLinks) and group.local_fetch:
                        for ref in group.local_refs:
                            if want_md5s and ref.md5 not in want_md5s:continue
                            item_res,_=group.local_fetch(ref,Path(work))
                            if (isinstance(item_res,Result) and item_res.sha256==h and item_res.size_bytes==size
                                    and item_res.quality==expected_quality and item_res.path):
                                result=item_res;quality=expected_quality;break
                elif m.kind=='image' and image_extract:
                    result=image_extract(m,Path(work),image_tier=quality)
                elif m.kind=='video':
                    result=extract(m,Path(work),video_tier=quality)
                else:
                    result=extract(m,Path(work))
                if not isinstance(result,Result) or result.status not in ('local_media_verified','message_metadata_verified') or result.sha256!=h or result.size_bytes!=size or result.quality!=quality or not result.path:continue
                src=checked(result.path)
                if not src.is_relative_to(Path(work)):raise CoreError('STAGING_MISMATCH')
                verify(src,h,size)
                if blob[0].startswith('outbox/'):
                    copy_one(src,dst,h,size)
                else:
                    copy_one(src,archive,h,size);copy_one(archive,dst,h,size)
                put(c,rule,h,dst,size,'saved')
                return {'state':'recollected_exact','path':str(dst)}
        return {'state':'source_unavailable_or_different','path':str(dst)}


def layout_preview(rule,options,*,selected_only=False):
    from dataclasses import replace
    opt=validate_options(options);r=replace(rule,layout=opt)
    if opt['legacy_layout']:return {'legacy':True,'paths':[]}
    return {'legacy':False,'paths':[str(Path(rule.destination)/relative_path(r,opt,k,{'create_time':1795500000,'sender':'示例发送者','original_name':n if k=='file' else None},Path(n),'a'*64,{})) for k,n in [('image','photo.jpg'),('video','video.mp4'),('file','资料.pdf')]+([('file','安装包.zip')] if opt.get('three_folders') else []) if not selected_only or k in rule.kinds]}


def automatic_recollect(root,pilot,rule,extract,*,image_extract=None,approved=False,budget=100,progress=None,on_saved=None):
    """Opt-in, exact-byte upstream recovery within the current approved collection scope.
    No action for ignore/ask; no recovery of a modified or inaccessible target.
    """
    from collections import Counter
    from datetime import datetime,timezone,timedelta
    from filesystem_probe import probe
    if approved is not True or rule.layout is None or validate_options(rule.layout)['missing_policy']!='restore':return {}
    if type(budget) is not int or not 1<=budget<=100:raise CoreError('INVALID_RECOVERY_BUDGET')
    db=database(pilot);target=target_for(root,rule)
    if not target.is_dir() or probe(target)['status']!='SUPPORTED_SAMPLE':return {'target_unavailable':1}
    counts=Counter();candidates=[]
    with closing(sqlite3.connect(db)) as c:
        init(c);c.execute('CREATE TABLE IF NOT EXISTS r4d_recovery_attempts(rule_id TEXT,digest TEXT,last_attempt TEXT NOT NULL,next_retry TEXT NOT NULL,result TEXT NOT NULL,PRIMARY KEY(rule_id,digest))');c.commit()
        rows=c.execute("SELECT p.digest,p.path,p.size,b.path,a.next_retry FROM r4d_publications p JOIN blobs b ON b.rule_id=p.rule_id AND b.digest=p.digest LEFT JOIN r4d_recovery_attempts a ON a.rule_id=p.rule_id AND a.digest=p.digest WHERE p.rule_id=? AND p.state='saved' AND NOT EXISTS (SELECT 1 FROM r4d_restore_exclusions e WHERE e.rule_id=p.rule_id AND e.digest=p.digest) AND EXISTS (SELECT 1 FROM items i WHERE i.rule_id=p.rule_id AND i.digest=p.digest AND i.state='archived') ORDER BY COALESCE(a.last_attempt,''),p.digest",(rule.rule_id,))
        for h,dst,size,rel,next_retry in rows:
            if local_state(target,Path(dst),h,size)!='missing':continue
            archive=checked(pilot/'archive'/relative_blob(rel,rule.rule_id))
            if local_state(pilot/'archive',archive,h,size)!='missing':continue
            if next_retry and next_retry>datetime.now(timezone.utc).isoformat():counts['deferred_cooldown']+=1;continue
            if len(candidates)<budget:candidates.append(h)
            else:counts['deferred_budget']+=1
    for index,h in enumerate(candidates,1):
        try:
            result=recollect_exact(root,pilot,rule,{'digest':h,'approved':True},extract,image_extract=image_extract)
            outcome=result['state']
        except (CoreError,OSError,sqlite3.Error,ValueError,TypeError):outcome='recovery_failed'
        counts[outcome]+=1
        if outcome=='recollected_exact' and on_saved:on_saved(Path(result['path']))
        if progress:progress(index,len(candidates),dict(counts))
        now=datetime.now(timezone.utc)
        with closing(sqlite3.connect(db)) as c,c:
            c.execute('INSERT INTO r4d_recovery_attempts VALUES(?,?,?,?,?) ON CONFLICT(rule_id,digest) DO UPDATE SET last_attempt=excluded.last_attempt,next_retry=excluded.next_retry,result=excluded.result',(rule.rule_id,h,now.isoformat(),(now+timedelta(hours=1 if outcome!='recollected_exact' else 0)).isoformat(),outcome))
    return dict(counts)
