"""Local S4 UI command boundary. No new archive engine or production gate."""
import argparse, importlib.metadata, json, os, re, sqlite3, subprocess, sys, tempfile, urllib.request
from pathlib import Path
from contextlib import closing, redirect_stdout, redirect_stderr
import foundation as f
import runtime_manager as rm
from rule_store import RuleStore
from collection_core import CoreError
from full_media import effective_policy, MediaPolicy, FullMediaCollector
from full_media_cli import safe_root
from target_publish import checked, overlap, MARKER, MARKER_VALUE
from adapter import Adapter, AdapterError
from adapter.core import call, diagnostic_scope
from live_validation import quiet_upstream


def library_counts(root,pilot,rules):
    from r4d_archive import list_records
    from r4d_maintenance import historical_roots
    from rule_store import GroupRule
    by_id={row['rule_id']:GroupRule.from_dict({k:v for k,v in row.items() if k!='media_policy'}) for row in rules}
    for row in rules:
        rule=by_id[row['rule_id']]
        from r4e_legacy import current_directory
        row['current_directory']=str(current_directory(rule))
        row['material_count']=list_records(pilot,rule,limit=1,publication_filter='materials')['total']
        row['missing_count']=0
    db=checked(pilot/'configured.db')
    if db.is_file() and checked(pilot/MARKER).is_file() and (pilot/MARKER).read_text()==MARKER_VALUE:
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
            c.execute('BEGIN')
            tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for row in rules:
                rid=(row['rule_id'],)
                if 'items' in tables:
                    row['pending_count']=c.execute("SELECT count(*) FROM items WHERE rule_id=? AND state='pending'",rid).fetchone()[0]
                if 'r4d_publications' in tables:
                    row['version_count']=c.execute("SELECT count(DISTINCT digest) FROM r4d_publications WHERE rule_id=? AND state='saved'",rid).fetchone()[0]
                    if row['version_count']:
                        roots=historical_roots(root,by_id[rid[0]])
                        skip=" AND NOT EXISTS(SELECT 1 FROM r4d_restore_exclusions e WHERE e.rule_id=p.rule_id AND e.digest=p.digest)" if 'r4d_restore_exclusions' in tables else ''
                        for path, in c.execute("SELECT path FROM r4d_publications p WHERE rule_id=? AND state='saved'"+skip,rid):
                            state=library_presence(roots,Path(path))
                            if state=='missing':row['missing_count']+=1
                            elif state=='unavailable':row['unavailable']=True

def get_rule(store, q):
    r=next((r for r in store.list() if r.rule_id==q.get('rule_id')),None)
    if not r or type(q.get('revision')) is not int or r.revision!=q['revision']: raise CoreError('RULE_REVISION_CONFLICT')
    return r


def policy_rows(pilot):
    p=checked(pilot/'configured.db')
    if not p.is_file():return {}
    if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
    with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_media_policy' AND type='table'").fetchone():return {}
        return {rid:MediaPolicy(i,v).validate() for rid,i,v in con.execute('SELECT rule_id,image,video FROM pilot_media_policy')}


def upstream_status():
    url='https://pypi.org/pypi/'+f.PACKAGE+'/json'
    f.validate_url(url,'pypi.org')
    with urllib.request.build_opener(f.NoRedirect).open(url,timeout=20) as response:
        raw=response.read(4_000_001)
    if len(raw)>4_000_000:raise CoreError('UPSTREAM_RESPONSE_TOO_LARGE')
    latest=json.loads(raw)['info']['version']
    if not isinstance(latest,str) or not rm.VER.fullmatch(latest):raise CoreError('INVALID_UPSTREAM_VERSION')
    locked=f.LOCK['candidate']['version']
    return {'pypi_current':latest,'locked_candidate':locked,'different':latest!=locked,'activation_allowed':False}


def validate_layout_group(store,destination,name,layout,exclude=None):
    from collection_core import safe_name
    from r4d_archive import validate_options
    import ntpath
    if layout['legacy_layout'] or not layout['group_folder']:return
    key=ntpath.normcase(ntpath.join(destination,safe_name(layout['folder_name'] or name)))
    for other in store.list():
        if other.rule_id==exclude or other.layout is None:continue
        opt=validate_options(other.layout)
        if opt['group_folder'] and not opt['legacy_layout'] and ntpath.normcase(ntpath.join(other.destination,safe_name(opt['folder_name'] or other.display_name)))==key:
            raise CoreError('GROUP_FOLDER_COLLISION_CHOOSE_CUSTOM_NAME')

def library_presence(roots,path):
    # Overview checks presence only. Restoration still uses full verification.
    try:
        base=max((p for p in roots if path.is_relative_to(p)),key=lambda p:len(p.parts),default=None)
        if base is None or not checked(base).is_dir():return 'unavailable'
        checked(path)
        try:path.stat()
        except FileNotFoundError:return 'missing' if base.is_dir() else 'unavailable'
        return 'present'
    except (OSError,CoreError):return 'unavailable'


