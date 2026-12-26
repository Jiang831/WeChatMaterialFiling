"""R4-C local service. Invoked only by trusted desktop host; not an IPC server."""
import argparse, contextlib, hashlib, json, os, re, sqlite3, subprocess, sys, uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
import foundation as f
import runtime_manager as rm
from full_media_cli import safe_root
from product_bridge import dispatch, policy_rows, upstream_status
from full_media import effective_policy, MediaPolicy
from rule_store import GroupRule
from target_publish import checked
from product_plan import validate_plan
from rule_store import RuleStore
from collection_core import CoreError
from r4d_archive import validate_options
from r4e4_events import Journal, run_dir, captured_logs

VERSION='S4-R4-D-DEV4'
PROTOCOL='wmf.product.v1'
ACTIVE=('queued','running','cancel_requested')

def now(): return datetime.now(timezone.utc).isoformat()
def digest(obj): return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':'),ensure_ascii=True).encode()).hexdigest()
def uid(x):
    if not isinstance(x,str) or not re.fullmatch(r'[0-9a-f]{32}',x): raise CoreError('INVALID_RUN_ID')
    return x

def read_rules(root):
    root,pilot=safe_root(root)
    path=checked(root/'data'/'state.db')
    with contextlib.closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='group_rules'").fetchone():return []
        records=[GroupRule.from_dict(json.loads(r[0])) for r in c.execute('SELECT body FROM group_rules WHERE deleted=0 ORDER BY id')]
    ps=policy_rows(pilot)
    return [dict(r.as_dict(),media_policy=vars(effective_policy(r,ps.get(r.rule_id)))) for r in records]

def scope(root,force=False,history_rule=None,*,all_local=False,rule_retry=False,fill=False,rule_ids=None):
    if type(force) is not bool or type(all_local) is not bool or all_local and (force or fill or (history_rule is None and not rule_ids)): raise CoreError('INVALID_MODE')
    if type(rule_retry) is not bool or rule_retry and (all_local or force or history_rule is None):raise CoreError('INVALID_MODE')
    rows=[r for r in read_rules(root) if r['enabled']]
    if rule_ids is not None:
        if (history_rule is not None or not isinstance(rule_ids,list) or not rule_ids or (force and len(rule_ids)!=1)
                or any(not isinstance(r,str) or not r for r in rule_ids)
                or len(set(rule_ids))!=len(rule_ids)):
            raise CoreError('INVALID_RULE_SELECTION')
        requested=set(rule_ids)
        rows=[r for r in rows if r['rule_id'] in requested]
        if len(rows)!=len(requested):raise CoreError('SCOPE_CHANGED_REVIEW_AGAIN')
    pages='all_local' if all_local else 20
    if history_rule is not None:
        if force or not isinstance(history_rule,str) or not history_rule:
            raise CoreError('INVALID_MODE')
        rows=[r for r in rows if r['rule_id']==history_rule]
        if len(rows)!=1:raise CoreError('HISTORY_RULE_UNAVAILABLE')
        if not rule_retry:pages='all_local' if all_local else 200
    if not rows: raise CoreError('NO_ENABLED_RULES')
    # Full stable identity and effective policy, not just mutable display name.
    mode='all_history' if all_local else 'history' if history_rule is not None else 'force' if force else 'normal'
    if rule_retry:mode='rule_retry'
    if fill:
        if force or history_rule is not None:raise CoreError('INVALID_MODE')
        mode='foreground_pending'
        rows.sort(key=lambda r:(r['account'],r['display_name'],r['rule_id']))
    body={'mode':mode,'trial_only':True,'max_pages':pages,'upgrade':force,'rules':rows,'copy':True}
    if any('image' in row.get('kinds',[]) and row['media_policy']['image']!='original_only' for row in rows):
        body['ordinary_image']='wxgf_rgb_png'
    if any('video' in row['kinds'] or 'image' in row['kinds'] for row in rows):
        body['media_evidence']='verified_source_peer_and_raw_hd1080_v2'
    if all_local:body['history_check']='scoped_metadata_index_v1'
    if force:body['video_upgrade']='local_raw_verified'
    if any('file' in row.get('kinds',[]) for row in rows):
        body['forwarded_file']='bounded_forward_references_in_rule_v2'
    plan={'approved':True,'rules':[{k:r[k] for k in ('rule_id','revision','destination','media_policy')}|{'copy':True} for r in rows],'max_pages':pages,'upgrade':force,'force':force or rule_retry}
    if fill:plan['pending_only']=True
    return digest(body),body,plan

