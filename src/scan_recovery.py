"""P4 isolated collection: rechecked pagination, durable message observations and retries.
No snapshot guarantee, no production cursor, no writes to user destination.
"""
from collections import Counter
from dataclasses import asdict,dataclass
from datetime import datetime, timezone, timedelta
from pathlib import Path
from itertools import count
import hashlib, json, tempfile, os, shutil, re
from adapter import Message, Page, AdapterError, Result
from adapter.core import call
from collection_core import CoreError, Rule, digest
from collection_plan import plan
from configured_pilot import run_configured
from full_media import (FullMediaCollector, IMAGE_QUALITIES, VIDEO_RAW, VIDEO_HD, IMAGE_EXACT, SOURCE_FILE,
                        PEER_IMAGE,PEER_VIDEO,FORWARD_LOCAL_IMAGE,FORWARD_LOCAL_VIDEO,FORWARD_LOCAL_FILE,
                        extract_media,media_nodes,high_spec,source_md5,media_allowed,
                        ForwardLinks, FORWARD_PENDING, FORWARD_NOT_DOWNLOADED, FORWARDED_GROUP, exact_row, declared_file_info, image_check, video_check,
                        INCREMENTAL_LOCAL_PROBE_REASONS, local_pending_available)
from collection_pilot import pending
from full_media import VIDEO_EXPIRED, RAW_EXPIRED, imported_video_available

ZONE=timezone(timedelta(hours=8))

class ScanCancelled(Exception):
    """Stop before extraction, retaining any previously verified observations."""


class CancelCheck:
    def __init__(self,requested):
        self.requested=requested

    def is_set(self):
        return bool(self.requested and self.requested())


def same_observation(previous,current):
    def kind(m):return 'file_candidate' if m.kind=='file' else m.kind
    return (previous.key==current.key and previous.sort_seq==current.sort_seq and kind(previous)==kind(current)
            and (previous.create_time is None or previous.create_time==current.create_time)
            and (not previous.sender or not current.sender or previous.sender==current.sender))

def scan(adapter,chat,*,limit=100,max_pages=100,progress=None,cancelled=None,observe=None):
    full=max_pages=='all_local'
    if type(limit) is not int or not 1<=limit<=1000 or not full and (type(max_pages) is not int or not 1<=max_pages<=200): raise CoreError('INVALID_SCAN_BUDGET')
    def read(size,start):
        p=adapter.history(chat,size,start)
        if observe:observe(p.messages)
        return p
    pages=[]; seen=set(); previous=None; ties=False
    for i in count() if full else range(max_pages):
        if cancelled and cancelled():raise ScanCancelled()
        p=read(limit,i*limit)
        if any((m.account,m.chat)!=(adapter.account,chat) for m in p.messages): raise CoreError('SCAN_IDENTITY_MISMATCH')
        keys={m.key for m in p.messages}
        if len(keys)!=len(p.messages) or keys&seen: raise CoreError('SCAN_PAGE_OVERLAP')
        if p.messages:
            if previous is not None and previous<p.messages[0].sort_seq: raise CoreError('SCAN_ORDER_CHANGED')
            ties |= previous==p.messages[0].sort_seq or p.diagnostic=='EQUAL_SEQUENCES'
            previous=p.messages[-1].sort_seq
        seen.update(keys);pages.append(p)
        if progress: progress('read',i+1,len(seen))
        if p.boundary!='FULL_PAGE': break
    for i,p in enumerate(pages):
        if cancelled and cancelled():raise ScanCancelled()
        if read(limit,i*limit)!=p: raise CoreError('SCAN_CHANGED_DURING_RECHECK')
        # A repeat at identical offsets can reproduce a stable omission.
        # Span both sides of each seam inside the approved scan range.
        if i:
            if cancelled and cancelled():raise ScanCancelled()
            expected=pages[i-1].messages[-1:]+p.messages[:1]
            if read(2,i*limit-1).messages!=expected:
                raise CoreError('SCAN_BOUNDARY_MISMATCH')
        if progress: progress('recheck',i+1,len(seen))
    if cancelled and cancelled():raise ScanCancelled()
    observed_end=pages[-1].boundary!='FULL_PAGE'
    if observed_end and read(1,len(seen)).messages:
        raise CoreError('SCAN_BOUNDARY_MISMATCH')
    if cancelled and cancelled():raise ScanCancelled()
    return Page(tuple(m for p in pages for m in p.messages),pages[-1].boundary,'RECHECKED_OFFSET_NOT_SNAPSHOT'), {'pages':len(pages),'messages':len(seen),'observed_end':observed_end,'seams_checked':len(pages)-1,'end_checked':observed_end,'budget_exhausted':not observed_end,'equal_sequence_observed':ties,'coverage_proven':False,'cursor_committed':False}

def reverse_check(adapter,chat,page,observed_end,progress=None,cancelled=None,observe=None):
    """Compare an offset scan with ascending keyset reads before any archive writes."""
    rows=sorted(page.messages,key=lambda m:m.sort_seq)
    total=len(rows)
    pos=windows=0
    # A capped window may start in the middle of a tie. Read exactly its
    # visible prefix (the locked provider uses the same tie order both ways).
    after=-1 if observed_end else rows[0].sort_seq-1
    while pos<total or not windows:
        if cancelled and cancelled():raise ScanCancelled()
        partial_floor=not observed_end and pos==0
        stop=min(total,pos+(1 if partial_floor else 512))
        while stop<total and rows[stop].sort_seq==rows[stop-1].sort_seq:
            stop+=1
        expected=rows[pos:stop]
        probe=not partial_floor and (observed_end or stop<total)
        actual=adapter.verify_history_window(chat,after,expected,lookahead=probe).messages
        if observe:observe(actual)
        if (set(actual[:len(expected)])!=set(expected)
                or probe and stop==total and len(actual)!=len(expected)
                or probe and stop<total and (len(actual)!=len(expected)+1 or actual[-1].sort_seq!=rows[stop].sort_seq)):
            raise CoreError('SCAN_REVERSE_MISMATCH')
        windows+=1
        pos=stop
        if progress:progress('reverse',windows,pos)
        if pos:after=rows[pos-1].sort_seq
    if cancelled and cancelled():raise ScanCancelled()
    # Detect inserts during the ascending pass, even at a capped boundary.
    head=min(100,max(1,total))
    newest=adapter.history(chat,head,0).messages
    if observe:observe(newest)
    if newest!=page.messages[:head]:
        raise CoreError('SCAN_CHANGED_DURING_RECHECK')
    if cancelled and cancelled():raise ScanCancelled()
    return windows


def indexed_history(adapter,chat,*,progress=None,cancelled=None,history=None):
    """Full-history path for the pinned provider. Avoid quadratic offset reads.

    Compare the scoped metadata inventory before and after the ascending pass.
    Each query is read-only. This is not an atomic snapshot across shards.
    """
    def stop():
        if cancelled and cancelled():raise ScanCancelled()
    def inventory(phase):
        stop()
        if progress:progress(phase,0,0)
        snapshot=adapter.history_index(chat,cancelled=cancelled)
        if snapshot is False:raise ScanCancelled()
        stop()
        if progress:progress(phase,1,len(snapshot[1]))
        return snapshot
    prior=set()
    prior_shards=set()
    prior_visible=set()
    for attempt,width in ((1,500),(2,400)):
        try:
            shards,rows=inventory('read')
            total=len(rows)
            if len({(s,lid) for _,s,lid,*_ in rows})!=total:raise CoreError('SCAN_INDEX_INVALID')
            if attempt==2:
                prior.difference_update(rows)
                if prior or not prior_shards.issubset(shards):raise CoreError('SCAN_RETRY_LOST_MESSAGES')
            else:
                prior_shards.update(shards)
                prior.update(rows)
            ordered=sorted(rows,key=lambda x:x[0])
            pos=windows=0
            after=-1
            messages={}
            tied=False
            while pos<total or not windows:
                stop()
                end=min(pos+width,total)
                # Never resume inside an equal-sequence bucket, including seq=0.
                while end<total and ordered[end][0]==ordered[end-1][0]:end+=1
                actual=adapter.history_range(chat,after,end-pos+1).messages
                if attempt==1:prior_visible.update(actual)
                if len(actual)!=end-pos+int(end<total) or (end<total and actual[-1].sort_seq!=ordered[end][0]):
                    raise CoreError('SCAN_INDEX_MISMATCH')
                for i in range(pos,end):
                    seq,shard,lid,_,created,_,expected=ordered[i]
                    m=actual[i-pos]
                    if (m.account,m.chat,m.shard,m.local_id,m.sort_seq,m.create_time,m.kind)!=(
                            adapter.account,chat,shard,lid,seq,created,expected):
                        raise CoreError('SCAN_INDEX_MISMATCH')
                    messages[shard,lid]=m
                    tied |= i>0 and ordered[i-1][0]==seq
                windows+=1
                pos=end
                if pos:after=ordered[pos-1][0]
                if progress:progress('reverse',windows,pos)
            stop()
            newest=adapter.history(chat,min(100,max(total,1)),0).messages
            if attempt==1:prior_visible.update(newest)
            if newest!=tuple(messages[s,lid] for _,s,lid,*_ in rows[:100]):
                raise CoreError('SCAN_INDEX_MISMATCH')
            final_shards,final_rows=inventory('recheck')
            if (final_shards,final_rows)!=(shards,rows):
                if attempt==1:
                    prior.update(final_rows)
                    prior_shards.update(final_shards)
                raise CoreError('SCAN_INDEX_MISMATCH')
            if attempt==2 and not prior_visible.issubset(messages.values()):
                raise CoreError('SCAN_RETRY_LOST_MESSAGES')
            if history is not None and not history.compare(shards,rows,cancelled):
                raise ScanCancelled()
            stop()
            page=Page(tuple(messages[s,lid] for _,s,lid,*_ in rows),
                      'SHORT_PAGE' if total else 'EMPTY_PAGE','SCOPED_INDEX_RECHECK_NOT_SNAPSHOT')
            return page,dict(pages=windows,messages=total,observed_end=True,budget_exhausted=False,
                seams_checked=windows-1,end_checked=True,equal_sequence_observed=tied,coverage_proven=False,
                cursor_committed=False,reverse_windows=windows,reverse_matched=total,scan_attempts=attempt,
                page_size=width,all_local=True,index_matched=total,index_shards=len(shards),index_passes=2)
        except CoreError as exc:
            if attempt!=1 or str(exc)!='SCAN_INDEX_MISMATCH':raise
            stop()
            if progress:progress('restart',0,0)


