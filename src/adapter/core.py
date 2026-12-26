"""Injected upstream interface. No direct WeChat import, no GUI, no cursor commit.
All results are integration-only until locked wheel semantics and real samples pass.
"""
from collections.abc import Mapping
from dataclasses import dataclass, asdict
from pathlib import Path
import hashlib, re, warnings, logging, io, contextlib
from contextvars import ContextVar

class AdapterError(Exception): pass

def require(ok, code):
    if not ok: raise AdapterError(code)

def text(v): return isinstance(v,str) and bool(v.strip())
def integer(v): return type(v) is int and v>=0

def row_list(value):
    require(isinstance(value,list) and all(isinstance(r,Mapping) for r in value),'UNEXPECTED_RESPONSE_SHAPE')
    return value

@dataclass(frozen=True)
class Message:
    account: str
    chat: str
    shard: str
    local_id: int
    sort_seq: int
    kind: str
    sender: str|None
    create_time: int|None=None
    @property
    def key(self): return self.account,self.chat,self.shard,self.local_id
    @staticmethod
    def kind_for(label):
        return {'图片':'image','视频':'video','文件':'file','文件/链接/卡片':'file_candidate'}.get(label,'other')
    @classmethod
    def parse(cls,account,chat,row):
        require(isinstance(row,Mapping),'INVALID_MESSAGE')
        require(text(account) and text(chat) and text(row.get('shard')) and integer(row.get('local_id')) and integer(row.get('sort_seq')),'MISSING_MESSAGE_IDENTITY')
        kind=cls.kind_for(row.get('type'))
        sender=row.get('sender_username')
        return cls(account,chat,row['shard'],row['local_id'],row['sort_seq'],kind,sender if text(sender) else None,row.get('create_time') if integer(row.get('create_time')) else None)

@dataclass(frozen=True)
class Page:
    messages: tuple[Message,...]
    boundary: str
    diagnostic: str|None=None
    # No upstream snapshot/coverage evidence yet, even short/empty pages cannot commit.
    @property
    def can_commit(self): return False

@dataclass(frozen=True)
class Result:
    status: str
    quality: str='unknown'
    path: str|None=None
    sha256: str|None=None
    size_bytes: int|None=None
    retryable: bool=False
    reason: str|None=None
    original_name: str|None=None
    def public(self):
        # Deliberately omit path, file digest, and message identity from shareable evidence.
        return {k:v for k,v in asdict(self).items() if k not in ('path','sha256','original_name')}

# Diagnostics are scoped to one validation run; never publish raw warning text,
# paths, arguments, stderr, account IDs, or exception messages.
_diagnostics = ContextVar('wmf_diagnostics', default=None)
_db_source = ContextVar('wmf_db_source', default=None)

@contextlib.contextmanager
def diagnostic_scope(events, db_source=None):
    d = _diagnostics.set(events)
    s = _db_source.set(Path(db_source).resolve() if db_source else None)
    try: yield
    finally:
        _db_source.reset(s); _diagnostics.reset(d)

_OPERATIONS = frozenset(('list_accounts','auto_detect_db_dir','WeChatDB','MediaDownloader',
    'get_self_info','get_sessions','list_message_chats','get_nickname','get_messages',
    'get_new_messages','get_message_row','_file_info','image_status','download_image','download_video','download_file'))

def _location(filename, lineno):
    # Only fixed upstream module basenames, no local filenames or paths.
    base = Path(filename).name
    return {'module':base if base in ('db.py','media.py','logger.py','wx.py','guia.py','__init__.py') else 'other',
            'line':lineno if type(lineno) is int and 0<lineno<1000000 else None}

