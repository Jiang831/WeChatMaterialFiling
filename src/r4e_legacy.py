"""E1: explicit bounded, replay-safe legacy ledger backfill. No media writes or source access.
Caller holds product and runtime writer locks for apply. Historical metadata is evidence,
not a new acquisition. Unknown prior publication must never authorize automatic copying.
"""
import json, re, sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path
from collection_core import CoreError, safe_name
from configured_pilot import rule_fingerprint
from r4d_archive import init, metadata, local_state, publication, now, validate_options
from target_publish import checked, relative_blob, overlap
from r4d_maintenance import database, historical_roots

HEX=re.compile(r'[0-9a-f]{64}')
SCHEMA='''CREATE TABLE IF NOT EXISTS r4e_legacy_evidence(rule_id TEXT NOT NULL,digest TEXT NOT NULL,body TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(rule_id,digest))'''

def held(c,rid,h):
    return bool(c.execute("SELECT 1 FROM sqlite_master WHERE name='r4e_legacy_evidence'").fetchone() and c.execute('SELECT 1 FROM r4e_legacy_evidence WHERE rule_id=? AND digest=?',(rid,h)).fetchone() and not publication(c,rid,h))

def tables(c):return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}

def backfill(root,pilot,rule,q,*,roots_override=None):
    apply=q.get('command')=='legacy_backfill_apply'
    if apply and q.get('approved') is not True:raise CoreError('MAINTENANCE_APPROVAL_REQUIRED')
    after=q.get('after','');limit=q.get('limit',50)
    if not isinstance(after,str) or (after and not HEX.fullmatch(after)) or type(limit) is not int or not 1<=limit<=100:raise CoreError('INVALID_PAGE')
    # override used only by portable tests; not exposed in command payload.
    roots=tuple(checked(x) for x in (roots_override if roots_override is not None else historical_roots(root,rule)))
    if not roots or any(overlap(x,root) for x in roots):raise CoreError('INVALID_MIGRATION_TARGET')
    db=database(pilot); counts=Counter(); out=[]
    with closing(sqlite3.connect(db if apply else db.as_uri()+'?mode=ro',uri=not apply,timeout=5)) as c,c:
        if apply:c.execute('BEGIN IMMEDIATE')
        if c.execute('PRAGMA quick_check').fetchone()!=('ok',):raise CoreError('PILOT_DATABASE_INVALID')
        binding=c.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
        if not binding or binding[0]!=rule_fingerprint(rule) or not binding[1]:raise CoreError('RULE_LAYOUT_OR_ACCOUNT_CHANGED_MIGRATION_REQUIRED')
        if c.execute('SELECT 1 FROM items WHERE rule_id=? AND (account<>? OR chat<>?) LIMIT 1',(rule.rule_id,rule.account,rule.chat)).fetchone():raise CoreError('RULE_IDENTITY_MISMATCH')
        old_tables=tables(c)
        broken=c.execute("SELECT count(*) FROM items i WHERE i.rule_id=? AND i.state='archived' AND NOT EXISTS(SELECT 1 FROM blobs b WHERE b.rule_id=i.rule_id AND b.digest=i.digest)",(rule.rule_id,)).fetchone()[0]
        if broken:raise CoreError('ARCHIVED_ITEM_WITHOUT_BLOB')
        # Include retained quality versions, but never invent a source identity from a blob alone.
        versions="SELECT i.account,i.chat,i.shard,i.local_id,i.seq,i.digest,i.quality FROM items i WHERE i.rule_id=? AND i.state='archived'"
        params=[rule.rule_id]
        if 'media_versions' in old_tables:
            versions+=" UNION SELECT v.account,v.chat,v.shard,v.local_id,i.seq,v.digest,v.quality FROM media_versions v JOIN items i USING(rule_id,account,chat,shard,local_id) WHERE v.rule_id=? AND i.state='archived' AND v.account=? AND v.chat=?";params.extend([rule.rule_id,rule.account,rule.chat])
        query='WITH versions AS ('+versions+') '
        blobs=c.execute(query+"SELECT b.digest,b.path,b.size FROM blobs b WHERE b.rule_id=? AND b.digest>? AND EXISTS(SELECT 1 FROM versions v WHERE v.digest=b.digest) ORDER BY b.digest LIMIT ?",(*params,rule.rule_id,after,limit+1)).fetchall()
        if apply:init(c);c.execute(SCHEMA)
        for h,rel,size in blobs[:limit]:
            if not HEX.fullmatch(h or '') or type(size) is not int or size<=0:raise CoreError('INVALID_BLOB_RECORD')
            relative=relative_blob(rel,rule.rule_id);kind={'图片':'image','视频':'video','文件':'file'}[relative.parts[1]]
            internal=pilot/'archive'/relative
            internal_state=local_state(pilot/'archive',internal,h,size)
            prior=publication(c,rule.rule_id,h)
            # An actual R4-D acquisition may still be waiting for its first publication.
            # Do not turn that into a legacy hold merely because the target is absent.
            fresh=False
            if 'r4d_source_versions' in old_tables:
                for body, in c.execute('SELECT body FROM r4d_source_versions WHERE rule_id=? AND digest=?',(rule.rule_id,h)):
                    if json.loads(body).get('provenance')!='legacy_backfill':fresh=True;break
            current_source=fresh and not held(c,rule.rule_id,h)
            matches=[]; probes={}
            # Only deterministic historical publish path, no recursive guesses.
            # Existing publication is authoritative and never overwritten by migration.
            if not prior and not current_source:
                for base in roots:
                    p=base/relative;state=local_state(base,p,h,size);probes[str(p)]=state
                    if state=='present' and p not in matches:matches.append(p)
            # Prefer verified internal bytes, otherwise a verified legacy target. No write to media.
            source_file=internal if internal_state=='present' else matches[0] if len(matches)==1 else None
            meta=metadata(source_file,kind) if source_file else {'metadata_status':'historical_bytes_unavailable'}
            if source_file and local_state(pilot/'archive' if source_file==internal else next(b for b in roots if source_file==b/relative),source_file,h,size)!='present':
                meta={'metadata_status':'changed_during_read'};matches=[] if source_file!=internal else matches
            status='existing_publication' if prior else 'current_source_preserved' if current_source else 'verified_target' if len(matches)==1 else 'ambiguous_target' if len(matches)>1 else 'history_unknown'
            rows=c.execute(query+'SELECT account,chat,shard,local_id,seq,digest,quality FROM versions WHERE digest=? ORDER BY account,chat,shard,local_id,quality',(*params,h)).fetchall()
            for account,chat,shard,lid,seq,_,quality in rows:
                if (account,chat)!=(rule.account,rule.chat) or not quality:raise CoreError('RULE_IDENTITY_MISMATCH')
                body=dict(account=account,chat=chat,shard=shard,local_id=lid,sort_seq=seq,kind=kind,sender=None,create_time=None,original_name=None,upstream_name=None,source_path=None,source_path_kind='historical_archive_reference',archive_relative_path=rel,size=size,obtained=None,metadata=meta,provenance='legacy_backfill',observation_verified=False)
                if 'observed_messages' in old_tables:
                    obs=c.execute('SELECT body FROM observed_messages WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(rule.rule_id,account,chat,shard,lid)).fetchone()
                    if obs:
                        try:
                            v=json.loads(obs[0]); identity=(v.get('account'),v.get('chat'),v.get('shard'),v.get('local_id'),v.get('sort_seq'))
                            if identity==(account,chat,shard,lid,seq) and v.get('kind') in (('file','file_candidate') if kind=='file' else (kind,)):
                                body.update(kind=v['kind'],sender=v.get('sender'),create_time=v.get('create_time'),observation_verified=True)
                        except (TypeError,ValueError,AttributeError):pass
                if apply:
                    cur=c.execute('INSERT OR IGNORE INTO r4d_source_versions VALUES(?,?,?,?,?,?,?,?)',(rule.rule_id,account,chat,shard,lid,h,quality,json.dumps(body,ensure_ascii=False)))
                    counts['source_versions_added']+=cur.rowcount
                else:counts['source_versions_candidates']+=1
            evidence={'state':status,'internal_state':internal_state,'probes':probes,'historical_rule_revision':None,'verified_at':now() if apply else None}
            if apply and not prior and not current_source:
                c.execute('INSERT INTO r4e_legacy_evidence VALUES(?,?,?,?) ON CONFLICT(rule_id,digest) DO UPDATE SET body=excluded.body,updated=excluded.updated',(rule.rule_id,h,json.dumps(evidence,ensure_ascii=False),now()))
                if len(matches)==1:
                    p=matches[0];base=next(b for b in roots if p==b/relative)
                    if local_state(base,p,h,size)!='present':raise CoreError('LEGACY_TARGET_CHANGED_RETRY')
                    # Single transaction: do not call put() (which commits independently).
                    c.execute('INSERT INTO r4d_publications VALUES(?,?,?,?,?,?,?)',(rule.rule_id,h,str(p),rule.revision,size,'saved',now()))
                    c.execute('INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,?,?)',(rule.rule_id,h,str(p),'saved',now()))
            counts[status]+=1;counts['internal_'+internal_state]+=1
            out.append({'digest':h,'state':status,'internal_state':internal_state,'source_count':len(rows),'verified_paths':[str(x) for x in matches]})
        return {'counts':dict(counts),'rows':out,'next_after':blobs[limit-1][0] if len(blobs)>limit else None,'applied':apply,'media_writes':0,'wechat_reads':0}

def current_directory(rule):
    target=Path(rule.destination)
    opts=validate_options(rule.layout or {'legacy_layout':True})
    if opts['legacy_layout']:return target/(safe_name(rule.display_name)[:24]+'-'+rule.rule_id)
    return target/safe_name(opts['folder_name'] or rule.display_name) if opts['group_folder'] else target


def locations(root,pilot,rule):
    """Current rule destination and verified ledger locations, without recursive scanning."""
    target=checked(rule.destination)
    if overlap(target,root):raise CoreError('TARGET_OVERLAPS_RUNTIME')
    current=current_directory(rule)
    roots=historical_roots(root,rule); paths={}
    def add(p,label):
        try:
            p=checked(p)
            if p.is_dir():paths.setdefault(str(p),label)
        except (OSError,CoreError):pass
    add(current,'当前规则目录')
    if (pilot/'configured.db').is_file():
        db=database(pilot)
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
            if 'r4d_publications' in tables(c):
                for path, in c.execute("SELECT DISTINCT path FROM r4d_publications WHERE rule_id=? AND state='saved'",(rule.rule_id,)):
                    p=Path(path);base=next((b for b in sorted(roots,key=lambda b:len(b.parts),reverse=True) if p.is_relative_to(b)),None)
                    if base:
                        # Group under verified historical legacy folder, current folder, or exact parent.
                        rel=p.relative_to(base);legacy=base/rel.parts[0] if len(rel.parts)>1 and rel.parts[0].endswith('-'+rule.rule_id) else None
                        add(legacy or (current if p.is_relative_to(current) else p.parent),'历史保存位置')
            # Old layout directories proven by stored blob path, no inferred name from current rule.
            for rel, in c.execute('SELECT DISTINCT path FROM blobs WHERE rule_id=?',(rule.rule_id,)):
                try:folder=relative_blob(rel,rule.rule_id).parts[0]
                except CoreError:continue
                for base in roots:add(base/folder,'旧版群聊目录')
    return [{'path':p,'label':label} for p,label in paths.items()]
