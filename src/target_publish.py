"""Explicit, resumable copy of validated current pilot blobs to a configured destination.
Never moves/deletes source, never overwrites target. Not a production scan gate.
"""
from collections import Counter
from pathlib import Path, PurePosixPath
import os, re, shutil, tempfile, sqlite3, hashlib
from collection_core import CoreError, digest
from configured_pilot import rule_fingerprint
from full_media import (FORWARDED_FILE, FORWARD_LOCAL_IMAGE, FORWARD_LOCAL_FILE, MediaPolicy,
                        IMAGE_QUALITIES, VIDEO_QUALITIES, effective_policy, SOURCE_FILE, IMAGE_EXACT, PEER_IMAGE, media_allowed)
from filesystem_probe import probe

MARKER='.wmf-configured-pilot'
MARKER_VALUE='configured-bounded-attachments-v1'

def checked(p):
    p=Path(p)
    if not p.is_absolute() or ".." in p.parts or any(x.is_symlink() or (hasattr(x,'is_junction') and x.is_junction()) for x in (p,*p.parents)):
        raise CoreError('UNSAFE_PUBLISH_PATH')
    return p

def overlap(a,b):
    a,b=a.resolve(),b.resolve()
    return a.is_relative_to(b) or b.is_relative_to(a)

def relative_blob(value,rule_id):
    if not isinstance(value,str) or '\\' in value: raise CoreError('INVALID_BLOB_PATH')
    p=PurePosixPath(value)
    if p.is_absolute() or len(p.parts)<5 or p.parts[0] not in ('archive','outbox') or not p.parts[1].endswith('-'+rule_id) or p.parts[2] not in ('图片','视频','文件') or any(x in ('.','..') or ':' in x or x.rstrip(' .')!=x for x in p.parts): raise CoreError('INVALID_BLOB_PATH')
    return Path(*p.parts[1:])

def allowed(quality,policy,kinds):
    if quality in ('attachment_message_md5_size',FORWARDED_FILE,FORWARD_LOCAL_FILE): return 'file' in kinds
    return media_allowed(quality,'video' if quality in VIDEO_QUALITIES or quality=='manual_video' else 'image',policy,kinds)

def verify(p,h,size):
    checked(p)
    if not p.is_file() or p.stat().st_size!=size or digest(p)!=h: raise CoreError('PUBLISH_CONTENT_MISMATCH')

def copy_one(src,dst,h,size):
    verify(src,h,size);checked(dst)
    if dst.exists(): verify(dst,h,size);return 'already_present'
    dst.parent.mkdir(parents=True,exist_ok=True);checked(dst)
    # On Windows NamedTemporaryFile uses O_TEMPORARY. The OS removes only
    # the staging name on last close, including abrupt process termination.
    # Reopening by name for verification would violate delete sharing.
    with tempfile.NamedTemporaryFile(prefix='.wmf-publish-',suffix='.tmp',dir=dst.parent) as out:
        with src.open('rb') as inp:
            shutil.copyfileobj(inp,out)
        out.flush()
        os.fsync(out.fileno())
        out.seek(0)
        if os.fstat(out.fileno()).st_size!=size or hashlib.file_digest(out,'sha256').hexdigest()!=h:
            raise CoreError('PUBLISH_CONTENT_MISMATCH')
        checked(dst)
        try:
            os.link(Path(out.name),dst)
            result='published'
        except FileExistsError:
            result='already_present'
    verify(dst,h,size)
    return result