def _known_account_resource_warning(w, operation):
    source = _db_source.get()
    if source is None or operation not in ('list_accounts','WeChatDB','auto_detect_db_dir'):
        return False
    # Exact locked upstream source locations: auto_detect_db_dir opens a config
    # file without a context manager. No other ResourceWarning is exempted.
    lines=(3450,3453)
    if w.category is ResourceWarning and source.is_file():
        import hashlib
        lines={
            '481b70e55eb0f0515a15e9cebd8a75a45087bce37685909f0a7a1e254fc6ed52':(3450, 3453),
            '04ceaa0e47a160060e6b00e4d818efb749137cdac025ae2832f7509c8aadb21f':(3668, 3671),
            '851f994df4b5e706f43bcc5030cde28e6dc58f2dbad713cda0588c5467cd0f6c':(3698, 3701),
            '48dc667457734626df50a0d321f113253ea11d9a1dfa7a2e0f3a744ca0c89674':(3700, 3703),
            '954a128ac65315706adc9bd3b1a16c0be9175075d144db826fdcbe4b98c32e33':(3769, 3772),
            'cb7a0ed80b4e6652fa2759a44b828aa2abfa4c7bcd4dbdfe011342425b281b8c':(3823, 3826),
        }.get(hashlib.sha256(source.read_bytes()).hexdigest(),())
    return (w.category is ResourceWarning and w.lineno in lines
            and Path(w.filename).resolve()==source
            and str(w.message).startswith('unclosed file '))

class _WarningCounter(logging.Handler):
    def __init__(self): super().__init__(logging.WARNING); self.records=[]
    def emit(self,record):
        self.records.append({'level': 'ERROR' if record.levelno>=logging.ERROR else 'WARNING',
                             **_location(record.pathname,record.lineno)})

def call(fn,*args,**kwargs):
    handler=_WarningCounter(); root=logging.getLogger(); root.addHandler(handler)
    operation=getattr(fn,'__name__','other')
    operation=operation if operation in _OPERATIONS else 'other'
    captured=[]; stderr=io.StringIO(); error=None
    try:
        with warnings.catch_warnings(record=True) as captured, contextlib.redirect_stderr(stderr):
            warnings.simplefilter('always')
            result=fn(*args,**kwargs)
    except Exception as e:
        error=e
    finally:
        root.removeHandler(handler)
    findings=[]
    for w in captured:
        allowed=_known_account_resource_warning(w,operation)
        category=w.category.__name__
        if category not in ('ResourceWarning','DeprecationWarning','PendingDeprecationWarning','UserWarning','RuntimeWarning','FutureWarning','ImportWarning','SyntaxWarning'):
            category='OtherWarning'
        findings.append({'category':category,**_location(w.filename,w.lineno),
                         'disposition':'known_account_config_resource_warning' if allowed else 'blocking'})
    blocking=any(w['disposition']=='blocking' for w in findings) or bool(handler.records) or bool(stderr.getvalue())
    events=_diagnostics.get()
    if events is not None and (findings or handler.records or stderr.getvalue() or error is not None):
        events.append({'operation':operation,'python_warnings':findings,'log_warnings':handler.records,
                       'stderr_present':bool(stderr.getvalue()),'call_failed':error is not None,
                       'disposition':'blocked' if blocking or error is not None else 'recorded'})
    if error is not None:
        if isinstance(error,AdapterError): raise error
        raise AdapterError('UPSTREAM_CALL_FAILED') from None
    require(not blocking,'UPSTREAM_WARNING')
    return result