def purge_group(root,control,q):
    """Called only under product_service's exclusive writer lock. Never scan a directory for deletion."""
    import hashlib, uuid
    from collection_core import digest
    from r4e4_events import run_dir
    from r4d_maintenance import historical_roots
    root,pilot=safe_root(root)
    store=RuleStore(root)
    r=get_rule(store,q)
    same=[x for x in store.list(True) if (x.account,x.chat)==(r.account,r.chat)]
    if any(not x.deleted and x.rule_id!=r.rule_id for x in same):
        raise CoreError('GROUP_HAS_OTHER_ACTIVE_RULES')
    ids=tuple(sorted(x.rule_id for x in same))
    marks='('+','.join('?' for _ in ids)+')'
    roots={x.rule_id:historical_roots(root,x) for x in same}
    paths={'main':checked(root/'data'/'state.db'),'ctl':checked(control)}
    db=checked(pilot/'configured.db')
    if db.exists():
        if checked(pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
        paths['arc']=db
    if not all(x.is_file() for x in paths.values()):raise CoreError('DATABASE_UNAVAILABLE')
    files={}
    protected=set()
    candidates=[]
    skipped=[]
    archive=0
    statements=[]
    journals=[]
    tasks=[]
    with closing(sqlite3.connect(paths['main'])) as c:
        c.execute('PRAGMA foreign_keys=ON')
        for alias,path in paths.items():
            if alias!='main':c.execute('ATTACH DATABASE ? AS '+alias,(str(path),))
        c.execute('BEGIN IMMEDIATE')
        if c.execute("select 1 from ctl.tasks where state in ('queued','running','cancel_requested')").fetchone():
            raise CoreError('TASK_ACTIVE')
        def remove(table,key='rule_id'):
            statements.append(('DELETE FROM '+table+' WHERE '+key+' IN '+marks,ids))
        def candidate(owner,path,h,internal=False):
            p=Path(path)
            if owner not in ids:protected.add(p.resolve())
            else:candidates.append((owner,p,h,internal))
        if 'arc' in paths:
            tables={t for t, in c.execute("select name from arc.sqlite_master where type='table'")}
            for table in ('r4d_publications','r4d_publication_events'):
                if table in tables:
                    for owner,path,h in c.execute("select rule_id,path,digest from arc."+table+" where state='saved'"):
                        candidate(owner,path,h)
            if 'blobs' in tables:
                for owner,path,h in c.execute('select rule_id,path,digest from arc.blobs'):
                    candidate(owner,pilot/path,h,True)
            if 'r4d_reorg_tasks' in tables:
                if c.execute("select 1 from arc.r4d_reorg_tasks where state in ('pending','running','paused')").fetchone():
                    raise CoreError('REORG_TASK_ALREADY_ACTIVE')
                if {'r4d_retired_copies','r4d_reorg_steps'}<=tables:
                    for owner,path,body in c.execute("select t.rule_id,k.retained_path,s.body from arc.r4d_retired_copies k join arc.r4d_reorg_steps s using(task_id,ordinal) join arc.r4d_reorg_tasks t on t.id=k.task_id where k.retained_path<>''"):
                        candidate(owner,path,json.loads(body)['digest'])
                for t in ('r4d_retired_copies','r4d_reorg_steps'):
                    if t in tables:statements.append(('delete from arc.'+t+' where task_id in (select id from arc.r4d_reorg_tasks where rule_id in '+marks+')',ids))
            for table in ('r4d_reorg_tasks','r4d_publication_events','r4d_publications','r4d_restore_exclusions','r4d_recovery_attempts','r4e_legacy_evidence','r4d_source_versions','retry_schedule','media_versions','observed_messages','pilot_runs','pilot_media_policy','items','blobs','rule_bindings','rules'):
                if table in tables:remove('arc.'+table,'id' if table in ('rule_bindings','rules') else 'rule_id')
        for owner,p,h,internal in candidates:
            if p in files:continue
            p=checked(p)
            bases=(pilot/'archive'/owner,) if internal else roots[owner]
            if not any(p.is_relative_to(b) and p.resolve().is_relative_to(b.resolve()) and b.is_dir() for b in bases):
                raise CoreError('GROUP_PATH_OFFLINE_OR_UNSAFE')
            try:p.stat()
            except FileNotFoundError:continue
            if p.resolve() in protected or not p.is_file() or p.stat().st_nlink!=1 or digest(p)!=h:
                skipped.append(str(p));continue
            files[p]=h
            archive+=int(internal)
        for t in ('scan_state','pending_media','archive_records'):remove('main.'+t)
        statements.append(('DELETE FROM main.media_records WHERE account_id=? AND chat_id=? AND NOT EXISTS (SELECT 1 FROM main.pending_media WHERE account_id=? AND chat_id=?)',(r.account,r.chat)*2))
        for t in ('group_rule_history','group_rules'):remove('main.'+t,'id')
        for tid,body in c.execute('select id,body from ctl.task_snapshots order by id'):
            snap=json.loads(body)
            rules=snap['rules']
            keep=[i for i,x in enumerate(rules,1) if x['rule_id'] not in ids]
            if len(keep)==len(rules):continue
            tasks.append((tid,keep))
            folder=run_dir(root,tid)
            if not keep:
                for table in ('task_snapshots','tasks'):
                    statements.append(('delete from ctl.'+table+' where id=?',(tid,)))
            else:
                snap['rules']=[rules[i-1] for i in keep]
                statements.append(('update ctl.task_snapshots set body=? where id=?',(json.dumps(snap,ensure_ascii=False),tid)))
            for name in ('events.db','report.json'):
                p=checked(folder/name)
                if p.is_file():
                    if p.stat().st_nlink!=1:raise CoreError('UNSAFE_JOURNAL')
                    if name=='events.db' and any(Path(str(p)+suffix).exists() for suffix in ('-wal','-journal','-shm')):
                        raise CoreError('TASK_ACTIVE')
                    journals.append((p,keep,tid,digest(p)))
        plan=dict(ids=ids,revision=r.revision,files=[(str(p),h) for p,h in files.items()],tasks=tasks,skipped=sorted(set(skipped)),journals=[h for _,_,_,h in journals])
        token=hashlib.sha256(json.dumps(plan,sort_keys=True).encode()).hexdigest()
        if q.get('mode')=='preview':
            return dict(token=token,count=len(files),archive=archive,tasks=len(tasks),skipped=len(plan['skipped']),paths=[str(x) for x in list(files)[:100]],protected=plan['skipped'][:20])
        if q.get('mode')!='deep' or q.get('approved') is not True or q.get('token')!=token:
            raise CoreError('DELETE_PREVIEW_CHANGED')
        nonce=uuid.uuid4().hex
        backup=checked(root/'data'/'reset-backups'/nonce)
        backup.mkdir(parents=True)
        for alias,path in paths.items():
            with closing(sqlite3.connect(path)) as src,closing(sqlite3.connect(backup/(alias+'.db'))) as dst:
                src.backup(dst)
                if dst.execute('pragma quick_check').fetchone()!=('ok',):raise CoreError('BACKUP_FAILED')
        moved=[]
        manifest=backup/'plan.json'
        staged=[p for p,_,_,_ in journals]+list(files)
        plan['moves']=[[str(p),str(p.with_name('.wmf-reset-'+nonce+'-'+str(i)))] for i,p in enumerate(staged)]
        manifest.write_text(json.dumps(plan,ensure_ascii=False),encoding='utf8')
        def stage(p,h):
            tmp=checked(p.with_name('.wmf-reset-'+nonce+'-'+str(len(moved))))
            if checked(p).stat().st_nlink!=1 or digest(p)!=h or tmp.exists():raise CoreError('DELETE_PREVIEW_CHANGED')
            p.rename(tmp)
            moved.append((p,tmp))
        try:
            for p,keep,tid,h in journals:
                stage(p,h)
                old=moved[-1][1]
                if not keep:continue
                if p.name=='events.db':
                    with closing(sqlite3.connect(old)) as src,closing(sqlite3.connect(p)) as dst,dst:
                        src.backup(dst)
                        if dst.execute('select run_id from journal_identity').fetchone()!=(tid,):raise CoreError('INVALID_JOURNAL')
                        for seq,body in dst.execute('select seq,body from events').fetchall():
                            e=json.loads(body)
                            i=e.get('rule_index')
                            if i is not None and i not in keep:
                                dst.execute('delete from events where seq=?',(seq,));continue
                            if i is not None:e['rule_index']=keep.index(i)+1
                            if e.get('rule_count') is not None:e['rule_count']=len(keep)
                            if 'executed_rules' in e:e['executed_rules']=sum(j<=e['executed_rules'] for j in keep)
                            dst.execute('update events set body=? where seq=?',(json.dumps(e),seq))
                else:
                    data=json.loads(old.read_text(encoding='utf-8-sig'))
                    pilot_data=data.get('pilot') or {}
                    if 'rules' in pilot_data:
                        pilot_data['rules']=[x for i,x in enumerate(pilot_data['rules'],1) if i in keep]
                        pilot_data.update(rule_count=len(keep),executed_rules=len(pilot_data['rules']))
                    data.pop('progress',None);data.pop('diagnostics',None)
                    with p.open('x',encoding='utf8') as out:json.dump(data,out)
            for p,h in files.items():stage(p,h)
            for p,tmp in moved:
                if p in files and digest(tmp)!=files[p]:raise CoreError('DELETE_PREVIEW_CHANGED')
            for sql,args in statements:c.execute(sql,args)
            c.commit()
        except Exception:
            c.rollback()
            for p,tmp in reversed(moved):
                if p.exists() and p in files:continue
                tmp.replace(p)
            raise
        remaining=0
        for _,tmp in moved:
            try:
                if tmp in files:raise CoreError('UNSAFE_PATH')
                checked(tmp).unlink()
            except (CoreError,OSError):remaining+=1
        return dict(count=len(files),remaining=remaining,skipped=len(plan['skipped']),backup=str(backup))


def copy_naming(store,q):
    """Preview or atomically save just the selected naming fields. No archive writes."""
    from dataclasses import replace
    from rule_store import GroupRule
    from r4d_archive import validate_options
    from r4d_maintenance import layout_preview
    apply=q['command']=='naming_apply'
    if apply and q.get('approved') is not True:raise CoreError('RULE_EDIT_APPROVAL_REQUIRED')
    targets=q.get('targets')
    if not isinstance(targets,list) or not targets or type(q.get('details')) is not bool:raise CoreError('INVALID_REQUEST')
    if not isinstance(q.get('layout'),dict):raise CoreError('INVALID_LAYOUT_OPTIONS')
    draft=validate_options(q['layout'])
    if draft['legacy_layout']:raise CoreError('NAMING_LEGACY')
    fields={'image_template','video_template','album_sep','subject_join','name_join'}
    if q['details']:
        fields.update(('subjects','origin_date','topic_before','topic_override','topic_after'))
    with f.database(store.root) as c,c:
        c.execute('BEGIN IMMEDIATE' if apply else 'BEGIN')
        def current(ref):
            if not isinstance(ref,dict) or not isinstance(ref.get('rule_id'),str) or type(ref.get('revision')) is not int:
                raise CoreError('INVALID_REQUEST')
            row=c.execute('SELECT body FROM group_rules WHERE id=? AND revision=? AND deleted=0',
                          (ref['rule_id'],ref['revision'])).fetchone()
            if not row:raise CoreError('RULE_REVISION_CONFLICT')
            return GroupRule.from_dict(json.loads(row[0]))
        source=current(q)
        seen={source.rule_id}
        updates=[]
        preview=[]
        for ref in targets:
            rule=current(ref)
            if rule.account!=source.account or rule.rule_id in seen:raise CoreError('INVALID_NAMING_TARGET')
            seen.add(rule.rule_id)
            if rule.layout is None or rule.layout.get('legacy_layout'):raise CoreError('NAMING_LEGACY')
            merged=dict(rule.layout)
            for field in fields:
                if field in draft:merged[field]=draft[field]
                else:merged.pop(field,None)
            try:
                layout=validate_options(merged)
                paths=layout_preview(rule,layout)['paths'][:2]
            except CoreError as exc:
                if str(exc)=='INVALID_LAYOUT_OPTIONS':raise CoreError('NAMING_NEEDS_DATES') from exc
                raise
            changed=layout!=validate_options(rule.layout)
            if changed:updates.append((rule,replace(rule,layout=layout,revision=rule.revision+1)))
            preview.append(dict(id=rule.rule_id,revision=rule.revision+int(apply and changed),name=rule.display_name,files=[Path(p).name for p in paths],changed=changed))
        if apply:
            for old,new in updates:
                # The normal revision history is the recovery copy. Fail closed if it is missing.
                saved=c.execute('SELECT body FROM group_rule_history WHERE id=? AND revision=?',
                                (old.rule_id,old.revision)).fetchone()
                if not saved or GroupRule.from_dict(json.loads(saved[0]))!=old:raise CoreError('RULE_HISTORY_MISSING')
                new.validate()
                store._save(c,new,False)
        return dict(rows=preview,changed=len(updates))


def local(root,pilot,q):
    store=RuleStore(root);cmd=q['command']
    if cmd in ('rename_preview','rename_apply'):
        from batch_rename import run
        return run(store,pilot,q)
    if cmd in ('naming_preview','naming_apply'):return copy_naming(store,q)
    if cmd=='upstream_status':return upstream_status()
    if cmd in ('defaults_get','defaults_set'):
        from r4d_archive import validate_options
        if cmd=='defaults_set':
            if q.get('approved') is not True:raise CoreError('RULE_EDIT_APPROVAL_REQUIRED')
            layout=validate_options(q.get('layout'))
            if layout['legacy_layout'] or layout['folder_name']:raise CoreError('INVALID_DEFAULT_LAYOUT')
            with f.database(root) as c,c:
                c.execute('CREATE TABLE IF NOT EXISTS r4d_rule_defaults(id INTEGER PRIMARY KEY CHECK(id=1),body TEXT NOT NULL)')
                c.execute('INSERT OR REPLACE INTO r4d_rule_defaults VALUES(1,?)',(json.dumps(layout,ensure_ascii=False),))
            return layout
        with f.database(root) as c:
            row=c.execute('SELECT body FROM r4d_rule_defaults WHERE id=1').fetchone() if c.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_rule_defaults'").fetchone() else None
        from r4d_archive import NEW_MEDIA_TEMPLATE
        return validate_options(json.loads(row[0]) if row else dict(image_template=NEW_MEDIA_TEMPLATE,video_template=NEW_MEDIA_TEMPLATE))
    if cmd in ('backup_preview','backup_apply'):
        from manual_intake import backup_intake
        return backup_intake(root,pilot,get_rule(store,q),q)
    if cmd=='set_video_handled':
        from manual_intake import set_video_handled
        return set_video_handled(pilot,get_rule(store,q),q)
    if cmd in ('manual_list','manual_preview','manual_apply'):
        from manual_intake import intake
        return intake(root,pilot,get_rule(store,q),q)
    if cmd=='quality_overview':
        r=get_rule(store,q);db=checked(pilot/'configured.db')
        if not db.is_file():return {'pending':[],'archived':[]}
        if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
            return {'pending':[{'reason':reason or 'UNKNOWN','count':n} for reason,n in c.execute("SELECT reason,count(*) FROM items WHERE rule_id=? AND state='pending' GROUP BY reason ORDER BY reason",(r.rule_id,))], 'archived':[{'quality':quality or 'UNKNOWN','count':n} for quality,n in c.execute("SELECT quality,count(*) FROM items WHERE rule_id=? AND state='archived' GROUP BY quality ORDER BY quality",(r.rule_id,))]}
    if cmd=='draft_preview':
        from rule_store import GroupRule
        from r4d_maintenance import layout_preview
        fields=q.get('fields')
        if not isinstance(fields,dict) or set(fields)-{'display_name','destination','kinds','by_sender','start_date','end_date','layout','quality_override'}:raise CoreError('INVALID_RULE_FIELDS')
        r=GroupRule.from_dict(dict(fields,rule_id='preview',account='preview',chat='preview@chatroom'))
        return layout_preview(r,r.layout,selected_only=True)

    if cmd=='list':
        ps=policy_rows(pilot)
        rules=[dict(r.as_dict(),media_policy=vars(effective_policy(r,ps.get(r.rule_id)))) for r in store.list()]
        if q.get('library') is True:
            library_counts(root,pilot,rules)
        return rules
    if cmd in ('layout_edit','rule_config'):
        from r4d_archive import validate_options
        r=get_rule(store,q)
        if q.get('approved') is not True:raise CoreError('RULE_EDIT_APPROVAL_REQUIRED')
        layout=validate_options(q.get('layout'))
        changes={'layout':layout}
        if cmd=='rule_config':
            policy=q.get('quality_override')
            if not isinstance(policy,dict) or set(policy)!={'image','video'}:raise CoreError('INVALID_MEDIA_POLICY')
            changes['quality_override']=vars(MediaPolicy(**policy).validate())
        if cmd=='rule_config' and 'scope' in q:
            fields=q['scope']
            if not isinstance(fields,dict) or set(fields)-{'display_name','kinds','start_date','end_date'}:raise CoreError('INVALID_RULE_FIELDS')
            changes.update(fields)
        validate_layout_group(store,r.destination,changes.get('display_name',r.display_name),layout,r.rule_id)
        if any(k in changes for k in ('display_name','kinds','start_date','end_date')):
            from r4d_rule_edit import edit
            return edit(store,pilot,r,changes).as_dict()
        return store.edit(r.rule_id,r.revision,changes).as_dict()
    if cmd in ('layout_preview','reorg_preview','reorg_apply','reorg_start','reorg_tasks','reorg_get','reorg_step','reorg_pause','reorg_cancel','reorg_rollback','reorg_cleanup_preview','reorg_cleanup_apply','reorg_cleanup_restore','asset_batch_check','asset_missing','asset_batch_restore','legacy_resolve','asset_check','asset_exclude','asset_locate','asset_restore'):
        from r4d_maintenance import maintenance
        return maintenance(root,pilot,get_rule(store,q),q)
    if cmd=='records':
        from r4d_archive import list_records
        return list_records(pilot,get_rule(store,q),q.get('offset',0),q.get('limit',50),query=q.get('query',''),publication_filter=q.get('publication_filter','all'),sort=q.get('sort','newest'),kind_filter=q.get('kind_filter','all'))
    if cmd=='policy':
        r=get_rule(store,q)
        if q.get('approved') is not True or r.account!=q.get('account'):raise CoreError('RULE_EDIT_APPROVAL_REQUIRED')
        p=MediaPolicy(q.get('image'),q.get('video')).validate()
        return store.edit(r.rule_id,r.revision,{'quality_override':vars(p)}).as_dict()
    if cmd=='toggle':
        r=get_rule(store,q)
        if type(q.get('enabled')) is not bool:raise CoreError('INVALID_ENABLED')
        return store.edit(r.rule_id,r.revision,{'enabled':q['enabled']}).as_dict()
    if cmd=='delete':
        r=get_rule(store,q)
        if 'mode' in q:raise CoreError('GROUP_RESET_REQUIRES_SERVICE')
        if q.get('approved') is not True:raise CoreError('DELETE_APPROVAL_REQUIRED')
        return store.delete(r.rule_id,r.revision).as_dict()
    if cmd in ('legacy_backfill_preview','legacy_backfill_apply'):
        from r4e_legacy import backfill
        return backfill(root,pilot,get_rule(store,q),q)
    if cmd in ('open','open_locations'):
        from r4e_legacy import locations
        r=get_rule(store,q);choices=locations(root,pilot,r)
        if cmd=='open_locations':return choices
        path=q.get('path')
        if path is None and len(choices)==1:path=choices[0]['path']
        if path not in [x['path'] for x in choices]:raise CoreError('CHOOSE_EXISTING_GROUP_DIRECTORY')
        if os.name!='nt':raise CoreError('WINDOWS_REQUIRED')
        os.startfile(path);return {'opened':True,'path':path}
    if cmd=='destination_change':
        from destination_migration import change_destination
        from filesystem_probe import probe
        r=get_rule(store,q)
        if q.get('approved') is not True:raise CoreError('MIGRATION_APPROVAL_REQUIRED')
        target=checked(q.get('destination',''))
        if not target.is_dir() or overlap(target,root):raise CoreError('INVALID_MIGRATION_TARGET')
        if probe(target)['status']!='SUPPORTED_SAMPLE':raise CoreError('TARGET_UNSUPPORTED')
        if r.layout is not None:
            from r4d_archive import validate_options
            validate_layout_group(store,str(target),r.display_name,validate_options(r.layout),r.rule_id)
        # A rule with no archive binding can be edited directly; existing archives use historical rebind.
        bound=False;db=checked(pilot/'configured.db')
        if db.is_file():
            if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
            with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
                bound=c.execute('SELECT 1 FROM rule_bindings WHERE id=?',(r.rule_id,)).fetchone() is not None
        if bound:new,state=change_destination(root,pilot,r,str(target),approved=True)
        else:new,state=store.edit(r.rule_id,r.revision,{'destination':str(target)}),'UNBOUND_RULE_UPDATED'
        return {'binding':state,'rule':new.as_dict(),'old_files_retained':True}
    if cmd=='migrate':raise CoreError('USE_R4D_DESTINATION_CHANGE')
    raise CoreError('UNSUPPORTED_COMMAND')


def pending_target(pilot,rule,q):
    """Use the exact observed identity for context-only navigation, never a file."""
    if rule.account!=q.get('account') or q.get('digest')!='':
        raise CoreError('RULE_IDENTITY_MISMATCH')
    db=checked(pilot/'configured.db')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        row=c.execute("""SELECT i.shard,i.local_id,i.seq,o.body FROM items i JOIN observed_messages o
            USING(rule_id,account,chat,shard,local_id)
            WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.shard=? AND i.local_id=? AND i.seq=?
            AND i.state='pending'""",
            (rule.rule_id,rule.account,rule.chat,q.get('shard'),q.get('local_id'),q.get('seq'))).fetchone()
    if not row:raise CoreError('RULE_IDENTITY_MISMATCH')
    source=json.loads(row[3])
    if tuple(source.get(k) for k in ('account','chat','shard','local_id','sort_seq'))!=(rule.account,rule.chat,*row[:3]) or not source.get('create_time'):
        raise CoreError('RULE_IDENTITY_MISMATCH')
    return row[:3],{k:source.get(k) for k in ('kind','sender','create_time')}

def archived_target(pilot,rule,q):
    """Bind the requested digest to this exact saved message before accessing WeChat."""
    if rule.account!=q.get('account') or not re.fullmatch('[0-9a-f]{64}',q.get('digest','')):
        raise CoreError('RULE_IDENTITY_MISMATCH')
    db=checked(pilot/'configured.db')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        row=c.execute("""SELECT i.shard,i.local_id,i.seq,v.body FROM items i JOIN r4d_source_versions v
            USING(rule_id,account,chat,shard,local_id)
            WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.shard=? AND i.local_id=? AND i.seq=?
            AND v.digest=? AND ((i.state='archived' AND i.digest=v.digest) OR
            (i.state='linked' AND i.quality=v.quality) OR
            (i.state='pending' AND i.reason='MERGED_MEDIA_NOT_DOWNLOADED' AND v.quality='attachment_forward_links_verified'))""",
            (rule.rule_id,rule.account,rule.chat,q.get('shard'),q.get('local_id'),q.get('seq'),q['digest'])).fetchone()
        if not row:raise CoreError('RULE_IDENTITY_MISMATCH')
        from full_media import FORWARDED_GROUP
        source=json.loads(row[3])
        if source.get('forward_entries'):
            others=c.execute("""SELECT body FROM r4d_source_versions
                WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND quality=?""",
                (rule.rule_id,rule.account,rule.chat,row[0],row[1],FORWARDED_GROUP))
            source['review_siblings']=[entry for body, in others for entry in json.loads(body).get('forward_entries',[])]
    return row[:3],source

def review_file(pilot,rule,q,source):
    from r4d_archive import publication,local_state
    from full_media import FORWARDED_FILE
    h=q['digest']
    with closing(sqlite3.connect(checked(pilot/'configured.db').as_uri()+'?mode=ro',uri=True)) as c:
        pub=publication(c,rule.rule_id,h)
        if not pub or pub[3]!='saved':return None
        rows=c.execute("""SELECT i.shard,i.local_id,i.quality,v.digest,json_extract(v.body,'$.original_name')
            FROM items i JOIN r4d_source_versions v USING(rule_id,account,chat,shard,local_id,digest)
            WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.state='archived'
            AND json_extract(v.body,'$.kind')=?""",(rule.rule_id,rule.account,rule.chat,source.get('kind')))
        name=source.get('original_name')
        matches={(s,str(i)) for s,i,quality,d,n in rows if quality!=FORWARDED_FILE and
                 (h==d or (name and n and n.casefold()==name.casefold()))}
    if matches!={(q['shard'],str(q['local_id']))}:return None
    path=checked(Path(pub[0]))
    if local_state(checked(Path(rule.destination)),path,h,pub[2])!='present':return None
    return path

def review_context(pilot,rule,history,target):
    """Resolve contiguous neighbours by full identity, never by a shared filename."""
    from full_media import FORWARDED_FILE,FORWARDED_GROUP
    from r4d_archive import publication,local_state
    result={}
    with closing(sqlite3.connect(checked(pilot/'configured.db').as_uri()+'?mode=ro',uri=True)) as c:
        for delta in (0,-1,-2,-3,-4,1,2,3,4):
            i=target+delta
            if not 0<=i<len(history) or (abs(delta)>1 and delta-(1 if delta>0 else -1) not in result):continue
            msg=history[i]
            if not msg.get('sender_username') or msg['sender_username']!=history[target].get('sender_username'):continue
            record=c.execute("""SELECT i.quality,i.digest,v.body FROM items i JOIN r4d_source_versions v
                USING(rule_id,account,chat,shard,local_id,quality)
                WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.shard=? AND i.local_id=? AND i.seq=?
                AND ((i.state='archived' AND i.digest=v.digest) OR i.state='linked') LIMIT 1""",
                (rule.rule_id,rule.account,rule.chat,msg.get('shard'),msg.get('local_id'),msg.get('sort_seq'))).fetchone()
            if not record:continue
            quality,digest,body=record
            src=json.loads(body)
            if not src.get('create_time') or src['create_time']!=msg.get('create_time') or src.get('sender')!=msg['sender_username']:continue
            if quality in (FORWARDED_FILE,FORWARDED_GROUP):
                kind,path='forward',None
            else:
                pub=publication(c,rule.rule_id,digest)
                if not pub or pub[3]!='saved':continue
                path=checked(Path(pub[0]))
                if local_state(checked(Path(rule.destination)),path,digest,pub[2])!='present':continue
                kind=src['kind'] if src['kind'] in ('image','video') else 'card'
            result[delta]=(kind,path,src['create_time'],digest)
    return result

def inventory_profiles(root,accounts):
    """Read only the display cache, never use a nickname for account selection."""
    path=root/'work'/'account-names.sqlite3'
    if not path.is_file() or path.is_symlink():return accounts
    try:
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
            for a in accounts:
                row=db.execute('SELECT nickname FROM profiles WHERE account=? AND wxid=?',
                               (a['account'],a['wxid'])).fetchone()
                if row is not None:a['cached_name']=row[0]
    except (OSError,sqlite3.Error):
        pass
    return accounts


def remember_profile(root,account,name):
    """Separate per-root cache. Publish a complete SQLite snapshot under the bridge mutex."""
    path=root/'work'/'account-names.sqlite3'
    try:
        with tempfile.TemporaryDirectory(dir=path.parent,prefix='profile-') as tmp:
            new=Path(tmp)/'names.sqlite3'
            with closing(sqlite3.connect(new)) as db:
                if path.is_symlink():return False
                if path.exists():
                    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)) as old:
                        old.backup(db)
                db.execute('CREATE TABLE IF NOT EXISTS profiles(account TEXT,wxid TEXT,nickname TEXT NOT NULL,PRIMARY KEY(account,wxid))')
                db.execute('INSERT INTO profiles VALUES(?,?,?) ON CONFLICT(account,wxid) DO UPDATE SET nickname=excluded.nickname WHERE excluded.nickname<>?',(account['account'],account['wxid'],name,''))
                db.commit()
            if path.exists():
                backup=Path(tmp)/'previous'
                os.link(path,backup)
                os.replace(backup,path.with_suffix('.previous.sqlite3'))
            os.replace(new,path)
        return True
    except (OSError,sqlite3.Error):
        return False