def verified_scan(adapter,chat,*,max_pages,progress=None,cancelled=None,indexed=False,history=None):
    """The product requires both read paths. Retry a moving window once from the beginning."""
    full=max_pages=='all_local'
    if indexed:
        if not full:raise CoreError('INVALID_SCAN_BUDGET')
        return indexed_history(adapter,chat,progress=progress,cancelled=cancelled,history=history)
    if not full and (type(max_pages) is not int or not 1<=max_pages<=200):raise CoreError('INVALID_SCAN_BUDGET')
    unstable={'SCAN_CHANGED_DURING_RECHECK','SCAN_PAGE_OVERLAP','SCAN_ORDER_CHANGED',
              'SCAN_BOUNDARY_MISMATCH','SCAN_REVERSE_MISMATCH'}
    # A second pass cannot silently "resolve" a mismatch by losing the same
    # shard in both readers. Keep only identity/sequence pairs for this run.
    observed=set()
    def remember(rows):
        observed.update((m.key,m.sort_seq) for m in rows)
    for attempt in (1,2):
        # Change page boundaries on retry without widening a reviewed budget.
        width=(500 if attempt==1 else 400) if full else (100 if attempt==1 or max_pages%2 else 200)
        pages='all_local' if full else max_pages*100//width
        try:
            observe=remember if attempt==1 else None
            page,coverage=scan(adapter,chat,limit=width,max_pages=pages,progress=progress,cancelled=cancelled,observe=observe)
            windows=reverse_check(adapter,chat,page,coverage['observed_end'],progress,cancelled,observe)
        except CoreError as e:
            if attempt==2 or str(e) not in unstable:raise
            if cancelled and cancelled():raise ScanCancelled()
            if progress:progress('restart',0,0)
            continue
        if attempt==2:
            observed.difference_update((m.key,m.sort_seq) for m in page.messages)
            if observed and (coverage['observed_end'] or any(seq>=page.messages[-1].sort_seq for _,seq in observed)):
                raise CoreError('SCAN_RETRY_LOST_MESSAGES')
        coverage.update(reverse_windows=windows,reverse_matched=len(page.messages),scan_attempts=attempt,
                        page_size=width,all_local=full)
        return page,coverage


RANK={IMAGE_QUALITIES['thumb']:1, IMAGE_QUALITIES['mid']:2,IMAGE_QUALITIES['mid_png']:3,
      IMAGE_QUALITIES['original']:4,PEER_IMAGE:4,IMAGE_EXACT:5,SOURCE_FILE['image']:5}
VIDEO_RANK={'video_cache_decoded':1,VIDEO_RAW:2,VIDEO_HD:3,PEER_VIDEO:3,SOURCE_FILE['video']:4}


@dataclass(frozen=True,repr=False)
class PeerResult(Result):
    source: Message|None=None
    source_quality: str|None=None

    def public(self):
        return {k:v for k,v in super().public().items() if k not in ('source','source_quality')}