class Adapter:
    def __init__(self,account,db,media=None):
        require(text(account),'ACCOUNT_REQUIRED'); self.account=account; self.db=db; self.media=media
    @staticmethod
    def account_info(list_accounts):
        # Account inventory response fields are not verified; do not guess identifiers.
        return call(list_accounts)
    @staticmethod
    def accounts(list_accounts):
        rows=row_list(call(list_accounts)); seen=set(); out=[]
        for row in rows:
            account,wxid=row.get('account'),row.get('wxid')
            require(text(account) and text(wxid) and account not in seen,'INVALID_ACCOUNT_IDENTITY')
            seen.add(account); out.append({'account':account,'wxid':wxid})
        return out
    def verify_account(self,expected_wxid):
        require(text(expected_wxid),'ACCOUNT_MISMATCH')
        info=self.self_info()
        require(info.get('username')==expected_wxid,'ACCOUNT_MISMATCH')
        return info
    def account_nickname(self,expected_wxid):
        info=self.verify_account(expected_wxid)
        name=next((info[k] for k in ('nick_name','nickname') if isinstance(info.get(k),str) and info[k].strip()),'')
        if not isinstance(name,str) or not name.strip():
            name=call(self.db.get_nickname,expected_wxid)
        name=name.strip() if isinstance(name,str) else ''
        return name if name not in (expected_wxid,self.account) else ''
    def discover_groups(self,limit=100):
        # Both public inventories are best effort, not authoritative coverage.
        data=self.groups(limit); out={r['chat']:r for r in data['groups']}
        for row in row_list(call(self.db.list_message_chats)):
            user=row.get('username'); require(text(user),'MISSING_SESSION_IDENTITY')
            if user.endswith('@chatroom'):
                out[user]={'account':self.account,'chat':user,'display_name':row.get('name') or user}
        for user,r in out.items():
            if r['display_name']==user:
                name=call(self.db.get_nickname,user)
                if text(name): r['display_name']=name
        return {'groups':list(out.values()),'complete':False,'reason':'INVENTORY_BEST_EFFORT'}
    def self_info(self):
        info=call(self.db.get_self_info)
        require(isinstance(info,Mapping) and bool(info),'ACCOUNT_INFO_UNAVAILABLE')
        return info
    def groups(self,limit=100):
        require(integer(limit) and 0<limit<=1000,'INVALID_LIMIT')
        rows=row_list(call(self.db.get_sessions,limit=limit)); seen=set(); out=[]
        for row in rows:
            user=row.get('username'); require(text(user),'MISSING_SESSION_IDENTITY')
            if user.endswith('@chatroom'):
                require(user not in seen,'DUPLICATE_GROUP_IDENTITY'); seen.add(user)
                out.append({'account':self.account,'chat':user,'display_name':next((row[k] for k in ('nickname','name') if text(row.get(k))),user)})
        return {'groups':out,'complete':False,'reason':'SESSION_LIMIT_OR_COVERAGE_UNVERIFIED'}
    def _page(self,chat,rows,limit,ascending,watermark=None):
        rows=row_list(rows); require(len(rows)<=limit,'PAGE_LIMIT_EXCEEDED')
        ms=tuple(Message.parse(self.account,chat,r) for r in rows)
        require(len({m.key for m in ms})==len(ms),'DUPLICATE_MESSAGE')
        seq=[m.sort_seq for m in ms]
        require(seq==sorted(seq,reverse=not ascending),'UNORDERED_PAGE')
        if watermark is not None: require(all(s>watermark for s in seq),'INVALID_INCREMENTAL_WATERMARK')
        boundary='FULL_PAGE' if len(ms)==limit else 'SHORT_PAGE' if ms else 'EMPTY_PAGE'
        return Page(ms,boundary,'EQUAL_SEQUENCES' if len(set(seq))!=len(seq) else 'COVERAGE_UNVERIFIED')
    def history(self,chat,limit=100,offset=0):
        require(text(chat) and integer(limit) and 0<limit<=1000 and integer(offset),'INVALID_HISTORY_REQUEST')
        return self._page(chat,call(self.db.get_messages,chat,limit=limit,offset=offset),limit,False)
    def history_index(self,chat,*,cancelled=None):
        """Read identities only for an explicitly approved full group scan.

        The locked provider supplies scoped connections and owns their lifetime.
        This query deliberately does not use its two pagination implementations
        or the shared row merger. Neither identities nor their hashes go in logs.
        """
        require(text(chat) and chat.endswith('@chatroom'),'INVALID_HISTORY_REQUEST')
        query=getattr(self.db,'_run_msg_query',None)
        label=getattr(self.db,'_shard_label',None)
        type_name=getattr(self.db,'_msg_type_name',None)
        require(callable(query) and callable(label) and callable(type_name),'SCAN_INDEX_UNAVAILABLE')
        target='Msg_'+hashlib.md5(chat.encode(),usedforsecurity=False).hexdigest()
        def read(tables):
            shards=set()
            rows=[]
            for conn,table in tables:
                shard=label(conn)
                require(table==target and text(shard) and shard not in shards,'SCAN_INDEX_UNAVAILABLE')
                shards.add(shard)
                if cancelled and cancelled():return False
                # Count directly against this table, independent of fetchmany and pagination.
                counter=conn.execute(f'SELECT count(*) FROM "{target}"')
                try:expected=counter.fetchone()[0]
                finally:counter.close()
                start=len(rows)
                cursor=conn.execute(f'SELECT local_id,sort_seq,local_type,create_time,server_id FROM "{target}" ORDER BY sort_seq DESC,local_id ASC')
                try:
                    while True:
                        if cancelled and cancelled():return False
                        batch=cursor.fetchmany(512)
                        if not batch:break
                        for lid,seq,kind,created,server in batch:
                            require(integer(lid) and integer(seq) and integer(kind) and
                                    (created is None or integer(created)) and
                                    (server is None or type(server) is int),'SCAN_INDEX_INVALID')
                            # A special wrapper may have low bits 49 but map to a
                            # non-file. Retain raw type too for pre/post comparison.
                            rows.append((seq,shard,lid,kind,created,server,Message.kind_for(type_name(kind))))
                finally:cursor.close()
                require(integer(expected) and len(rows)-start==expected,'SCAN_INDEX_COUNT_MISMATCH')
            require(shards,'SCAN_INDEX_UNAVAILABLE')
            rows.sort(key=lambda x:x[0],reverse=True)
            return frozenset(shards),rows
        data=call(query,chat,read)
        require(data is not None,'SCAN_INDEX_UNAVAILABLE')
        return data

    def history_range(self,chat,after,limit):
        require(text(chat) and type(after) is int and after>=-1 and integer(limit) and limit>0,'INVALID_HISTORY_REQUEST')
        read=getattr(self.db,'get_new_messages',None)
        require(callable(read),'SCAN_REVERSE_UNAVAILABLE')
        return self._page(chat,call(read,chat,since_seq=after,limit=limit),limit,True,after)
    def incremental(self,chat,watermark,limit=200):
        require(text(chat) and integer(watermark) and integer(limit) and 0<limit<=1000,'INVALID_INCREMENTAL_REQUEST')
        return self._page(chat,call(self.db.get_new_messages,chat,since_seq=watermark,limit=limit),limit,True,watermark)
    def verify_history_window(self,chat,after,expected,*,lookahead=False):
        """Read ascending identities, including seq zero. No stored incremental cursor.

        A very large equal-sequence bucket must be read whole. Bound the read by
        the already observed identities, with an optional end/boundary probe.
        """
        require(text(chat) and type(after) is int and after>=-1 and type(lookahead) is bool
                and all(isinstance(m,Message) and (m.account,m.chat)==(self.account,chat)
                        and m.sort_seq>after for m in expected),'INVALID_HISTORY_REQUEST')
        limit=len(expected)+int(lookahead)
        require(limit>0,'INVALID_HISTORY_REQUEST')
        return self.history_range(chat,after,limit)
    def history_sample(self,chat,limit=20,max_pages=3):
        require(integer(max_pages) and 0<max_pages<=20,'INVALID_PAGE_BUDGET')
        pages=[]; seen=set(); previous=None; ties=False
        for n in range(max_pages):
            page=self.history(chat,limit,n*limit); keys={m.key for m in page.messages}
            require(not seen.intersection(keys),'CROSS_PAGE_OVERLAP')
            if page.messages and previous is not None:
                require(previous>=page.messages[0].sort_seq,'CROSS_PAGE_ORDER_CHANGED')
                ties |= previous==page.messages[0].sort_seq
            if page.messages: previous=page.messages[-1].sort_seq
            ties |= page.diagnostic=='EQUAL_SEQUENCES'; seen.update(keys); pages.append(page)
            if page.boundary!='FULL_PAGE': break
        # Re-read every page, not only first, bounded by caller budget. Compare identity and sequence.
        for n,page in enumerate(pages):
            repeat=self.history(chat,limit,n*limit)
            require([(m.key,m.sort_seq,m.kind,m.sender,m.create_time) for m in repeat.messages]==[(m.key,m.sort_seq,m.kind,m.sender,m.create_time) for m in page.messages],'HISTORY_CHANGED_DURING_READ')
        return Page(tuple(m for p in pages for m in p.messages),pages[-1].boundary,'EQUAL_SEQUENCES' if ties else 'BOUNDED_RECHECK_NOT_SNAPSHOT')
    def sample_label(self,m):
        # Local display only. Never include these labels in shareable reports.
        from datetime import datetime
        label=f'消息 {m.local_id} / {m.shard}'
        if m.create_time is not None:
            try: label=datetime.fromtimestamp(m.create_time).strftime('%Y-%m-%d %H:%M:%S')+' | '+label
            except (ValueError,OverflowError,OSError): pass
        if m.kind in ('file','file_candidate') and callable(getattr(self.media,'_file_info',None)):
            try:
                raw=call(self.db.get_message_row,m.chat,m.local_id,shard=m.shard)
                if isinstance(raw,Mapping) and raw.get('shard')==m.shard and raw.get('local_id')==m.local_id and raw.get('sort_seq')==m.sort_seq:
                    info=call(self.media._file_info,raw)
                    if info and text(info[0]): label+=' | '+repr(info[0])
            except AdapterError: label+=' | 文件元数据不可用'
        return label

    def extract_sample(self,m,staging,expected_sha256=None,image_policy="original_only",*,evidence=None,reference_mid=False,reference_md5=None):
        """For injected, reviewed/test backend only; staging must be fresh empty directory.
        Known reference digest required for sample identity; no final archive write.
        No automatic original fetch. An explicit test-only mid probe requires a known SHA-256. No production claim.
        """
        require(isinstance(m,Message) and m.account==self.account,'ACCOUNT_MISMATCH')
        require(m.kind in ('image','video','file','file_candidate'),'UNSUPPORTED_MEDIA')
        require(image_policy in ('original_only','local_high','all'),'INVALID_IMAGE_POLICY')
        require(text(m.chat) and text(m.shard) and integer(m.local_id) and integer(m.sort_seq),'MISSING_MESSAGE_IDENTITY')
        require(self.media is not None,'MEDIA_BACKEND_MISSING')
        if expected_sha256 is not None: require(isinstance(expected_sha256,str) and re.fullmatch(r'[0-9a-f]{64}',expected_sha256) is not None,'INVALID_REFERENCE_HASH')
        require(not reference_mid or (expected_sha256 is not None and evidence is not None and image_policy=='original_only'),'REFERENCE_REQUIRED')
        staging=Path(staging)
        require(staging.is_dir() and not staging.is_symlink() and not any(staging.iterdir()),'FRESH_STAGING_REQUIRED')
        try:
            raw=call(self.db.get_message_row,m.chat,m.local_id,shard=m.shard)
            if raw is None: return Result('pending',retryable=True,reason='SOURCE_MISSING')
            require(isinstance(raw,Mapping) and raw.get('shard')==m.shard and raw.get('local_id')==m.local_id and raw.get('sort_seq')==m.sort_seq,'SOURCE_IDENTITY_MISMATCH')
            # Actual get_message_row returns local_type, not the display type.
            expected={'image':(3,), 'video':(43,), 'file':(49,(6<<32)|49), 'file_candidate':(49,(6<<32)|49)}
            raw_type=raw.get('local_type')
            if raw_type not in expected[m.kind]:
                return Result('pending' if m.kind=='file_candidate' else 'failed',reason='RAW_TYPE_NOT_CONFIRMED',retryable=m.kind=='file_candidate')
            if evidence is not None:
                evidence['source_identity_verified']=True
                evidence['raw_type']=raw_type
                if m.kind in ('file','file_candidate') and callable(getattr(self.media,'_file_info',None)):
                    info=call(self.media._file_info,raw)
                    if info:
                        _,declared_size,declared_md5=info
                        evidence['message_file_size_bytes']=declared_size if integer(declared_size) else None
                        evidence['message_md5_present']=isinstance(declared_md5,str) and bool(re.fullmatch(r'[0-9a-fA-F]{32}',declared_md5))
                        if evidence['message_md5_present'] and reference_md5 is not None:
                            evidence['reference_matches_message_md5']=reference_md5.lower()==declared_md5.lower()
                    else: evidence['message_file_metadata_available']=False
            kw={'shard':m.shard,'save_dir':str(staging.resolve())}
            tier=None
            if m.kind=='image':
                status=call(self.media.image_status,m.chat,m.local_id,verify=True,shard=m.shard)
                require(isinstance(status,Mapping),'IMAGE_STATUS_SHAPE_UNVERIFIED')
                tiers=status.get('tiers',{})
                require(isinstance(tiers,Mapping),'IMAGE_STATUS_SHAPE_UNVERIFIED')
                if evidence is not None:
                    known={'ok','no_message_row','not_image','no_md5','no_local_copy','only_thumbnail','mid_only','original_partial'}
                    reason=status.get('reason')
                    evidence['image_status_reason']=reason if isinstance(reason,str) and reason in known else 'unknown'
                    evidence['image_tiers_bytes']={k:v for k,v in tiers.items() if k in ('original','mid','thumb') and integer(v)}
                if status.get('available') is True and status.get('reason')=='ok': tier='original'
                elif reference_mid and status.get('reason')=='original_partial' and integer(tiers.get('original')) and tiers['original']>0:
                    # Sample-only: the pinned upstream's explicit original tier reads
                    # local bytes even if its prior completeness heuristic rejected them.
                    # The known reference SHA-256 is still mandatory; no GUI or downgrade.
                    tier='original'
                    evidence['original_partial_probe']=True
                elif reference_mid and 'mid' in tiers: tier='mid'
                elif image_policy!='original_only' and 'mid' in status.get('tiers',{}): tier='mid'
                elif image_policy=='all' and 'thumb' in status.get('tiers',{}): tier='thumb'
                else: return Result('quality_insufficient',retryable=True,reason='ORIGINAL_NOT_CONFIRMED')
                if evidence is not None: evidence['attempted_image_tier']=tier
                path=call(self.media.download_image,m.chat,m.local_id,tier=tier,**kw)
            elif m.kind=='video': path=call(self.media.download_video,m.chat,m.local_id,**kw)
            else: path=call(self.media.download_file,m.chat,m.local_id,**kw)
            if path is None: return Result('pending',retryable=True,reason='MEDIA_NOT_AVAILABLE')
            require(isinstance(path,(str,Path)),'UNEXPECTED_MEDIA_RESPONSE')
            p=Path(path); resolved=p.resolve(); root=staging.resolve()
            require(p.is_absolute() and p.is_file() and not p.is_symlink() and resolved.is_relative_to(root),'UNSAFE_ARTIFACT_PATH')
            require(resolved.stat().st_size>0,'EMPTY_ARTIFACT')
            with resolved.open('rb') as stream: digest=hashlib.file_digest(stream,'sha256').hexdigest()
            size=resolved.stat().st_size
            if expected_sha256 is None: return Result('pending',retryable=True,reason='REFERENCE_REQUIRED')
            if evidence is not None:
                evidence['extracted_size_bytes']=size
                evidence['reference_sha256_match']=digest==expected_sha256
                with resolved.open('rb') as stream: header=stream.read(16)
                evidence['extracted_format']=('jpeg' if header.startswith(b'\xff\xd8\xff') else 'png' if header.startswith(b'\x89PNG\r\n\x1a\n') else 'zip' if header.startswith((b'PK\x03\x04',b'PK\x05\x06',b'PK\x07\x08')) else 'mp4_family' if header[4:8]==b'ftyp' else 'pdf' if header.startswith(b'%PDF-') else 'other')
                if m.kind=='image':
                    with resolved.open('rb') as stream:
                        stream.seek(max(0,size-64)); tail=stream.read(64)
                    evidence['jpeg_end_marker_in_last_64_bytes']=(b'\xff\xd9' in tail) if evidence['extracted_format']=='jpeg' else None
                    if integer(evidence.get('reference_size_bytes')):
                        evidence['extracted_minus_reference_bytes']=size-evidence['reference_size_bytes']
                if evidence.get('message_md5_present'):
                    with resolved.open('rb') as stream: extracted_md5=hashlib.file_digest(stream,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()
                    evidence['extracted_matches_message_md5']=extracted_md5==declared_md5.lower()
                if evidence.get('message_file_size_bytes') is not None:
                    evidence['extracted_matches_message_size']=size==evidence['message_file_size_bytes']
                if evidence.get('extracted_matches_message_md5') is False or evidence.get('extracted_matches_message_size') is False:
                    return Result('failed',path=str(resolved),sha256=digest,size_bytes=size,retryable=True,reason='MESSAGE_METADATA_MISMATCH')
            if digest!=expected_sha256:
                return Result('failed',path=str(resolved) if evidence is not None else None,sha256=digest if evidence is not None else None,size_bytes=size,retryable=True,reason='REFERENCE_HASH_MISMATCH')
            quality={'original':'original_verified','mid':'mid_reference_verified','thumb':'thumb_reference_verified'}.get(tier,'reference_verified')
            if tier=='mid' and reference_mid: quality='original_reference_verified_from_mid'
            if tier=='original' and evidence is not None and evidence.get('original_partial_probe'): quality='original_reference_verified_from_partial'
            return Result('sample_verified',quality,str(resolved),digest,size)
        except AdapterError as e:
            return Result('failed',retryable=True,reason=str(e))
        except OSError:
            return Result('failed',retryable=True,reason='ARTIFACT_IO_FAILED')