def live(root,pilot,q):
    rm.require_windows()
    if q.get('approved') is not True:raise CoreError('ACCOUNT_ACCESS_APPROVAL_REQUIRED')
    if not rm.reviewed_version(importlib.metadata.version(f.PACKAGE)):raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    if q['command']=='locate_message':
        rule=get_rule(RuleStore(root),q)
        pending_review=q.get("pending_review") is True
        key,record=(pending_target if pending_review else archived_target)(pilot,rule,q)
    WeChatDB,list_accounts,MediaDownloader,source=rm.provider_api()
    with diagnostic_scope([],source),quiet_upstream():
        accounts=Adapter.accounts(list_accounts)
        if q['command']=='accounts': return inventory_profiles(root,accounts) if q.get('profiles') is True else accounts
        account=next((a for a in accounts if a['account']==q.get('account')),None)
        if not account:raise CoreError('SAVED_ACCOUNT_UNAVAILABLE')
        with tempfile.TemporaryDirectory(prefix='s4-discovery-',dir=root/'work') as work:
            if q['command']=='account_profile':
                try:
                    db=call(WeChatDB,account=account['account'],workdir=work)
                    name=Adapter(account['account'],db).account_nickname(account['wxid'])
                except AdapterError:
                    if q.get('automatic') is not True:raise
                    name=''
                saved=q.get('cache') is True and remember_profile(root,account,name)
                return {'nickname':name,'saved':saved}
            db=call(WeChatDB,account=account['account'],workdir=work)
            adapter=Adapter(account['account'],db)
            adapter.verify_account(account['wxid'])
            if q['command']=='locate_message':
                from scan_cli import OriginalFetch,locate_review
                adapter.media=MediaDownloader  # only static preview and scroll helpers, no extraction
                guard=OriginalFetch(adapter,rule,account,accounts,adapter.discover_groups()['groups'],{},None)
                return {'state':locate_review(guard,key,record,lambda:None if pending_review else review_file(pilot,rule,q,record),q.get('previous_seq'),
                                              lambda history,index:review_context(pilot,rule,history,index),pending_review=pending_review)}
            if q['command']=='groups':return adapter.discover_groups()['groups']
            store=RuleStore(root)
            if q['command']=='create':
                groups=adapter.discover_groups()['groups'];g=next((g for g in groups if g['chat']==q.get('chat')),None)
                if not g:raise CoreError('SAVED_GROUP_NOT_DISCOVERED')
                if any(r.account==account['account'] and r.chat==g['chat'] for r in store.list()):raise CoreError('RULE_ALREADY_EXISTS')
                # New rules retain strict defaults; change media policy explicitly after creation.
                allowed={'display_name','destination','kinds','by_sender','start_date','end_date','layout','quality_override'}
                fields=q.get('fields')
                if not isinstance(fields,dict) or set(fields)-allowed:raise CoreError('INVALID_RULE_FIELDS')
                target=checked(Path(fields['destination']))
                if not target.is_dir() or (overlap(target,root) and target.resolve()!=(pilot/'archive').resolve()):raise CoreError('INVALID_PUBLISH_ROOT')
                if 'layout' in fields:
                    from r4d_archive import validate_options
                    fields['layout']=validate_options(fields['layout'])
                    validate_layout_group(store,fields['destination'],fields['display_name'],fields['layout'])
                r=store.create(dict(fields,account=account['account'],chat=g['chat']))
                return r.as_dict()
            if q['command']=='asset_recollect':
                from r4d_maintenance import recollect_exact
                from full_media import extract_media, local_image_reader
                import shutil
                # MediaDownloader is supplied by the verified provider.
                r=get_rule(store,q)
                if r.account!=account['account']:raise CoreError('ACCOUNT_MISMATCH')
                if not any(g['chat']==r.chat for g in adapter.discover_groups()['groups']):raise CoreError('SAVED_GROUP_NOT_DISCOVERED')
                adapter.media=call(local_image_reader(MediaDownloader),db,save_dir=str(pilot/'staging'),image_key_scan_timeout=30)
                policy=effective_policy(r,policy_rows(pilot).get(r.rule_id))
                def read(m,stage,**tier):
                    return extract_media(adapter,m,stage,policy,ffmpeg=shutil.which('ffmpeg'),ffprobe=shutil.which('ffprobe'),**tier)
                return recollect_exact(root,pilot,r,q,read,image_extract=read)
            if q['command']=='policy':
                r=get_rule(store,q)
                if r.account!=account['account']:raise CoreError('ACCOUNT_MISMATCH')
                policy=MediaPolicy(q.get('image'),q.get('video')).validate()
                collector=FullMediaCollector(pilot,r,account['wxid'])
                try:collector.save_policy(policy)
                finally:collector.close()
                return vars(policy)
    raise CoreError('UNSUPPORTED_COMMAND')