def publish(root,pilot,rule,*,destination=None,approved=False,progress=None,ledger=False,on_saved=None,only_digest=None):
    # destination override is for portable test harness only; CLI always uses persisted destination.
    if not approved: raise CoreError('PUBLISH_APPROVAL_REQUIRED')
    rule.validate()
    if not rule.enabled or rule.deleted: raise CoreError('RULE_DISABLED')
    root=checked(root);pilot=checked(pilot);target=checked(Path(rule.destination) if destination is None else destination)
    if not pilot.is_relative_to(root) or not target.is_dir(): raise CoreError('INVALID_PUBLISH_ROOT')
    if target.resolve()==(pilot/'archive').resolve(): return {'status':'ALREADY_PILOT_DESTINATION','counts':{}}
    if overlap(target,root): raise CoreError('TARGET_OVERLAPS_RUNTIME')
    if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE: raise CoreError('PILOT_OWNERSHIP_MISMATCH')
    dbpath=checked(pilot/'configured.db')
    if not dbpath.is_file(): raise CoreError('PILOT_DATABASE_MISSING')
    # Read existing state only; target publication is deterministic and replay-safe.
    con=sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True)
    try:
        if con.execute('PRAGMA quick_check').fetchone()!=('ok',):raise CoreError('PILOT_DATABASE_INVALID')
        binding=con.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
        if not binding or binding[0]!=rule_fingerprint(rule) or not binding[1]: raise CoreError('RULE_LAYOUT_OR_ACCOUNT_CHANGED_MIGRATION_REQUIRED')
        row=con.execute('SELECT image,video FROM pilot_media_policy WHERE rule_id=?',(rule.rule_id,)).fetchone()
        policy=effective_policy(rule,MediaPolicy(*row).validate() if row else None)
        bad=con.execute("SELECT count(*) FROM items WHERE rule_id=? AND (account<>? OR chat<>?)",(rule.rule_id,rule.account,rule.chat)).fetchone()[0]
        if bad: raise CoreError('RULE_IDENTITY_MISMATCH')
        rows=con.execute("SELECT DISTINCT i.digest,b.path,b.size,i.quality FROM items i LEFT JOIN blobs b ON i.rule_id=b.rule_id AND i.digest=b.digest WHERE i.rule_id=? AND i.state='archived'",(rule.rule_id,)).fetchall()
        date_eligible=None
        if ledger and (rule.start_date or rule.end_date):
            from r4d_archive import sent_time
            import json
            date_eligible=set()
            tables={x[0] for x in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in ('r4d_source_versions','observed_messages'):
                if table not in tables:continue
                # Join the currently archived digest with evidence from the same source identity.
                extra=' AND o.digest=i.digest' if table=='r4d_source_versions' else ''
                for h,body in con.execute(f"SELECT i.digest,o.body FROM items i JOIN {table} o USING(rule_id,account,chat,shard,local_id) WHERE i.rule_id=? AND i.state='archived'"+extra,(rule.rule_id,)):
                    try:dt=sent_time(json.loads(body).get('create_time'))
                    except (ValueError,TypeError,AttributeError):continue
                    if dt and (not rule.start_date or dt.date().isoformat()>=rule.start_date) and (not rule.end_date or dt.date().isoformat()<=rule.end_date):date_eligible.add(h)
        if ledger and 'file' in rule.kinds and con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='r4d_source_versions'").fetchone():
            from full_media import FORWARDED_GROUP, FORWARD_NOT_DOWNLOADED
            from r4d_archive import sent_time
            import json
            for h,path,size,body in con.execute("""SELECT DISTINCT v.digest,b.path,b.size,v.body
                FROM items i JOIN r4d_source_versions v USING(rule_id,account,chat,shard,local_id)
                JOIN blobs b ON b.rule_id=v.rule_id AND b.digest=v.digest
                WHERE i.rule_id=? AND v.quality=? AND (
                    (i.state='linked' AND i.quality=v.quality)
                    OR (i.state='pending' AND i.reason=?)
                )""",(rule.rule_id,FORWARDED_GROUP,FORWARD_NOT_DOWNLOADED)):
                source=json.loads(body)
                if not source.get('media_quality'):continue
                if date_eligible is not None:
                    dt=sent_time(source.get('create_time'))
                    if not dt or rule.start_date and dt.date().isoformat()<rule.start_date or rule.end_date and dt.date().isoformat()>rule.end_date:continue
                    date_eligible.add(h)
                rows.append((h,path,size,source['media_quality']))
    finally: con.close()
    jobs={};counts=Counter();reasons=Counter()
    originals={h for h,_,_,q in rows if q=='attachment_message_md5_size'}
    for h,rel,size,quality in rows:
        if only_digest is not None and h!=only_digest:continue
        if date_eligible is not None and h not in date_eligible:counts['date_scope_unverified_or_excluded']+=1;continue
        if not allowed(quality,policy,rule.kinds):counts['policy_skipped']+=1;continue
        if not re.fullmatch('[0-9a-f]{64}',h or '') or type(size) is not int or size<=0:raise CoreError('INVALID_BLOB_RECORD')
        destrel=relative_blob(rel,rule.rule_id)
        if quality in SOURCE_FILE.values():
            if not ledger or h not in originals:raise CoreError('BLOB_KIND_MISMATCH')
            # The independently archived file owns publication and exact repair.
            continue
        expected='图片' if quality in (IMAGE_EXACT,PEER_IMAGE,FORWARD_LOCAL_IMAGE,'manual_image') or quality in IMAGE_QUALITIES.values() else '视频' if quality in VIDEO_QUALITIES or quality=='manual_video' else '文件'
        if destrel.parts[1]!=expected: raise CoreError('BLOB_KIND_MISMATCH')
        jobs[h]=(pilot/Path(rel).parts[0]/destrel,target/destrel,size)
    if not jobs:return {'status':'NO_ELIGIBLE_FILES','counts':dict(counts)}
    fs=probe(target)
    if fs['status']!='SUPPORTED_SAMPLE':return {'status':'TARGET_UNSUPPORTED','filesystem':fs,'counts':dict(counts)}
    if ledger:
        from r4d_archive import publish_jobs
        counts2,reasons=publish_jobs(dbpath,rule,target,pilot,jobs,progress,on_saved);counts.update(counts2)
        incomplete=any(counts.get(k,0) for k in ("failed","legacy_unknown","missing_needs_confirmation","changed","unavailable","outside_current_root"))
        return {"status":"PARTIAL" if incomplete else "PUBLISHED_OBSERVED_ARCHIVES","counts":dict(counts),"reasons":dict(reasons),"filesystem":fs,"eligible_unique_files":len(jobs),"source_retained":all(not src.is_relative_to(pilot/"outbox") for src,_,_ in jobs.values())}
    for i,(h,(src,dst,size)) in enumerate(sorted(jobs.items()),1):
        try:counts[copy_one(src,dst,h,size)]+=1
        except (OSError,CoreError) as e:
            counts['failed']+=1;reasons[str(e) if isinstance(e,CoreError) else type(e).__name__]+=1
        if progress:progress(i,len(jobs),dict(counts))
    return {'status':'PARTIAL' if counts['failed'] else 'PUBLISHED_OBSERVED_ARCHIVES','counts':dict(counts),'reasons':dict(reasons),'filesystem':fs,'eligible_unique_files':len(jobs),'source_retained':True}