class SourceFiles:
    """Scan-local evidence from eligible media messages and verified direct files."""
    def __init__(self,collector,adapter,page):
        self.c=collector
        self.a=adapter
        self.rule=collector.configured_rule
        self.selected={m.key:m for m in plan(self.rule,page,zone=ZONE)[0]}
        self.index=None
        self.peers={}
        self.seconds={}
        for msg in self.selected.values():
            if msg.kind=='image' and msg.sender and msg.create_time:
                self.seconds.setdefault((msg.create_time,msg.sender),[]).append(msg)

    def repeated_image(self,m,row,stage,policy):
        """Preserve distinct message keys while avoiding a second viewer lookup."""
        from full_media import original_evidence
        if not self.c.r4d_ledger or self.selected.get(m.key)!=m:return None
        group=[candidate for offset in (0,-1,1,-2,2,-3,3)
               for candidate in self.seconds.get((m.create_time+offset,m.sender),())]
        if len(group)>64:group=[]
        nodes=media_nodes(self.a,row,'image')
        spec=high_spec(nodes,'image')
        if not spec or spec[0]>128*1024**2:return None
        # Same rule and selected page only. Size narrows the lookup but never
        # establishes identity. Recheck the other message and both digests below.
        if m.sender and m.create_time:
            nearby={x.key for x in group}
            matches=self.c.db.execute('''SELECT i.shard,i.local_id,i.seq FROM items i
                JOIN blobs b USING(rule_id,digest)
                WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.state='archived'
                AND i.quality IN (?,?) AND b.size=? ORDER BY i.seq DESC LIMIT 64''',
                (self.rule.rule_id,m.account,m.chat,IMAGE_EXACT,IMAGE_QUALITIES['original'],spec[0]))
            for shard,lid,seq in matches:
                candidate=self.selected.get((m.account,m.chat,shard,lid))
                if (candidate and candidate.kind=='image' and candidate.sender==m.sender
                    and candidate.create_time and candidate.sort_seq==seq and candidate.key not in nearby):
                    group.append(candidate)
        for other in group:
            if other.key==m.key or other.sort_seq==m.sort_seq:continue
            record=self.c.db.execute("""SELECT b.path,b.size,i.digest FROM items i JOIN blobs b USING(rule_id,digest)
                WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.shard=? AND i.local_id=?
                AND i.seq=? AND i.state='archived' AND i.quality IN (?,?)""",
                (self.rule.rule_id,*other.key,other.sort_seq,IMAGE_EXACT,IMAGE_QUALITIES['original'])).fetchone()
            if not record or record[1]!=spec[0]:continue
            origin,error=exact_row(self.a,other)
            if error or origin.get('create_time')!=other.create_time or origin.get('local_type')!=3:continue
            if high_spec(media_nodes(self.a,origin,'image'),'image')!=spec:continue
            try:src=self.c.blob_source(record[:2],record[2])
            except (OSError,CoreError):continue
            if src.stat().st_size!=spec[0]:continue
            dest=Path(tempfile.mkdtemp(dir=stage))/'same.jpg'
            shutil.copyfile(src,dest)
            if digest(dest)!=record[2]:return None
            evidence=original_evidence(nodes,dest)
            if evidence=='mismatch' or (policy.image=='original_only' and evidence!='exact'):return None
            ext,reason=image_check(dest)
            if reason:return None
            quality=IMAGE_EXACT if evidence=='exact' else IMAGE_QUALITIES['original']
            return Result('local_media_verified',quality,str(dest),record[2],spec[0],
                          original_name=f'图片_{m.local_id}_原图档{ext}')
        return None

    def peer_index(self,kind):
        index={}
        for source in self.selected.values():
            if source.kind!=kind or not source.create_time:continue
            row,error=exact_row(self.a,source)
            if error or row.get('create_time')!=source.create_time or row.get('local_type')!={'image':3,'video':43}[kind]:continue
            nodes=media_nodes(self.a,row,kind)
            origin=source_md5(nodes)
            spec=high_spec(nodes,kind)
            if origin and spec:index.setdefault(origin,{}).setdefault(spec,[]).append(source)
        return index

    def peer(self,m,row,origin,stage,policy,ffmpeg,ffprobe):
        # Use only a directly verifiable tier, never a reference to another reference.
        if self.selected.get(m.key)!=m or not self.c.r4d_ledger:return None
        if m.kind=='image' and policy.image=='original_only':return None
        if m.kind not in self.peers:self.peers[m.kind]=self.peer_index(m.kind)
        matches=self.peers[m.kind].get(origin,{})
        if len(matches)!=1:return None
        (size,md5),candidates=next(iter(matches.items()))
        nodes=media_nodes(self.a,row,m.kind)
        declared=high_spec(nodes,m.kind)
        if source_md5(nodes)!=origin or (declared and declared!=(size,md5)):return None
        if not declared and any(n.get('hdlength' if m.kind=='image' else 'rawlength','') not in ('','0') for n in nodes):return None
        tier={'image_tier':IMAGE_QUALITIES['original']} if m.kind=='image' else {'video_tier':VIDEO_HD}
        for source in candidates:
            if source.key==m.key:continue
            current,error=exact_row(self.a,source)
            if error or current.get('create_time')!=source.create_time:continue
            proof=media_nodes(self.a,current,m.kind)
            if source_md5(proof)!=origin or high_spec(proof,m.kind)!=(size,md5):continue
            sub=Path(tempfile.mkdtemp(prefix='peer-',dir=stage))
            result=extract_media(self.a,source,sub,policy,ffmpeg=ffmpeg,ffprobe=ffprobe,**tier)
            if result.status!='local_media_verified' or result.size_bytes!=size:continue
            with Path(result.path).open('rb') as stream:
                actual=hashlib.file_digest(stream,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()
            if actual!=md5:continue
            return PeerResult(result.status,PEER_IMAGE if m.kind=='image' else PEER_VIDEO,result.path,
                              result.sha256,size,original_name=result.original_name,source=source,source_quality=result.quality)
        return None

    def build(self):
        c,r=self.c,self.rule
        index={}
        if not c.r4d_ledger or 'file' not in r.kinds:return index
        if not c.db.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_source_versions'").fetchone():return index
        rows=c.db.execute("""SELECT i.shard,i.local_id,i.seq,i.digest,b.path,b.size,v.body FROM items i
            JOIN blobs b USING(rule_id,digest)
            JOIN r4d_source_versions v USING(rule_id,account,chat,shard,local_id,digest,quality)
            WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.state='archived'
            AND i.quality='attachment_message_md5_size'""",(r.rule_id,r.account,r.chat))
        for shard,lid,seq,h,path,size,body in rows:
            source=self.selected.get((r.account,r.chat,shard,lid))
            if not source or source.kind not in ('file_candidate','file') or source.sort_seq!=seq or not source.create_time:continue
            record=json.loads(body)
            name=record.get('original_name')
            if (not name or record.get('create_time')!=source.create_time or record.get('size')!=size
                    or record.get('provenance')=='legacy_backfill'):continue
            ext=Path(name).suffix.lower()
            if ext not in ('.jpg','.jpeg','.png','.gif','.webp','.bmp','.mp4'):continue
            row,error=exact_row(self.a,source)
            if error or row.get('create_time')!=source.create_time:continue
            info=declared_file_info(self.a,row)
            if not isinstance(info,(tuple,list)) or len(info)!=3 or tuple(info[:2])!=(name,size):continue
            md5=info[2]
            if isinstance(md5,str) and re.fullmatch('[a-fA-F0-9]{32}',md5):
                index.setdefault(md5.lower(),{})[h]=(path,size,name,ext)
        return index

    def resolve(self,m,expected,stage,ffmpeg,ffprobe):
        from r4d_archive import publication,local_state
        from r4e_legacy import held
        from target_publish import relative_blob
        if self.selected.get(m.key)!=m or m.kind not in SOURCE_FILE:return None
        if self.index is None:self.index=self.build()
        matches=self.index.get(expected,{})
        if len(matches)!=1:return None
        h,(path,size,name,ext)=next(iter(matches.items()))
        c,r=self.c,self.rule
        if relative_blob(path,r.rule_id).parts[1]!='文件' or held(c.db,r.rule_id,h):return None
        if (ext=='.mp4')!=(m.kind=='video') or not 0<size<=(2*1024**3 if m.kind=='video' else 128*1024**2):return None
        pub=publication(c.db,r.rule_id,h)
        if pub and (pub[3]!='saved' or local_state(Path(r.destination),Path(pub[0]),h,size)!='present'):return None
        try:src=c.blob_source((path,size),h)
        except (CoreError,OSError):return None
        if src.stat().st_size!=size:return None
        dest=stage/('source'+ext)
        md5=hashlib.md5(usedforsecurity=False)
        sha=hashlib.sha256()
        remaining=size
        with src.open('rb') as stream,dest.open('xb') as out:
            while remaining:
                block=stream.read(min(remaining,1024**2))
                if not block:return None
                sha.update(block);md5.update(block);out.write(block)
                remaining-=len(block)
            if stream.read(1) or sha.hexdigest()!=h or md5.hexdigest()!=expected:return None
        if m.kind=='image':
            fmt,reason=image_check(dest)
            if reason or fmt!=('.jpg' if ext=='.jpeg' else ext):return None
        else:
            info,reason=video_check(dest,ffmpeg,ffprobe)
            if reason or min(info['display_width'],info['display_height'])<1080:return None
        return Result('local_media_verified',SOURCE_FILE[m.kind],str(dest),h,size,original_name=name)

class RecoveryCollector(FullMediaCollector):
    def __init__(self,root,rule,wxid):
        super().__init__(root,rule,wxid)
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS observed_messages(rule_id TEXT, account TEXT, chat TEXT, shard TEXT, local_id INTEGER, body TEXT NOT NULL, PRIMARY KEY(rule_id,account,chat,shard,local_id))')
            self.db.execute('CREATE TABLE IF NOT EXISTS media_versions(rule_id TEXT, account TEXT, chat TEXT, shard TEXT, local_id INTEGER, digest TEXT, quality TEXT, PRIMARY KEY(rule_id,account,chat,shard,local_id,digest))')
    r4d_ledger=False
    single_copy=False

    def configure_storage(self,root):
        # Freeze the policy once per group. Existing blob paths never change.
        from target_publish import checked
        option=checked(Path(root)/'data'/'internal-backup.txt')
        try:value=option.read_text(encoding='utf-8-sig').strip()
        except FileNotFoundError:value='off'
        if value not in ('on','off'):raise CoreError('INVALID_BACKUP_OPTION')
        self.single_copy=self.r4d_ledger and value=='off'

    def _destination(self,r,m,kind,result,p):
        dest=super()._destination(r,m,kind,result,p)
        if not self.single_copy:return dest
        return self.root/'outbox'/dest.relative_to(self.root/'archive')

    def blob_source(self,b,h):
        from target_publish import checked,relative_blob,verify
        from r4d_archive import publication
        path,size=b
        src=self._safe(self.root/path)
        if path.startswith('outbox/') and not src.exists():
            rule=self.configured_rule
            relative_blob(path,rule.rule_id)
            row=publication(self.db,rule.rule_id,h)
            if not row or row[3]!='saved' or row[2]!=size:raise CoreError('ARCHIVE_MISSING_OR_CHANGED')
            src=checked(Path(row[0]))
            if not src.is_relative_to(checked(Path(rule.destination))):raise CoreError('PUBLICATION_OUTSIDE_CURRENT_ROOT')
        verify(src,h,size)
        return src

    def _check_blob(self,b,h):
        if b[0].startswith('outbox/'):
            self.blob_source(b,h)
        else:super()._check_blob(b,h)

    def absent_observations(self,rule,page):
        """A locally deleted message and a missing upstream shard look alike.
        Report the difference without erasing history or attempting a restore.
        """
        if rule!=self.configured_rule:raise CoreError('CONFIGURED_RULE_MISMATCH')
        seen={m.key:m for m in page.messages}
        rows=self.db.execute("""SELECT o.body FROM observed_messages o
            WHERE o.rule_id=? AND o.account=? AND o.chat=?""",
            (rule.rule_id,rule.account,rule.chat))
        missing=[]
        for body, in rows:
            m=Message(**json.loads(body))
            if m.key not in seen:missing.append(m)
            elif not same_observation(m,seen[m.key]):raise CoreError('MESSAGE_IDENTITY_CHANGED')
        eligible,_=plan(rule,Page(tuple(missing),'PREVIOUS_OBSERVATIONS'),zone=ZONE)
        return len(eligible)

    def peer_checkpoint(self,r,m,source,ref):
        identity=(r.rule_id,m.key,m.sort_seq,source.key,source.sort_seq,ref.kind,ref.server_id,
                  ref.sent,ref.size,ref.md5)
        token=hashlib.sha256(json.dumps(identity).encode()).hexdigest()
        return self._safe(self.root/'forward-resume'/(token+'.json'))

    def resume_peer(self,r,m,ref,checkpoint):
        if not checkpoint.is_file() or checkpoint.stat().st_size>4096:return None
        try:
            h,name,quality=json.loads(checkpoint.read_text(encoding='utf8'))
            if not re.fullmatch('[0-9a-f]{64}',h) or not isinstance(name,str):return None
            candidate=Result('local_media_verified',quality,None,h,ref.size,original_name=name)
            path=self._safe(self._destination(r,m,ref.kind,candidate,None))
            if path.stat().st_size!=ref.size or digest(path)!=h:return None
            return Result('local_media_verified',quality,str(path),h,ref.size,original_name=name)
        except (ValueError,OSError,TypeError):return None

    def peer_originals(self,r,m,group):
        """Read only resolved references, outside the archive write transaction."""
        from full_media import media_allowed
        from target_publish import copy_one,checked
        from r4d_archive import metadata
        prepared={}
        failed=False
        for source,ref in sorted(group.links,key=lambda t:t[1].kind=='image'):
            if (source.account,source.chat)==(r.account,r.chat):continue
            if (not group.fetch or source.kind!=ref.kind or source.create_time!=ref.sent
                or ref.kind not in ('image','video') or ref.kind not in r.kinds):return None
            key=source.key,ref.server_id,ref.size,ref.md5
            if key in prepared:continue
            checkpoint=self.peer_checkpoint(r,m,source,ref)
            try:
                result=self.resume_peer(r,m,ref,checkpoint)
                if result and hasattr(group.fetch,'valid') and not group.fetch.valid(source,ref):return None
                if not result:result=group.fetch(source,ref)
            except (OSError,ValueError,AdapterError,TypeError):result=None
            if (not result or result.status!='local_media_verified' or not result.original_name
                or result.quality not in ((IMAGE_EXACT,) if ref.kind=='image' else (VIDEO_HD,VIDEO_RAW))
                or not media_allowed(result.quality,ref.kind,self.policy,r.kinds)
                or result.size_bytes!=ref.size or not re.fullmatch('[0-9a-f]{64}',result.sha256 or '')):
                failed=True
                continue
            p=checked(Path(result.path))
            if p.stat().st_size!=ref.size or p.stat().st_nlink!=1:return None
            with p.open('rb') as f:
                if hashlib.file_digest(f,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()!=ref.md5:return None
            dest=self._safe(self._destination(r,m,ref.kind,result,p))
            copy_one(p,dest,result.sha256,ref.size)
            if not checkpoint.exists():
                checkpoint.parent.mkdir(exist_ok=True)
                with checkpoint.open('x',encoding='utf8') as stream:
                    json.dump([result.sha256,result.original_name,result.quality],stream)
                    stream.flush()
                    os.fsync(stream.fileno())
            prepared[key]=(result,dest.relative_to(self.root).as_posix(),metadata(dest,ref.kind))
        return None if failed else prepared

    def _prepare_local_forwards(self,r,m,group,work_dir):
        """Extract and stage locally verified media from a merged forward's Rec/ or msg/file/."""
        from target_publish import copy_one,checked
        from r4d_archive import metadata
        expected_q={'image':FORWARD_LOCAL_IMAGE,'video':FORWARD_LOCAL_VIDEO,'file':FORWARD_LOCAL_FILE}
        prepared={}
        unresolved=list(group.unresolved)
        failed_keys={}
        for ref in group.local_refs:
            if ref.kind not in r.kinds:
                unresolved.append((ref,'QUALITY_POLICY'))
                continue
            k=(ref.kind,ref.size,ref.md5)
            if k in prepared:continue
            if k in failed_keys:
                unresolved.append((ref,failed_keys[k]))
                continue
            if not group.local_fetch:
                failed_keys[k]=FORWARD_PENDING
                unresolved.append((ref,FORWARD_PENDING))
                continue
            try:
                result,err=group.local_fetch(ref,work_dir)
            except (OSError,ValueError,AdapterError,CoreError,TypeError):
                result,err=None,'ARTIFACT_IO_FAILED'
            if err or not result:
                why=err or FORWARD_NOT_DOWNLOADED
                failed_keys[k]=why
                unresolved.append((ref,why))
                continue
            want_status='message_metadata_verified' if ref.kind=='file' else 'local_media_verified'
            if (result.status!=want_status or result.quality!=expected_q[ref.kind]
                    or not result.original_name or not result.path
                    or not re.fullmatch('[0-9a-f]{64}',result.sha256 or '')
                    or type(result.size_bytes) is not int or result.size_bytes<=0):
                failed_keys[k]='INVALID_RESULT'
                unresolved.append((ref,'ITEM_EXECUTION_FAILED'))
                continue
            allowed=('file' in r.kinds) if ref.kind=='file' else media_allowed(result.quality,ref.kind,self.policy,r.kinds)
            if not allowed:
                failed_keys[k]='QUALITY_POLICY'
                unresolved.append((ref,'QUALITY_POLICY'))
                continue
            try:
                p=checked(Path(result.path))
                if not p.resolve().is_relative_to(work_dir.resolve()) or not p.is_file() or p.stat().st_size!=result.size_bytes or digest(p)!=result.sha256:
                    failed_keys[k]='STAGING_MISMATCH'
                    unresolved.append((ref,'ARTIFACT_IO_FAILED'))
                    continue
                existing=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,result.sha256)).fetchone()
                reuse=False
                if existing and existing[1]==result.size_bytes:
                    try:
                        self._check_blob(existing,result.sha256)
                        blob_rel=existing[0]
                        reuse=True
                    except (CoreError,OSError):
                        reuse=False
                if not reuse:
                    dest=self._safe(self._destination(r,m,ref.kind,result,p))
                    copy_one(p,dest,result.sha256,result.size_bytes)
                    blob_rel=dest.relative_to(self.root).as_posix()
                    meta=metadata(dest,ref.kind)
                else:
                    meta=metadata(p,ref.kind)
                prepared[k]=(result,blob_rel,meta,not reuse)
            except (CoreError,OSError,ValueError,TypeError):
                failed_keys[k]='ARTIFACT_IO_FAILED'
                unresolved.append((ref,'ARTIFACT_IO_FAILED'))
        return prepared,unresolved

    def finish_forward(self,r,m,group):
        """Bind all occurrences to verified originals or local Rec/ payloads in one transaction."""
        from r4d_archive import now,init
        has_local=bool(group.local_refs or group.unresolved)
        if not self.r4d_ledger or not (group.links or group.local_refs):return False
        prepared=self.peer_originals(r,m,group) if group.links else {}
        if prepared is None and not has_local:return False
        peer_failed=prepared is None
        if peer_failed:prepared={}
        local_prepared={}
        local_unresolved=list(group.unresolved)
        if has_local:
            with tempfile.TemporaryDirectory(prefix='fwd-local-',dir=self.root/'staging') as work:
                local_prepared,local_unresolved=self._prepare_local_forwards(r,m,group,Path(work))
        key=(r.rule_id,*m.key)
        total_count=group.total_count or (len(group.links)+len(group.local_refs)+len(group.unresolved))
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            old=self.db.execute('SELECT seq,state,reason FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',key).fetchone()
            if not old or old[0]!=m.sort_seq or old[1]!='pending' or old[2] not in (FORWARD_PENDING,FORWARD_NOT_DOWNLOADED):return False
            init(self.db)
            versions={}
            for source,ref in group.links:
                peer=prepared.get((source.key,ref.server_id,ref.size,ref.md5))
                if peer:
                    result,path,meta=peer
                    h=result.sha256
                    self.db.execute('INSERT OR IGNORE INTO blobs VALUES(?,?,?,?)',(r.rule_id,h,path,ref.size))
                    blob=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,h)).fetchone()
                    self._check_blob(blob,h)
                    _,record=versions.setdefault(h,(ref.md5,dict(asdict(m),forward_entries=[],obtained=now())))
                    record.update(provenance='forward_reference',media_kind=ref.kind,media_quality=result.quality,
                                  size=ref.size,metadata=meta,original_name=result.original_name,upstream_name=result.original_name)
                    record['forward_entries'].append(dict(position=ref.position,shard=source.shard,
                        local_id=source.local_id,seq=source.sort_seq,original_name=result.original_name,
                        source_kind=ref.kind,peer=True,server_id=str(ref.server_id),sent=ref.sent,md5=ref.md5))
                    continue
                if (source.account,source.chat)!=(r.account,r.chat) or source.key==m.key:
                    if has_local:
                        local_unresolved.append((ref,FORWARD_PENDING))
                        continue
                    return False
                row=self.db.execute("""SELECT i.digest,b.path,b.size,v.body,i.quality FROM items i
                    JOIN blobs b USING(rule_id,digest)
                    JOIN r4d_source_versions v USING(rule_id,account,chat,shard,local_id,digest,quality)
                    WHERE i.rule_id=? AND i.account=? AND i.chat=? AND i.shard=? AND i.local_id=?
                    AND i.seq=? AND i.state='archived'""",
                    (r.rule_id,*source.key,source.sort_seq)).fetchone()
                if not row:
                    if has_local:
                        local_unresolved.append((ref,FORWARD_PENDING))
                        continue
                    return False
                h,path,size,body,quality=row
                info=json.loads(body)
                name=info.get('original_name' if ref.kind=='file' else 'upstream_name')
                if (size,info.get('create_time'))!=(ref.size,ref.sent):
                    if has_local:
                        local_unresolved.append((ref,FORWARD_PENDING))
                        continue
                    return False
                if ref.kind=='file':
                    if quality!='attachment_message_md5_size' or ref.name!=name:
                        if has_local:
                            local_unresolved.append((ref,FORWARD_PENDING))
                            continue
                        return False
                elif (ref.kind!=source.kind or source.kind not in r.kinds or not name or
                      quality not in {'image':(IMAGE_EXACT,IMAGE_QUALITIES['original']),
                                      'video':(VIDEO_HD,VIDEO_RAW)}[ref.kind]):
                    if has_local:
                        local_unresolved.append((ref,FORWARD_PENDING))
                        continue
                    return False
                if h not in versions:
                    sha=hashlib.sha256()
                    md5=hashlib.md5(usedforsecurity=False)
                    try:src=self.blob_source((path,size),h)
                    except (CoreError,OSError):
                        if has_local:
                            local_unresolved.append((ref,FORWARD_PENDING))
                            continue
                        return False
                    with src.open('rb') as stream:
                        while chunk:=stream.read(1024*1024):
                            sha.update(chunk)
                            md5.update(chunk)
                    if sha.hexdigest()!=h:
                        if has_local:
                            local_unresolved.append((ref,FORWARD_PENDING))
                            continue
                        return False
                    versions[h]=(md5.hexdigest(),dict(asdict(m),original_name=name,size=size,
                        obtained=now(),provenance='forward_reference',forward_entries=[]))
                actual,record=versions[h]
                if actual!=ref.md5:
                    if has_local:
                        local_unresolved.append((ref,FORWARD_PENDING))
                        continue
                    return False
                record['forward_entries'].append(dict(position=ref.position,shard=source.shard,
                    local_id=source.local_id,seq=source.sort_seq,original_name=name,source_kind=ref.kind))
            for ref in group.local_refs:
                item=local_prepared.get((ref.kind,ref.size,ref.md5))
                if not item:continue
                result,path,meta,_=item
                h=result.sha256
                self.db.execute('INSERT OR IGNORE INTO blobs VALUES(?,?,?,?)',(r.rule_id,h,path,result.size_bytes))
                blob=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,h)).fetchone()
                self._check_blob(blob,h)
                _,record=versions.setdefault(h,(ref.md5,dict(asdict(m),forward_entries=[],obtained=now())))
                if 'provenance' not in record:
                    record.update(provenance='forward_local_record',media_kind=ref.kind,media_quality=result.quality,
                                  size=result.size_bytes,metadata=meta,
                                  original_name=result.original_name if ref.kind=='file' else None,
                                  upstream_name=result.original_name)
                record['forward_entries'].append(dict(position=list(ref.position),local_record=True,
                    source_kind=ref.kind,original_name=result.original_name,
                    sent=ref.sent or m.create_time,size=ref.size,md5=ref.md5))
            resolved_entries=sum(len(rec['forward_entries']) for _,rec in versions.values())
            if not has_local:
                for h,(_,record) in versions.items():
                    record['forward_count']=len(group.links)
                    self.db.execute('INSERT INTO r4d_source_versions VALUES(?,?,?,?,?,?,?,?)',
                                    (*key,h,FORWARDED_GROUP,json.dumps(record,ensure_ascii=False)))
                self._item(r,m,'linked',quality=FORWARDED_GROUP)
            elif not local_unresolved and not peer_failed and resolved_entries==total_count and versions:
                self.db.execute('DELETE FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND quality=?',
                                (*key,FORWARDED_GROUP))
                for h,(_,record) in versions.items():
                    record['forward_count']=total_count
                    self.db.execute('INSERT INTO r4d_source_versions VALUES(?,?,?,?,?,?,?,?)',
                                    (*key,h,FORWARDED_GROUP,json.dumps(record,ensure_ascii=False)))
                self._item(r,m,'linked',quality=FORWARDED_GROUP)
            else:
                reasons_list=[why for _,why in local_unresolved] or [FORWARD_PENDING]
                reason=(FORWARD_NOT_DOWNLOADED if FORWARD_NOT_DOWNLOADED in reasons_list
                        else ('QUALITY_POLICY' if all(x=='QUALITY_POLICY' for x in reasons_list) else reasons_list[0]))
                if versions:
                    self.db.execute('DELETE FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND quality=?',
                                    (*key,FORWARDED_GROUP))
                    for h,(_,record) in versions.items():
                        record['forward_count']=total_count
                        record['forward_partial']=True
                        record['forward_resolved']=resolved_entries
                        record['forward_unresolved']=len(local_unresolved)
                        self.db.execute('INSERT INTO r4d_source_versions VALUES(?,?,?,?,?,?,?,?)',
                                        (*key,h,FORWARDED_GROUP,json.dumps(record,ensure_ascii=False)))
                self._item(r,m,'pending',reason)
                return ('partial' if versions else 'pending',reason,resolved_entries,bool(local_prepared))
        for source,ref in group.links:
            if (source.account,source.chat)!=(r.account,r.chat):
                try:self.peer_checkpoint(r,m,source,ref).unlink(missing_ok=True)
                except OSError:pass
        if has_local:
            return ('linked',None,resolved_entries,any(x[3] for x in local_prepared.values()))
        return True

    def already_archived(self,r,m):
        old=self.db.execute('SELECT seq,state,digest FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(r.rule_id,*m.key)).fetchone()
        if old and old[1]=='linked':
            if old[0]!=m.sort_seq:raise CoreError('MESSAGE_IDENTITY_CHANGED')
            rows=self.db.execute("""SELECT v.digest,v.body,b.path,b.size FROM r4d_source_versions v
                LEFT JOIN blobs b USING(rule_id,digest) WHERE v.rule_id=? AND v.account=? AND v.chat=? AND v.shard=? AND v.local_id=? AND v.quality=?""",
                (r.rule_id,*m.key,FORWARDED_GROUP)).fetchall()
            records=[json.loads(row[1]) for row in rows]
            count=sum(len(rec['forward_entries']) for rec in records)
            if not count or any(rec['forward_count']!=count for rec in records):raise CoreError('ARCHIVE_RECORD_MISSING')
            from r4d_archive import saved
            from r4e_legacy import held
            for h,_,path,size in rows:
                if not path:raise CoreError('ARCHIVE_RECORD_MISSING')
                if self.r4d_ledger and (saved(self.db,r.rule_id,h) or held(self.db,r.rule_id,h)):continue
                self._check_blob((path,size),h)
            return True
        if self.r4d_ledger:
            from r4d_archive import saved
            from r4e_legacy import held
            if old and old[0]==m.sort_seq and old[1]=='archived' and (saved(self.db,r.rule_id,old[2]) or held(self.db,r.rule_id,old[2])):return True
        return super().already_archived(r,m)
    def observe(self,rule,messages):
        with self.db:
            for m in messages:
                if (m.account,m.chat)!=(rule.account,rule.chat): raise CoreError('RULE_IDENTITY_MISMATCH')
                k=(rule.rule_id,*m.key)
                old=self.db.execute('SELECT body FROM observed_messages WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',k).fetchone()
                if old:
                    previous=Message(**json.loads(old[0]))
                    if not same_observation(previous,m):raise CoreError('MESSAGE_IDENTITY_CHANGED')
                    if previous==m or previous.sender and not m.sender:continue
                self.db.execute('INSERT INTO observed_messages VALUES(?,?,?,?,?,?) ON CONFLICT(rule_id,account,chat,shard,local_id) DO UPDATE SET body=excluded.body',(*k,json.dumps(asdict(m),ensure_ascii=False)))
    def recover_messages(self,rule,adapter,current,*,budget=3000,schedule=None,upgrade=True,cancelled=None,incremental=False):
        # Include observations from interrupted runs even if item rows were never made.
        # Legacy P1-P3 records contain identity but not normalized message type.
        if adapter.account!=rule.account: raise CoreError('RULE_IDENTITY_MISMATCH')
        current=set(current); out=[]; counts=Counter()
        rows=self.db.execute('''SELECT o.shard,o.local_id,o.body,i.seq,i.state,i.quality FROM observed_messages o LEFT JOIN items i USING(rule_id,account,chat,shard,local_id) WHERE o.rule_id=? AND o.account=? AND o.chat=? AND (i.state IS NULL OR i.state='pending' OR (i.state='archived' AND i.quality IN (?,?,?))) UNION ALL SELECT i.shard,i.local_id,NULL,i.seq,i.state,i.quality FROM items i LEFT JOIN observed_messages o USING(rule_id,account,chat,shard,local_id) WHERE i.rule_id=? AND i.account=? AND i.chat=? AND o.body IS NULL AND (i.state='pending' OR (i.state='archived' AND i.quality IN (?,?,?))) ORDER BY 1,2''', (rule.rule_id,rule.account,rule.chat,IMAGE_QUALITIES['thumb'],IMAGE_QUALITIES['mid'],IMAGE_QUALITIES['mid_png'],rule.rule_id,rule.account,rule.chat,IMAGE_QUALITIES['thumb'],IMAGE_QUALITIES['mid'],IMAGE_QUALITIES['mid_png']))
        if schedule:rows=schedule.recovery_order(rows,rule)
        for shard,lid,body,seq,state,quality in rows:
            if cancelled and cancelled():raise ScanCancelled()
            if state=='archived' and not upgrade:continue
            if incremental and state=='pending':
                marker=self.db.execute('SELECT reason FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',
                                       (rule.rule_id,rule.account,rule.chat,shard,lid)).fetchone()
                reason_code=marker[0] if marker else None
                if reason_code not in ('PUBLISH_INTENT',VIDEO_EXPIRED,RAW_EXPIRED) and reason_code not in INCREMENTAL_LOCAL_PROBE_REASONS:
                    continue
            else:
                reason_code=None
            if (rule.account,rule.chat,shard,lid) in current: continue
            local_probe_mode=bool(incremental and state=='pending' and reason_code in INCREMENTAL_LOCAL_PROBE_REASONS)
            if not local_probe_mode and schedule and state in ('pending','archived') and seq is not None and not (state=='pending' and self.db.execute('SELECT reason FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(rule.rule_id,rule.account,rule.chat,shard,lid)).fetchone()==('PUBLISH_INTENT',)) and not schedule.due((rule.account,rule.chat,shard,lid),seq,'pending' if state=='pending' else 'upgrade'):
                counts['deferred']+=1;continue
            if len(out)+counts['unresolved']>=budget: counts['budget_exhausted']=1;break
            expected=seq
            try:
                previous=Message(**json.loads(body)) if body else None
                if previous:
                    if previous.key!=(rule.account,rule.chat,shard,lid) or seq is not None and previous.sort_seq!=seq:
                        raise CoreError('RECOVERY_IDENTITY_UNCONFIRMED')
                    expected=previous.sort_seq
                    if not plan(rule,Page((previous,),'RETRY_SCOPE'),zone=ZONE)[0]:
                        counts['out_of_scope']+=1
                        continue
                    if local_probe_mode:
                        if not local_pending_available(adapter,self.db,rule,previous,self.policy,reason_code):
                            continue
                        if schedule and not schedule.due(previous.key,expected,'pending',local_ready=True):
                            counts['deferred']+=1
                            continue
                    if state is None and schedule and not schedule.due(previous.key,expected,'pending'):
                        counts['deferred']+=1
                        continue
                elif local_probe_mode:
                    if getattr(adapter,'db',None) is None:continue
                raw=call(adapter.db.get_message_row,rule.chat,lid,shard=shard)
                if raw is None:raise CoreError('SOURCE_MISSING')
                if not isinstance(raw,dict) or (raw.get('shard'),raw.get('local_id'),raw.get('sort_seq'))!=(shard,lid,expected): raise CoreError('RECOVERY_IDENTITY_UNCONFIRMED')
                t=raw.get('local_type'); kind={3:'image',43:'video'}.get(t,'file_candidate' if type(t) is int and t&0xffffffff==49 else 'other')
                if kind=='other': raise CoreError('RECOVERY_TYPE_UNCONFIRMED')
                if previous and ((previous.kind if previous.kind!='file' else 'file_candidate')!=kind
                        or previous.create_time is not None and previous.create_time!=raw.get('create_time')):
                    raise CoreError('RECOVERY_IDENTITY_UNCONFIRMED')
                m=Message(rule.account,rule.chat,shard,lid,expected,kind,raw.get('sender_username') or None,raw.get('create_time'))
                if previous and not same_observation(previous,m):raise CoreError('RECOVERY_IDENTITY_UNCONFIRMED')
                if local_probe_mode and not previous:
                    if not local_pending_available(adapter,self.db,rule,m,self.policy,reason_code):
                        continue
                    if schedule and not schedule.due(m.key,expected,'pending',local_ready=True):
                        counts['deferred']+=1
                        continue
                out.append(m);counts['recovered_identity']+=1
            except (CoreError,AdapterError,ValueError,TypeError,OSError) as exc:
                counts['unresolved']+=1
                counts['source_missing' if str(exc)=='SOURCE_MISSING' else 'identity_unconfirmed' if isinstance(exc,CoreError) else 'read_failed']+=1
                if schedule and type(expected) is int:
                    schedule.mark_identity((rule.account,rule.chat,shard,lid),expected,'upgrade' if state=='archived' else 'pending',
                                           transient=isinstance(exc,(OSError,AdapterError)))
        return tuple(out),dict(counts)

    def pending_keys(self,rule):
        return {(s,lid,seq):reason for s,lid,seq,reason in self.db.execute("""SELECT shard,local_id,seq,reason FROM items
            WHERE rule_id=? AND account=? AND chat=? AND state='pending'""",(rule.rule_id,rule.account,rule.chat))}

    def retry_outcome(self,rule,before,by_reason=None):
        # Count only transitions of the original identities. Newly pending messages
        # must not cancel out a successful retry or count as historical recovery.
        result=Counter(previous=len(before))
        if before:
            for shard,lid,seq,state,reason in self.db.execute("""SELECT shard,local_id,seq,state,reason FROM items
                    WHERE rule_id=? AND account=? AND chat=?""",(rule.rule_id,rule.account,rule.chat)):
                if (shard,lid,seq) in before and state in ('archived','linked','excluded','pending'):
                    result[state]+=1
                    if by_reason is not None:
                        from r4e4_history_evidence import REASONS
                        old=before[shard,lid,seq]
                        bucket=by_reason.setdefault(old if old in REASONS else 'OTHER_PENDING',Counter())
                        bucket[state]+=1
                        if state=='pending' and old!=reason:bucket['reason_changed']+=1
            if sum(result[k] for k in ('archived','linked','excluded','pending'))!=len(before):
                raise CoreError('RECOVERY_IDENTITY_UNCONFIRMED')
        return dict(result)
    def upgrade_media(self,r,m,result):
        # Only improve an archived message's observed source tier. Retire owned files only after verified publication.
        if m.kind not in ('image','video') or not self._accepted(result) or not self._quality_allowed(r,m.kind,result): return 'not_improved'
        k=(r.rule_id,*m.key)
        old=self.db.execute('SELECT seq,state,digest,quality FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',k).fetchone()
        if not old or old[0]!=m.sort_seq or old[1]!='archived': raise CoreError('UPGRADE_IDENTITY_UNCONFIRMED')
        ranks=VIDEO_RANK if m.kind=='video' else RANK
        if old[3] not in ranks or ranks.get(result.quality,0)<=ranks[old[3]]:return 'not_improved'
        self.already_archived(r,m)
        if not result.path or not re.fullmatch('[0-9a-f]{64}',result.sha256 or '') or type(result.size_bytes) is not int or result.size_bytes<=0: raise CoreError('INVALID_RESULT')
        p=self._safe(Path(result.path)); h=result.sha256
        if not p.is_absolute() or not p.resolve().is_relative_to(self.root/'staging') or not p.is_file() or p.stat().st_size!=result.size_bytes or digest(p)!=h: raise CoreError('STAGING_MISMATCH')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            b=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,h)).fetchone()
            created=None
            if not b:
                dest=self._safe(self._destination(r,m,m.kind,result,p));dest.parent.mkdir(parents=True,exist_ok=True);self._safe(dest)
                fd,tmp=tempfile.mkstemp(prefix='.wmf-upgrade-',dir=dest.parent);os.close(fd);tmp=Path(tmp)
                try:
                    with p.open('rb') as a,tmp.open('wb') as z: shutil.copyfileobj(a,z);z.flush();os.fsync(z.fileno())
                    if digest(tmp)!=h or tmp.stat().st_size!=result.size_bytes: raise CoreError('COPY_MISMATCH')
                    try: os.link(tmp,dest);created=dest
                    except FileExistsError: pass
                finally: tmp.unlink(missing_ok=True)
                b=(dest.relative_to(self.root).as_posix(),result.size_bytes);self._check_blob(b,h)
                self.db.execute('INSERT INTO blobs VALUES(?,?,?,?)',(r.rule_id,h,*b))
            else: self._check_blob(b,h)
            self.db.execute('INSERT OR IGNORE INTO media_versions VALUES(?,?,?,?,?,?,?)',(*k,old[2],old[3]))
            self.db.execute('INSERT OR IGNORE INTO media_versions VALUES(?,?,?,?,?,?,?)',(*k,h,result.quality))
            self._item(r,m,'archived',None,h,result.quality)
            if self.r4d_ledger:
                from r4d_archive import record_source
                record_source(self.db,r,m,result,created=created)
        return 'tier_evidence_updated' if h==old[2] else 'upgraded_'+m.kind

class PauseGate:
    """Pause at safe checkpoints. A stop request always takes priority."""
    def __init__(self,path):
        self.path=path
        self.pause=path.with_name('pause.request')

    def is_file(self):
        import time
        limit=time.monotonic()+3600
        while self.pause.exists():
            if self.path.is_file() or time.monotonic()>=limit:return True
            time.sleep(.2)
        return self.path.is_file()


def _select_work(db,rule,messages,mode,*,adapter=None,policy=None):
    if mode not in ('incremental','fill'):
        handled={(a,c,s,i):seq for a,c,s,i,seq in db.execute(
            "SELECT account,chat,shard,local_id,seq FROM items WHERE rule_id=? AND state='handled'",(rule.rule_id,))}
        if any(m.key in handled and handled[m.key]!=m.sort_seq for m in messages):
            raise CoreError('MESSAGE_IDENTITY_CHANGED')
        return (tuple(m for m in messages if m.key not in handled) if handled else messages),set()
    states={(a,c,s,i):(seq,state,reason) for a,c,s,i,seq,state,reason in db.execute(
        'SELECT account,chat,shard,local_id,seq,state,reason FROM items WHERE rule_id=?',(rule.rule_id,))}
    todo=[]
    local_ready=set()
    for m in messages:
        row=states.get(m.key)
        if row and row[0]!=m.sort_seq:raise CoreError('MESSAGE_IDENTITY_CHANGED')
        if mode=='incremental':
            if not row or row[1:] in (('pending','PUBLISH_INTENT'),('pending',VIDEO_EXPIRED),('pending',RAW_EXPIRED)):
                todo.append(m)
            elif (row[1]=='pending' and row[2] in INCREMENTAL_LOCAL_PROBE_REASONS
                  and adapter is not None and policy is not None
                  and local_pending_available(adapter,db,rule,m,policy,row[2])):
                todo.append(m)
                local_ready.add(m.key)
        elif row and row[1]=='pending':
            todo.append(m)
    if mode=='fill':
        # Traverse once from recent to old. Keep adjacent items together.
        todo.sort(key=lambda m:(m.create_time or 0,m.sort_seq,m.shard,m.local_id),reverse=True)
    return tuple(todo),local_ready


def select_work(db,rule,messages,mode,*,adapter=None,policy=None):
    return _select_work(db,rule,messages,mode,adapter=adapter,policy=policy)[0]


def execute_scan(collector,rule,adapter,page,extract,*,retry=True,upgrade=True,video_upgrade=None,original_upgrade=None,tick=None,schedule=None,event=None,source_files=None,cancelled=None,collection_mode='history'):
    stop=CancelCheck(cancelled)
    if stop.is_set():raise ScanCancelled()
    selected,planned=plan(rule,page,zone=ZONE)
    pending_before=collector.pending_keys(rule)
    if collection_mode!='fill':collector.observe(rule,selected)
    old,rec=collector.recover_messages(rule,adapter,{m.key for m in page.messages},schedule=schedule,upgrade=upgrade,cancelled=cancelled,incremental=collection_mode=='incremental') if retry else ((),{})
    extra,extra_plan=plan(rule,Page(old,'RECOVERY','EXACT_IDENTITY_RETRY'),zone=ZONE)
    if collection_mode!='fill':collector.observe(rule,extra)
    messages=selected+extra; prior=set(collector.db.execute("SELECT account,chat,shard,local_id FROM items WHERE rule_id=? AND state='archived' AND quality IN (?,?,?)",(rule.rule_id,IMAGE_QUALITIES['thumb'],IMAGE_QUALITIES['mid'],IMAGE_QUALITIES['mid_png']))); counts=Counter(); reasons=Counter(); errors=Counter(); status='COMPLETE_OBSERVED'; done=0
    if upgrade and video_upgrade:
        prior.update(collector.db.execute("SELECT account,chat,shard,local_id FROM items WHERE rule_id=? AND state='archived' AND quality='video_cache_decoded'",(rule.rule_id,)))
    if source_files:
        # Finish file verification before looking up media, regardless of send order.
        messages=tuple(sorted(messages,key=lambda m:m.kind in SOURCE_FILE))
        if upgrade:
            prior.update(collector.db.execute("SELECT account,chat,shard,local_id FROM items WHERE rule_id=? AND state='archived' AND quality IN (?,?,?,?,?)",
                                              (rule.rule_id,IMAGE_QUALITIES['original'],VIDEO_RAW,VIDEO_HD,PEER_IMAGE,PEER_VIDEO)))
    messages,local_ready_keys=_select_work(collector.db,rule,messages,collection_mode,adapter=adapter,policy=collector.policy)
    # An explicit WeChat expiry survives cooldowns, restarts and forced fills.
    # Imported video data may become available even after the remote copy expires.
    expired={(a,c,s,i,seq):why for a,c,s,i,seq,why in collector.db.execute(
        "SELECT account,chat,shard,local_id,seq,reason FROM items WHERE rule_id=? AND state='pending' AND reason IN (?,?)",
        (rule.rule_id,VIDEO_EXPIRED,RAW_EXPIRED))}
    before_expiry_filter=len(messages)
    if expired:
        messages=tuple(m for m in messages if (*m.key,m.sort_seq) not in expired or
                       (m.kind=='video' and imported_video_available(adapter,m)))
    skipped_expired=before_expiry_filter-len(messages)
    retried=set()
    deferred=Counter(); total_selected=len(messages)
    if schedule:
        active=[]
        for m in messages:
            row=collector.db.execute('SELECT seq,state,reason FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(rule.rule_id,*m.key)).fetchone()
            if row and row[0]==m.sort_seq and row[1]=='pending' and row[2]!='PUBLISH_INTENT' and not schedule.due(m.key,m.sort_seq,'pending',local_ready=m.key in local_ready_keys):
                deferred['pending']+=1
            else:active.append(m)
        messages=tuple(active)
    prior_forward_resolved={}
    if local_ready_keys and collector.db.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_source_versions'").fetchone():
        for m in messages:
            if m.key in local_ready_keys and m.kind in ('file','file_candidate'):
                cnt=0
                for (body,) in collector.db.execute(
                    'SELECT body FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND quality=?',
                    (rule.rule_id,*m.key,FORWARDED_GROUP)):
                    cnt+=len(json.loads(body).get('forward_entries') or ())
                prior_forward_resolved[m.key]=cnt
    if event:event('collection',processed=0,total=len(messages),counts={})
    attempted=[]
    groups={}
    linked_entries=0
    def extract_tracked(m,stage):
        attempted.append(m)
        identity=(m.shard,m.local_id,m.sort_seq)
        if identity in pending_before:retried.add(identity)
        result=extract(m,stage)
        if (*m.key,m.sort_seq) in expired and getattr(result,'status',None)=='pending':
            return pending(expired[(*m.key,m.sort_seq)])
        if isinstance(result,ForwardLinks):
            groups[m.key]=(m,result)
            return pending(FORWARD_PENDING)
        return result
    # Each transaction batch retains the original well-tested P3 executor.
    for i in range(0,len(messages),60):
        batch=messages[i:i+60];attempted.clear()
        def report_tick(a,n,c):
            combined=dict(counts+Counter(c))
            if tick:tick(done+a,len(messages),combined)
            if event:event('collection',processed=done+a,total=len(messages),counts=combined,throttle=True)
        def item_tick(stage,m,index,total):
            if event:event(stage,material_type=m.kind,material_index=done+index,total=len(messages),throttle=stage!='item')
        result=run_configured(collector,rule,Page(batch,'BATCH','RECHECKED_OFFSET_NOT_SNAPSHOT'),extract_tracked,cancel=stop,progress=report_tick if tick or event else None,item_progress=item_tick if event else None)
        if schedule:
            for m in attempted:
                if m.key in groups:continue
                row=collector.db.execute('SELECT seq,state,reason FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(rule.rule_id,*m.key)).fetchone()
                if row and row[0]==m.sort_seq and row[1]=='pending' and row[2]!='PUBLISH_INTENT':
                    schedule.mark(m,'pending',
                                  transient=row[2] in ('UPSTREAM_CALL_FAILED','ARTIFACT_IO_FAILED','IMAGE_READ_TIMEOUT','IMAGE_KEY_UNAVAILABLE'),
                                  local_failed=m.key in local_ready_keys)
        counts.update(result['counts']);reasons.update(result['pending_reasons']);errors.update(result['error_types']);done+=result['processed']
        if result['status']=='CANCELLED' or stop.is_set():status='CANCELLED';break
    # The original may follow the reference in another batch. On interruption
    # the durable pending item is eligible for a normal retry.
    if status!='CANCELLED':
        for m,group in groups.values():
            if stop.is_set():status='CANCELLED';break
            try:outcome=collector.finish_forward(rule,m,group)
            except OSError:outcome=False
            if outcome is True or (isinstance(outcome,tuple) and outcome[0]=='linked'):
                n_entries=len(group.links) if outcome is True else outcome[2]
                had_new=False if outcome is True else bool(outcome[3])
                linked_entries+=n_entries
                counts['archived' if had_new else 'duplicate']+=1
                counts['pending']-=1
                reasons[FORWARD_PENDING]-=1
                if not counts['pending']:del counts['pending']
                if not reasons[FORWARD_PENDING]:del reasons[FORWARD_PENDING]
            elif isinstance(outcome,tuple) and outcome[0] in ('partial','pending'):
                _,new_reason,resolved_n,_=outcome
                if resolved_n:linked_entries+=resolved_n
                if new_reason and new_reason!=FORWARD_PENDING:
                    reasons[FORWARD_PENDING]-=1
                    if not reasons[FORWARD_PENDING]:del reasons[FORWARD_PENDING]
                    reasons[new_reason]+=1
                if schedule:
                    no_progress=m.key in local_ready_keys and resolved_n<=prior_forward_resolved.get(m.key,0)
                    schedule.mark(m,'pending',transient=(bool(group.fetch) or new_reason==FORWARD_NOT_DOWNLOADED) and not no_progress,local_failed=no_progress)
            elif schedule:schedule.mark(m,'pending',transient=bool(group.fetch) and m.key not in local_ready_keys,local_failed=m.key in local_ready_keys)
    if event:event('collection',processed=done,total=len(messages),counts=dict(counts))
    upgrade_reasons=Counter();upgrades=Counter();r=Rule(rule.rule_id,rule.account,rule.chat,rule.enabled,rule.kinds,rule.image_policy,rule.by_sender)
    if upgrade and status!='CANCELLED':
        if event:event('quality_upgrade')
        for m in messages:
            if stop.is_set():status='CANCELLED';break
            if m.kind not in ('image','video') or m.key not in prior:continue
            old=collector.db.execute('SELECT quality FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND state=\'archived\'',(r.rule_id,*m.key)).fetchone()
            if not old:continue
            if m.kind=='video':
                if not video_upgrade or VIDEO_RANK.get(old[0]) not in (1,2,3):continue
            elif RANK.get(old[0],0) not in (1,2,3,4):continue
            if collector.r4d_ledger:
                from r4e_legacy import held
                from r4d_archive import publication, local_state
                h=collector.db.execute('SELECT digest FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(r.rule_id,*m.key)).fetchone()[0]
                pub=publication(collector.db,r.rule_id,h)
                has_source=collector.db.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_source_versions'").fetchone() and collector.db.execute('SELECT 1 FROM r4d_source_versions WHERE rule_id=? AND digest=?',(r.rule_id,h)).fetchone()
                # Do not supersede the only in-flight payload before it is published.
                transient=collector.db.execute("SELECT 1 FROM blobs WHERE rule_id=? AND digest=? AND path LIKE 'outbox/%'",(r.rule_id,h)).fetchone()
                if transient and (not pub or pub[3]!='saved'):
                    deferred['upgrade_pending_save']+=1;continue
                if (not pub and not has_source) or held(collector.db,r.rule_id,h) or (pub and pub[3]=='saved' and local_state(Path(rule.destination),Path(pub[0]),h,pub[2])!='present'):
                    deferred['upgrade_preserve_missing']+=1;continue
            if schedule and not schedule.due(m.key,m.sort_seq,'upgrade'):
                deferred['upgrade']+=1;continue
            try:
                with tempfile.TemporaryDirectory(prefix='upgrade-',dir=collector.root/'staging') as t:
                    if event:event('quality_upgrade',material_type=m.kind,throttle=True)
                    read=video_upgrade if m.kind=='video' else extract
                    if old[0] in (IMAGE_QUALITIES['mid_png'],IMAGE_QUALITIES['original'],PEER_IMAGE) and original_upgrade:read=original_upgrade
                    candidate=read(m,Path(t))
                    if candidate.status=='pending' and candidate.reason in ('MESSAGE_METADATA_MISMATCH','MEDIA_DECODE_FAILED','VIDEO_EMPTY_PLACEHOLDER','MEDIA_SIZE_LIMIT','MEDIA_TYPE_MISMATCH','MEDIA_VALIDATOR_UNAVAILABLE','ARTIFACT_IO_FAILED','UPSTREAM_CALL_FAILED','IMAGE_KEY_UNAVAILABLE','IMAGE_READ_TIMEOUT','SOURCE_IDENTITY_MISMATCH','UNSAFE_ARTIFACT_PATH'):
                        upgrades['failed']+=1
                        upgrade_reasons[candidate.reason]+=1
                    else:
                        upgrades[collector.upgrade_media(r,m,candidate)]+=1
                if schedule:schedule.mark(m,'upgrade')
            except (CoreError,AdapterError,OSError,ValueError,TypeError): upgrades['failed']+=1
    if status!='CANCELLED' and (counts['pending'] or counts['failed'] or rec.get('unresolved') or rec.get('budget_exhausted') or planned['counts'].get('date_unknown') or extra_plan['counts'].get('date_unknown') or upgrades['failed']):status='PARTIAL'
    state=collector.rule_summary(r)
    if status!='CANCELLED' and schedule and state['items'].get('pending'):status='PARTIAL'
    qualities=state['archived_quality']
    retry_by_reason={}
    retries=collector.retry_outcome(rule,pending_before,retry_by_reason)
    return {'status':status,'linked_forward_entries':linked_entries,'retry_activity':{'attempted':len(retried),'skipped_expired':skipped_expired},'retry_outcome':retries,'retry_by_reason':retry_by_reason,'plan':planned,'recovery':rec,'recovery_plan':extra_plan,'counts':dict(counts),'pending_reasons':dict(reasons),'error_types':dict(errors),'processed':done,'selected':total_selected,'deferred':dict(deferred),'upgrade':dict(upgrades),'upgrade_reasons':dict(upgrade_reasons),'state':state,'upgrade_remaining':{'lower_image_tier':sum(qualities.get(k,0) for k in (IMAGE_QUALITIES['mid'],IMAGE_QUALITIES['thumb'],IMAGE_QUALITIES['mid_png'])),'unconfirmed_original_tier':qualities.get(IMAGE_QUALITIES['original'],0),'video_high_source_unverified':qualities.get('video_cache_decoded',0)+qualities.get(VIDEO_RAW,0)},'cursor_committed':False,'production_enabled':False}