def dispatch(root,q,child=False):
    if not isinstance(q,dict) or not isinstance(q.get('command'),str):raise CoreError('INVALID_REQUEST')
    root,pilot=safe_root(root)
    cmd=q['command']; live_commands={'accounts','account_profile','locate_message','groups','create','asset_recollect'}
    if child:
        if cmd not in live_commands:raise CoreError('INVALID_CHILD_COMMAND')
        return live(root,pilot,q)
    with rm.mutex(root) as base:
        if cmd not in live_commands:return local(root,pilot,q)
        if q.get('approved') is not True:raise CoreError('ACCOUNT_ACCESS_APPROVAL_REQUIRED')
        rm.require_windows();key=rm.pointer(base)['active']
        if key is None:raise f.Blocked('SELECT_INTEGRATION_CANDIDATE_FIRST')
        rm.ready(base,key);folder=rm.candidate_path(base,key)
        code='import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("product_bridge",run_name="__main__")'
        p=subprocess.run([str(rm.python_at(folder)),'-I','-B','-X','utf8','-c',code,str(Path(__file__).parent),'--child','--root',str(root)],input=json.dumps(q,ensure_ascii=True).encode('ascii'),stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=rm.safe_env(),cwd=folder,timeout=180,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:out=json.loads(p.stdout)
        except ValueError:raise CoreError('BRIDGE_CHILD_INVALID_RESPONSE') from None
        if p.returncode!=0 or out.get('status')!='OK':raise CoreError(out.get('reason','BRIDGE_CHILD_FAILED'))
        return out['data']


def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));p.add_argument('--child',action='store_true');a=p.parse_args()
    try:
        q=json.loads(sys.stdin.read(262145));data=dispatch(a.root,q,a.child);result={'status':'OK','data':data};rc=0
    except (CoreError,f.Blocked,AdapterError) as e:
        result={'status':'BLOCKED','reason':str(e) if re.fullmatch('[A-Z0-9_]+',str(e)) else 'BRIDGE_BLOCKED'};rc=2
    except Exception as e:result={'status':'ERROR','reason':type(e).__name__};rc=1
    print(json.dumps(result,ensure_ascii=True),flush=True);return rc
if __name__=='__main__':sys.exit(main())