def authorization_scope(body):
    # Keep the exact revision for challenges and execution. Reuse persisted approval only
    # for cosmetic changes within the same rule and destination, including filename templates.
    rules=[]
    for row in body['rules']:
        approved={key:value for key,value in row.items() if key not in ('display_name','revision')}
        if 'layout' in approved:
            approved['layout']={key:value for key,value in validate_options(approved['layout']).items()
                                if key not in ('image_template','video_template','prefix','origin_date','topic_before','topic_after','topic_override','subjects','name_join','subject_join','album_sep')}
        rules.append(approved)
    return digest({'authorization_version':1,'scope':body|{'rules':rules}})

class Store:
    def __init__(self,root,private=None):
        self.root,_=safe_root(root)
        if private is None:
            if os.name!='nt' or not os.environ.get('LOCALAPPDATA'): raise CoreError('WINDOWS_USER_PROFILE_REQUIRED')
            private=Path(os.environ['LOCALAPPDATA'])/'JZH'/'WMF-2.0'/'R4C'/digest(str(self.root).casefold())
        self.private=Path(private);self.private.mkdir(parents=True,exist_ok=True)
        self.db=self.private/'control.db';self.lockpath=checked(self.root/'runtime'/'r4-product-lock.db')
        with self.conn() as c:
            c.executescript('CREATE TABLE IF NOT EXISTS approvals(scope TEXT PRIMARY KEY, granted TEXT NOT NULL); CREATE TABLE IF NOT EXISTS challenges(id TEXT PRIMARY KEY, scope TEXT NOT NULL, expires TEXT NOT NULL); CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, scope TEXT NOT NULL, state TEXT NOT NULL, seq INTEGER NOT NULL, updated TEXT NOT NULL, reason TEXT, cancel INTEGER NOT NULL DEFAULT 0);')
        with self.conn() as c:
            c.execute('CREATE TABLE IF NOT EXISTS task_snapshots(id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS task_account_labels(account TEXT PRIMARY KEY, alias TEXT UNIQUE NOT NULL)')
    @contextlib.contextmanager
    def conn(self):
        with contextlib.closing(sqlite3.connect(self.db,timeout=5)) as c, c:
            c.row_factory=sqlite3.Row;yield c
    @contextlib.contextmanager
    def exclusive(self):
        with contextlib.closing(sqlite3.connect(self.lockpath,timeout=0)) as c:
            try:c.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as e:raise CoreError('TASK_CONFLICT') from e
            try:yield
            finally:c.rollback()
    def snapshot(self,rid):
        with self.conn() as c:
            r=c.execute('SELECT * FROM tasks WHERE id=?',(uid(rid),)).fetchone()
            if r is None:raise CoreError('TASK_NOT_FOUND')
            return self.describe(c,r)
    @staticmethod
    def describe(c,r):
        item=dict(r); row=c.execute('SELECT body FROM task_snapshots WHERE id=?',(item['id'],)).fetchone()
        item['snapshot']=json.loads(row[0]) if row else None
        return item
    def tasks(self):
        with self.conn() as c:return [self.describe(c,r) for r in c.execute('SELECT * FROM tasks ORDER BY updated DESC LIMIT 200')]
    def task_history(self,query,state,sort,offset,limit):
        states=(*ACTIVE,'completed','partial','blocked','failed','cancelled','interrupted')
        if (not isinstance(query,str) or len(query)>160 or state not in ('all','ended','issues',*states)
                or sort not in ('newest','oldest') or type(offset) is not int or not 0<=offset<2**31
                or type(limit) is not int or limit not in (25,50,100)):
            raise CoreError('INVALID_TASK_HISTORY_QUERY')
        query=query.strip().casefold()
        where='''FROM tasks t LEFT JOIN task_snapshots s ON s.id=t.id
                 WHERE (?='all' OR t.state=?) AND (?='' OR instr(t.id,?)>0 OR instr(datetime(t.updated,'localtime'),?)>0
                   OR EXISTS (SELECT 1 FROM json_each(s.body,'$.rules') rule
                     WHERE instr(casefold(json_extract(rule.value,'$.display_name')),?)>0))'''
        params=(state,state,query,query,query,query)
        history=state in ('ended','issues')
        if history:
            allowed="('blocked','failed','interrupted')" if state=='issues' else "('completed','partial','blocked','failed','interrupted','cancelled')"
            where=f'''FROM tasks t LEFT JOIN task_snapshots s ON s.id=t.id
                       WHERE t.state IN {allowed} AND (?='' OR EXISTS (
                       SELECT 1 FROM json_each(s.body,'$.rules') rule
                       WHERE casefold(json_extract(rule.value,'$.display_name'))=?))'''
            params=(query,query)
        order='DESC' if sort=='newest' else 'ASC'
        with self.conn() as c:
            c.create_function('casefold',1,lambda value: value.casefold() if isinstance(value,str) else '')
            c.execute('BEGIN')  # Count and results see the same task snapshot.
            total=c.execute('SELECT count(*) '+where,params).fetchone()[0]
            offset=min(offset//limit*limit,max(0,(total-1)//limit*limit))
            rows=c.execute(f'SELECT t.* {where} ORDER BY t.updated {order},t.id {order} LIMIT ? OFFSET ?',
                           (*params,limit,offset)).fetchall()
            result={'rows':[self.describe(c,row) for row in rows],'total':total,'offset':offset}
            if history:
                result['groups']=[v[0] for v in c.execute('''SELECT DISTINCT json_extract(r.value,'$.display_name') AS name
                    FROM task_snapshots s JOIN tasks t ON t.id=s.id,json_each(s.body,'$.rules') r
                    WHERE t.state IN ('completed','partial','blocked','failed','interrupted','cancelled') AND name IS NOT NULL ORDER BY name''')]
        if history:
            for item in result['rows']:
                self.history_counts(item)
        return result

    def history_counts(self,item):
        rules=(item.get('snapshot') or {}).get('rules') or []
        if not rules:return
        try:
            rid=item['id']
            data=Journal(run_dir(self.root,rid),rid).read()
            if not data['available'] or data.get('gap_detected'):return
            events=data['rules']
            saved={e.get('rule_index'):e['counts'].get('published',0) for e in events
                   if e.get('stage')=='publication_complete' and isinstance(e.get('counts'),dict)}
            if all(type(saved.get(i)) is int for i in range(1,len(rules)+1)):
                item['saved']=sum(saved[i] for i in range(1,len(rules)+1))
            item['incomplete']=any((e.get('counts') or {}).get('failed') or e.get('budget_exhausted') or
                (e.get('stage')=='rule_complete' and e.get('status') not in ('COMPLETE_OBSERVED','COMPLETE')) for e in events)
        except (CoreError,OSError,ValueError,TypeError,AttributeError,sqlite3.Error):
            return

    def progress(self,rid,after):
        task=self.snapshot(rid)
        path=run_dir(self.root,rid)
        if task['state'] not in ACTIVE and path.is_dir():self.terminal_event(rid,task['state'],task['reason'])
        data=Journal(path,rid).read(after)
        # Control DB is authoritative for terminal state, including recovery after a crash.
        return {'task':task,**data}
    def diagnostic_summary(self,rid):
        data=self.progress(rid,0);task=data['task']
        # Explicit projection: never export raw strings, paths, source IDs, names, or original logs.
        count_keys={'archived','already_archived','duplicate','recovered','excluded','skipped','pending','failed','published','already_present','history_skipped','legacy_verified','legacy_unknown','missing_needs_confirmation','changed','unavailable','outside_current_root','policy_skipped','date_scope_unverified_or_excluded','recollected_exact','recovery_failed','deferred_cooldown','deferred_budget','target_unavailable'}
        safe=[]
        for e in data['rules']:
            row={k:e[k] for k in ('seq','rule_index','rule_count','processed','total','scanned','pending_total','material_index','page','reverse_matched','index_matched','index_shards','index_passes','scan_attempts','previously_absent','history_missing','history_missing_shards','history_late','verified_identities','linked_forward_entries') if k in e and (e[k] is None or type(e[k]) is int)}
            row['stage']=e.get('stage') if e.get('stage') in ('rule_start','account_check','scan','scan_recheck','history_verify','scan_reverse','scan_restart','scan_complete','collection','item','verify','quality_upgrade','missing_recovery','missing_recovery_complete','collection_complete','publication','saved_directory','publication_complete','rule_complete') else 'unknown'
            if isinstance(e.get('counts'),dict):row['counts']={k:v for k,v in e['counts'].items() if k in count_keys and type(v) is int}
            safe.append(row)
        return {'version':'wmf.diagnostic.summary.v1','state':task['state'] if task['state'] in (*ACTIVE,'partial','completed','blocked','failed','cancelled','interrupted') else 'unknown','rule_count':len(task['snapshot']['rules']) if task['snapshot'] else None,'event_available':data['available'],'stages':safe,'production_gate':'BLOCKED'}
    def terminal_event(self,rid,state,reason):
        try:
            path=run_dir(self.root,rid)
            if path.is_dir():Journal(path,rid).emit('terminal',terminal=True,state=state,reason=reason)
        except (CoreError,OSError):pass
    def approved(self,key):
        with self.conn() as c:return c.execute('SELECT 1 FROM approvals WHERE scope=? AND granted>=?',(key,(datetime.now(timezone.utc)-timedelta(days=30)).isoformat())).fetchone() is not None
    def review(self,force,history_rule=None,*,all_local=False,rule_retry=False,fill=False,rule_ids=None):
        key,body,_=scope(self.root,force,history_rule,all_local=all_local,rule_retry=rule_retry,fill=fill,rule_ids=rule_ids)
        approved=body['mode']=='normal' and (self.approved(authorization_scope(body)) or self.approved(key))
        challenge=None
        if not approved:
            challenge=uuid.uuid4().hex
            with self.conn() as c:
                c.execute('DELETE FROM challenges WHERE expires<?',(now(),));c.execute('INSERT INTO challenges VALUES(?,?,?)',(challenge,key,(datetime.now(timezone.utc)+timedelta(minutes=10)).isoformat()))
        return {'scope_digest':key,'scope':body,'approved':approved,'challenge_id':challenge}
    def grant(self,key):
        with self.conn() as c:c.execute('INSERT OR REPLACE INTO approvals VALUES(?,?)',(key,now()))
    def reuse_approval(self,key,legacy_key):
        cutoff=(datetime.now(timezone.utc)-timedelta(days=30)).isoformat()
        with self.conn() as c:
            if c.execute('SELECT 1 FROM approvals WHERE scope=? AND granted>=?',(key,cutoff)).fetchone():
                return True
            # Preserve the old grant time and migrate only an exact, unexpired legacy match.
            return c.execute('INSERT OR REPLACE INTO approvals SELECT ?,granted FROM approvals WHERE scope=? AND granted>=?',
                             (key,legacy_key,cutoff)).rowcount==1
    def revoke(self):
        with self.conn() as c:c.execute('DELETE FROM approvals');c.execute('DELETE FROM challenges')
    def consume(self,challenge,key):
        uid(challenge)
        with self.conn() as c:
            c.execute('BEGIN IMMEDIATE');r=c.execute('DELETE FROM challenges WHERE id=? AND scope=? AND expires>=?',(challenge,key,now()))
            if r.rowcount!=1:raise CoreError('APPROVAL_CHALLENGE_INVALID')
    def recover_locked(self):
        # A surviving legacy supervisor may still hold the runtime lock.
        with rm.mutex(self.root):pass
        # Only while exclusive writer lock is held. Never restart a prior run.
        with self.conn() as c:
            ids=[r[0] for r in c.execute("SELECT id FROM tasks WHERE state IN ('queued','running','cancel_requested')")]
            c.execute("UPDATE tasks SET state='interrupted',seq=seq+1,updated=?,reason='HOST_OR_WORKER_INTERRUPTED' WHERE state IN ('queued','running','cancel_requested')",(now(),))
        for rid in ids:self.terminal_event(rid,'interrupted','HOST_OR_WORKER_INTERRUPTED')
    def recover(self):
        with self.exclusive():self.recover_locked()
    def create(self,rid,key,body=None):
        with self.conn() as c:
            started=now()
            c.execute('INSERT INTO tasks(id,scope,state,seq,updated) VALUES(?,?,?,?,?)',(uid(rid),key,'queued',1,started))
            if body is not None:
                rules=[]
                # Existing rule schema stores an account identifier, not a verified nickname.
                # Assign a stable, explicitly local label; never present it as a WeChat nickname.
                for r in body['rules']:
                    account=r['account'];label=c.execute('SELECT alias FROM task_account_labels WHERE account=?',(account,)).fetchone()
                    if label is None:
                        alias='账号 '+str(c.execute('SELECT count(*) FROM task_account_labels').fetchone()[0]+1)
                        c.execute('INSERT INTO task_account_labels VALUES(?,?)',(account,alias))
                    else:alias=label[0]
                    rules.append({k:r.get(k) for k in ('rule_id','revision','display_name','account','destination')}|{'account_alias':alias,'account_alias_source':'local_label'})
                c.execute('INSERT INTO task_snapshots VALUES(?,?)',(rid,json.dumps({'created':started,'mode':body['mode'],'max_pages':body.get('max_pages'),'rules':rules},ensure_ascii=False)))
    def transition(self,rid,state,reason=None):
        with self.conn() as c:
            c.execute('BEGIN IMMEDIATE')
            r=c.execute('SELECT state,cancel FROM tasks WHERE id=?',(uid(rid),)).fetchone()
            if not r or r['state'] not in ACTIVE:raise CoreError('INVALID_TASK_TRANSITION')
            if state=='running' and r['cancel']: state='cancel_requested'
            c.execute('UPDATE tasks SET state=?,seq=seq+1,updated=?,reason=? WHERE id=?',(state,now(),reason,rid))
    def cancel(self,rid):
        with self.conn() as c:
            c.execute('BEGIN IMMEDIATE')
            r=c.execute('SELECT state,cancel FROM tasks WHERE id=?',(uid(rid),)).fetchone()
            if not r:raise CoreError('TASK_NOT_FOUND')
            if r['state'] not in ACTIVE:raise CoreError('TASK_NOT_CANCELLABLE')
            if not r['cancel']:c.execute("UPDATE tasks SET cancel=1,state='cancel_requested',seq=seq+1,updated=? WHERE id=?",(now(),rid))
        if not r['cancel']:
            try:
                path=run_dir(self.root,rid)
                if path.is_dir():Journal(path,rid).emit('cancel_requested')
            except (OSError,CoreError):pass
        return self.snapshot(rid)
    def collect(self,rid,key,force,grant=False,runner=None,challenge=None,history_rule=None,*,all_local=False,rule_retry=False,fill=False,rule_ids=None):
        uid(rid)
        with self.exclusive():
            self.recover_locked()
            actual,body,plan=scope(self.root,force,history_rule,all_local=all_local,rule_retry=rule_retry,fill=fill,rule_ids=rule_ids)
            if actual!=key:raise CoreError('SCOPE_CHANGED_REVIEW_AGAIN')
            validate_plan(RuleStore(self.root),plan)
            authorization=authorization_scope(body)
            # grant is an explicit trusted desktop confirmation, never available on named pipe.
            if (fill or all_local or history_rule is not None) and (not grant or challenge is None):raise CoreError('NEED_APPROVAL')
            if not grant and (force or not self.reuse_approval(authorization,key)):raise CoreError('NEED_APPROVAL')
            if challenge is not None:self.consume(challenge,key)
            if grant and body['mode']=='normal':self.grant(authorization)
            self.create(rid,key,body);self.transition(rid,'running')
            try:
                result=(runner or self.run_legacy)(rid,plan)
                state,reason=result
                self.transition(rid,state,reason)
            except Exception as e:
                self.transition(rid,'failed',type(e).__name__)
            item=self.snapshot(rid);self.terminal_event(rid,item['state'],item['reason']);return item
    def run_legacy(self,rid,plan):
        # Same process group; legacy runtime mutex protects integration selection.
        base=self.root/'logs'/'runs'
        if base.is_symlink() or (hasattr(base,'is_junction') and base.is_junction()) or not base.resolve().is_relative_to(self.root/'logs'):raise CoreError('UNSAFE_RUN_DIRECTORY')
        path=base/uid(rid)
        path.mkdir(parents=True,exist_ok=False)
        Journal(path,rid).emit('runtime_precheck')
        cancel_path=path/'cancel.request'
        # Worker checks cancellation at safe boundaries; monitor via separate thread.
        import threading
        stop=threading.Event()
        def watch():
            while not stop.is_set():
                try:
                    if self.snapshot(rid)['cancel']:
                        cancel_path.touch();return
                except (OSError,sqlite3.Error):pass
                stop.wait(.25)
        t=threading.Thread(target=watch,daemon=True);t.start()
        try:
            with captured_logs(path) as (out,err):
                p=subprocess.run([sys.executable,'-u',str(Path(__file__).with_name('closure_cli.py')),'--root',str(self.root),'--plan-stdin','--run-id',rid,'--r4-run'],input=json.dumps(plan).encode('ascii'),stdout=out,stderr=err,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        finally:stop.set();t.join()
        f.atomic_json(path/'worker.json',{'run_id':rid,'host_version':VERSION,'exit_code':p.returncode,'finished_utc':now()})
        report=path/'report.json'
        if not report.is_file():return 'interrupted','REPORT_MISSING'
        data=f.load(report)
        if data.get('run_id')!=rid or data.get('version')!=f.VERSION or data.get('production_gate')!='BLOCKED' or data.get('cursor_committed') is not False or data.get('r4_scope_plan')!=digest(plan):return 'failed','REPORT_MISMATCH'
        if data.get('status')=='BLOCKED':return 'blocked','LEGACY_BLOCKED'
        if data.get('status')!='COMBINED_PILOT_COLLECTED':return 'failed','LEGACY_ERROR'
        pilot=data.get('pilot',{});records=pilot.get('rules')
        if not isinstance(records,list) or pilot.get('rule_count')!=len(plan['rules']) or pilot.get('executed_rules')!=len(records) or len(records)>len(plan['rules']):return 'failed','REPORT_RULE_COUNT_MISMATCH'
        if pilot.get('cancelled') is True:return 'cancelled','SAFE_RULE_BOUNDARY'
        if p.returncode not in (0,3):return 'failed','LEGACY_EXIT_MISMATCH'
        if len(records)!=len(plan['rules']):return 'failed','REPORT_RULE_COUNT_MISMATCH'
        if all(r.get('status')=='BLOCKED' for r in records):return 'blocked','ALL_RULES_BLOCKED'
        if all(r.get('status') in ('ERROR','BLOCKED') for r in records):return 'failed','NO_RULE_EXECUTED'
        return 'partial','OBSERVATION_ONLY_PRODUCTION_GATE_BLOCKED'

def handle(s,q):
    if not isinstance(q,dict):raise CoreError('INVALID_REQUEST')
    cmd=q.get('command'); fields={'review':{'force'},'collect':{'run_id','scope_digest','force','challenge_id'},'tasks':set(),'task_history':{'query','state','sort','offset','limit'},'get':{'run_id'},'progress':{'run_id','after'},'diagnostic_summary':{'run_id'},'cancel':{'run_id'},'recover':set(),'revoke':set(),'legacy':{'request'},'runtime':{'args'}}
    fields.update(review_fill=set(),collect_fill={'run_id','scope_digest','challenge_id'},fill_pause={'run_id','paused'})
    ids=None
    if cmd in ('review','collect','review_fill','collect_fill') and 'rule_ids' in q:
        ids=q['rule_ids']
        if not isinstance(ids,list) or not ids:raise CoreError('INVALID_RULE_SELECTION')
        fields[cmd].add('rule_ids')
    if cmd in ('review_selected_history','collect_selected_history'):
        execute=cmd=='collect_selected_history'
        required={'command','rule_ids'}|({'run_id','scope_digest','challenge_id'} if execute else set())
        if set(q)!=required or not isinstance(q['rule_ids'],list) or not q['rule_ids']:
            raise CoreError('INVALID_RULE_SELECTION')
        if not execute:
            return s.review(False,all_local=True,rule_ids=q['rule_ids'])
        if not isinstance(q['challenge_id'],str):raise CoreError('NEED_APPROVAL')
        return s.collect(q['run_id'],q['scope_digest'],False,True,challenge=q['challenge_id'],
                         all_local=True,rule_ids=q['rule_ids'])
    reviews=('review_all_history','review_history','review_rule_retry')
    collects=('collect_all_history','collect_history','collect_rule_retry')
    for name in reviews:fields[name]={'rule_id'}
    for name in collects:fields[name]={'rule_id','run_id','scope_digest','challenge_id'}
    if cmd not in fields or set(q)!=(fields[cmd]|{'command'}):raise CoreError('INVALID_REQUEST')
    if cmd=='review_fill':return s.review(False,fill=True,rule_ids=ids)
    if cmd=='collect_fill':
        if not isinstance(q['challenge_id'],str):raise CoreError('NEED_APPROVAL')
        return s.collect(q['run_id'],q['scope_digest'],False,True,challenge=q['challenge_id'],fill=True,rule_ids=ids)
    if cmd=='fill_pause':
        rid=uid(q['run_id'])
        task=s.snapshot(rid)
        if type(q['paused']) is not bool or task['state']!='running' or (task['snapshot'] or {}).get('mode')!='foreground_pending':
            raise CoreError('INVALID_MODE')
        marker=checked(s.root/'logs'/'runs'/rid/'pause.request')
        if not marker.parent.is_dir():raise CoreError('TASK_NOT_READY')
        if q['paused']:marker.touch()
        else:marker.unlink(missing_ok=True)
        return {'paused':marker.exists()}
    if cmd in reviews+collects:
        full=cmd in ('review_all_history','collect_all_history')
        retry=cmd in ('review_rule_retry','collect_rule_retry')
        if not isinstance(q['rule_id'],str) or not q['rule_id']:raise CoreError('INVALID_REQUEST')
        if cmd in reviews:return s.review(False,q['rule_id'],all_local=full,rule_retry=retry)
        if not isinstance(q['challenge_id'],str):raise CoreError('NEED_APPROVAL')
        return s.collect(q['run_id'],q['scope_digest'],False,True,challenge=q['challenge_id'],history_rule=q['rule_id'],all_local=full,rule_retry=retry)
    if cmd=='review':return s.review(q['force'],rule_ids=ids)
    if cmd=='collect':
        if type(q['force']) is not bool or (q['challenge_id'] is not None and not isinstance(q['challenge_id'],str)):raise CoreError('INVALID_REQUEST')
        return s.collect(q['run_id'],q['scope_digest'],q['force'],q['challenge_id'] is not None,challenge=q['challenge_id'],rule_ids=ids)
    if cmd=='tasks':return s.tasks()
    if cmd=='task_history':return s.task_history(q['query'],q['state'],q['sort'],q['offset'],q['limit'])
    if cmd=='get':return s.snapshot(q['run_id'])
    if cmd=='progress':return s.progress(q['run_id'],q['after'])
    if cmd=='diagnostic_summary':return s.diagnostic_summary(q['run_id'])
    if cmd=='cancel':return s.cancel(q['run_id'])
    if cmd=='recover':s.recover();return {}
    if cmd=='legacy':
        req=q['request']
        if not isinstance(req,dict) or req.get('command') not in ('backup_preview','backup_apply','manual_list','manual_preview','manual_apply','set_video_handled','list','open','open_locations','legacy_backfill_preview','legacy_backfill_apply','upstream_status','accounts','account_profile','locate_message','groups','create','toggle','delete','policy','migrate','layout_edit','rule_config','naming_preview','naming_apply','rename_preview','rename_apply','records','versions','layout_preview','draft_preview','defaults_get','defaults_set','quality_overview','reorg_preview','reorg_apply','reorg_start','reorg_tasks','reorg_get','reorg_step','reorg_pause','reorg_cancel','reorg_rollback','reorg_cleanup_preview','reorg_cleanup_apply','reorg_cleanup_restore','asset_batch_check','asset_missing','asset_batch_restore','legacy_resolve','asset_check','asset_exclude','asset_locate','asset_restore','asset_recollect','destination_change'):raise CoreError('INVALID_LEGACY_COMMAND')
        if req['command']=='list':
            rows=read_rules(s.root)
            if req.get('library') is True:
                from product_bridge import library_counts
                library_counts(*safe_root(s.root),rows)
            return rows
        if req['command']=='upstream_status':return upstream_status()
        if req['command'] in ('open','open_locations'):
            from r4e_legacy import locations
            _,pilot=safe_root(s.root)
            r=next((GroupRule.from_dict({k:v for k,v in rr.items() if k!='media_policy'}) for rr in read_rules(s.root) if rr['rule_id']==req.get('rule_id') and rr['revision']==req.get('revision')),None)
            if not r:raise CoreError('RULE_REVISION_CONFLICT')
            choices=locations(s.root,pilot,r)
            if req['command']=='open_locations':return choices
            path=req.get('path')
            if path is None and len(choices)==1:path=choices[0]['path']
            if path not in [x['path'] for x in choices]:raise CoreError('CHOOSE_EXISTING_GROUP_DIRECTORY')
            if os.name!='nt':raise CoreError('WINDOWS_REQUIRED')
            os.startfile(path);return {'opened':True,'path':path}
        if req['command']=='migrate':raise CoreError('R4D_HISTORY_MIGRATION_NOT_READY')
        if req['command'] in ('records','versions'):
            from r4d_archive import list_records,version_page
            _,pilot=safe_root(s.root)
            r=next((GroupRule.from_dict({k:v for k,v in rr.items() if k!='media_policy'}) for rr in read_rules(s.root) if rr['rule_id']==req.get('rule_id') and rr['revision']==req.get('revision')),None)
            if not r:raise CoreError('RULE_REVISION_CONFLICT')
            if req['command']=='versions':
                return version_page(pilot,r,req.get('view','all'),req.get('offset',0),req.get('compare'))
            return list_records(pilot,r,req.get('offset',0),req.get('limit',50),query=req.get('query',''),publication_filter=req.get('publication_filter','all'),sort=req.get('sort','newest'),kind_filter=req.get('kind_filter','all'))
        with s.exclusive():
            s.recover_locked()
            if req['command']=='delete' and 'mode' in req:
                from product_bridge import purge_group
                with rm.mutex(s.root):return purge_group(s.root,s.db,req)
            return dispatch(s.root,req)
    if cmd=='runtime':
        args=q['args']
        if not isinstance(args,list) or not all(isinstance(x,str) for x in args):raise CoreError('INVALID_RUNTIME_COMMAND')
        valid=args in (['resolve','--refresh'],['rollback']) or (len(args)==3 and args[:2]==['install','--approve-lock'] and rm.HEX.fullmatch(args[2])) or (len(args)==2 and args[0] in ('select','update-reviewed') and rm.HEX.fullmatch(args[1]))
        if not valid:raise CoreError('INVALID_RUNTIME_COMMAND')
        with s.exclusive():
            s.recover_locked()
            proc=subprocess.run([sys.executable,'-u',str(Path(__file__).with_name('runtime_manager.py')),'--root',str(s.root),*args],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if proc.returncode:raise CoreError('RUNTIME_OPERATION_FAILED')
        return {}
    if cmd=='revoke':
        with s.exclusive():s.revoke()
        return {}

def acceptance_control(root):
    parent = f.HERE / '.r4-product' / 'acceptance'
    if not root.is_absolute() or root.name != 'runtime-root' or root.parent.parent != parent:
        raise CoreError('INVALID_ACCEPTANCE_ROOT')
    session = root.parent
    marker = checked(session / '.wmf-acceptance')
    if not marker.is_file() or marker.read_bytes() != b'wmf.acceptance.v1\n':
        raise CoreError('INVALID_ACCEPTANCE_ROOT')
    for path in (root, session / 'task-control', session / 'task-control' / 'control.db'):
        if not checked(path).exists():
            raise CoreError('INVALID_ACCEPTANCE_ROOT')
    return session / 'task-control'

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));p.add_argument('--acceptance',action='store_true');a=p.parse_args()
    try:
        raw=sys.stdin.buffer.read(262145)
        if len(raw)>262144:raise CoreError('REQUEST_TOO_LARGE')
        private = acceptance_control(a.root) if a.acceptance else None
        data=handle(Store(a.root,private=private),json.loads(raw));out={'status':'OK','data':data};rc=0
    except (CoreError,f.Blocked) as e:out={'status':'BLOCKED','reason':str(e) if re.fullmatch('[A-Z0-9_]+',str(e)) else 'OPERATION_BLOCKED'};rc=2
    except Exception as e:out={'status':'ERROR','reason':type(e).__name__};rc=1
    print(json.dumps(out,ensure_ascii=True));return rc
if __name__=='__main__':sys.exit(main())
