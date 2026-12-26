"""S3 synthetic collection core. No live backend, no production cursor advancement.
Caller creates a dedicated empty fixture directory; all paths are below it.
"""
import hashlib, json, os, re, sqlite3, tempfile, shutil
from pathlib import Path
from dataclasses import dataclass
from adapter import Message, Result

class CoreError(Exception): pass

def digest(p):
    with p.open('rb') as stream: return hashlib.file_digest(stream,'sha256').hexdigest()

def safe_name(value):
    value=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',str(value)).strip(' .')[:64].rstrip(' .')
    if not value: value='unknown'
    if re.match(r'^(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)',value,re.I): value='_'+value
    return value

@dataclass(frozen=True)
class Rule:
    rule_id: str
    account: str
    chat: str
    enabled: bool=True
    kinds: tuple=('image','video','file')
    image_policy: str='original_only'
    by_sender: bool=False
    def validate(self):
        if not re.fullmatch(r'[a-zA-Z0-9_-]{1,48}',self.rule_id) or not self.account or not self.chat.endswith('@chatroom') or type(self.enabled) is not bool or type(self.by_sender) is not bool or not self.kinds or not set(self.kinds)<= {'image','video','file'} or self.image_policy not in ('original_only','local_high','all'): raise CoreError('INVALID_RULE')
    def signature(self): return hashlib.sha256(json.dumps(self.__dict__,sort_keys=True).encode()).hexdigest()

SCHEMA='''CREATE TABLE IF NOT EXISTS rules(id TEXT PRIMARY KEY, signature TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS blobs(rule_id TEXT, digest TEXT, path TEXT NOT NULL, size INTEGER NOT NULL, PRIMARY KEY(rule_id,digest), FOREIGN KEY(rule_id) REFERENCES rules(id));
CREATE TABLE IF NOT EXISTS items(rule_id TEXT, account TEXT, chat TEXT, shard TEXT, local_id INTEGER, seq INTEGER NOT NULL, state TEXT NOT NULL, reason TEXT, digest TEXT, quality TEXT, PRIMARY KEY(rule_id,account,chat,shard,local_id), FOREIGN KEY(rule_id) REFERENCES rules(id), FOREIGN KEY(rule_id,digest) REFERENCES blobs(rule_id,digest));'''

class _ArchiveCollector:
    """Shared scoped archive implementation. Durable intent before publish, no overwrite.
    Filesystem and DB are not one transaction; deterministic publish is recovered by rerun.
    """
    marker_name='.wmf-synthetic-fixture'
    marker_value='synthetic-only-v1'
    db_name='fixture.db'
    def __init__(self,root):
        root=Path(root)
        if root.is_symlink() or (hasattr(root,'is_junction') and root.is_junction()): raise CoreError('UNSAFE_PATH')
        self.root=root.resolve(); marker=self.root/self.marker_name
        self.root.mkdir(parents=True,exist_ok=True)
        if not marker.exists():
            if any(self.root.iterdir()): raise CoreError('FIXTURE_ROOT_NOT_EMPTY')
            with marker.open('x',encoding='ascii') as out: out.write(self.marker_value)
        if marker.is_symlink() or marker.read_text()!=self.marker_value: raise CoreError('INVALID_FIXTURE_ROOT')
        for name in ('staging','archive'):
            p=self._safe(self.root/name); p.mkdir(exist_ok=True); self._safe(p)
        db=self.root/self.db_name; self._safe(db)
        self.db=sqlite3.connect(db); self.db.execute('PRAGMA foreign_keys=ON'); self.db.executescript(SCHEMA)
    def close(self): self.db.close()
    def _safe(self,p):
        p=Path(p)
        if not p.resolve().is_relative_to(self.root) or any(x.is_symlink() or (hasattr(x,'is_junction') and x.is_junction()) for x in [p,*p.parents] if x!=self.root and x.is_relative_to(self.root)): raise CoreError('UNSAFE_PATH')
        return p
    def _rule(self,r):
        r.validate(); old=self.db.execute('SELECT signature FROM rules WHERE id=?',(r.rule_id,)).fetchone()
        if old and old[0]!=r.signature(): raise CoreError('RULE_CHANGED_NEW_ID_REQUIRED')
        self.db.execute('INSERT OR IGNORE INTO rules VALUES(?,?)',(r.rule_id,r.signature()))
    def _item(self,r,m,state,reason=None,h=None,quality=None):
        self.db.execute('INSERT INTO items VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(rule_id,account,chat,shard,local_id) DO UPDATE SET state=excluded.state,reason=excluded.reason,digest=excluded.digest,quality=excluded.quality',(r.rule_id,*m.key,m.sort_seq,state,reason,h,quality))
    def process(self,r,m,result):
        r.validate()
        if not isinstance(m,Message) or m.account!=r.account or m.chat!=r.chat: raise CoreError('RULE_IDENTITY_MISMATCH')
        if not m.shard or type(m.local_id) is not int or m.local_id<0 or type(m.sort_seq) is not int or m.sort_seq<0: raise CoreError('INVALID_MESSAGE_IDENTITY')
        kind='file' if m.kind=='file_candidate' else m.kind
        if not r.enabled or kind not in r.kinds: return 'skipped'
        with self.db:
            self._rule(r)
            old=self.db.execute('SELECT seq,state,digest FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(r.rule_id,*m.key)).fetchone()
            if old and old[0]!=m.sort_seq: raise CoreError('MESSAGE_IDENTITY_CHANGED')
            if old and old[1]=='archived':
                b=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,old[2])).fetchone()
                if not b: raise CoreError('ARCHIVE_RECORD_MISSING')
                self._check_blob(b,old[2]); return 'already_archived'
            if not self._accepted(result):
                self._item(r,m,'pending',self._pending_reason(result)); return 'pending'
            if not self._quality_allowed(r,kind,result):
                self._item(r,m,'pending','QUALITY_POLICY'); return 'pending'
            if not result.path or not re.fullmatch(r'[0-9a-f]{64}',result.sha256 or ''): raise CoreError('INVALID_RESULT')
            p=self._safe(Path(result.path)); stage=self.root/'staging'
            if not p.is_absolute() or not p.resolve().is_relative_to(stage) or not p.is_file() or p.stat().st_size!=result.size_bytes or result.size_bytes<=0 or digest(p)!=result.sha256: raise CoreError('STAGING_MISMATCH')
            self._item(r,m,'pending','PUBLISH_INTENT')
        h=result.sha256
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            existing=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,h)).fetchone()
            if existing:
                self._check_blob(existing,h); state='duplicate'
            else:
                dest=self._safe(self._destination(r,m,kind,result,p)); folder=self._safe(dest.parent)
                folder.mkdir(parents=True,exist_ok=True); self._safe(dest)
                recovered=dest.exists()
                if not recovered:
                    fd,tmp=tempfile.mkstemp(prefix='.wmf-',dir=folder); os.close(fd); tmp=Path(tmp)
                    try:
                        with p.open('rb') as a,tmp.open('wb') as b: shutil.copyfileobj(a,b); b.flush(); os.fsync(b.fileno())
                        if digest(tmp)!=h or tmp.stat().st_size!=result.size_bytes: raise CoreError('COPY_MISMATCH')
                        try: os.link(tmp,dest)
                        except FileExistsError: recovered=True
                    finally: tmp.unlink(missing_ok=True)
                rel=dest.relative_to(self.root).as_posix(); self._check_blob((rel,result.size_bytes),h)
                self.db.execute('INSERT INTO blobs VALUES(?,?,?,?)',(r.rule_id,h,rel,result.size_bytes)); state='recovered' if recovered else 'archived'
            self._item(r,m,'archived',None,h,result.quality)
            if getattr(self,'r4d_ledger',False):
                from r4d_archive import record_source
                record_source(self.db,r,m,result,created=dest if state=="archived" else None)
        return state
    def _destination(self,r,m,kind,result,p):
        folder=self._safe(self.root/'archive'/r.rule_id/kind)
        if r.by_sender: folder=self._safe(folder/(safe_name(m.sender or 'unknown')+'-'+hashlib.sha256((m.sender or '').encode()).hexdigest()[:10]))
        ext=p.suffix.lower() if re.fullmatch(r'\.[a-zA-Z0-9]{1,10}',p.suffix) else '.bin'
        return self._safe(folder/(result.sha256+ext))
    def _accepted(self,result): return isinstance(result,Result) and result.status=='sample_verified'
    def _pending_reason(self,result): return 'NOT_REFERENCE_VERIFIED'
    def _quality_allowed(self,r,kind,result):
        allowed={'original_only':{'original_verified'},'local_high':{'original_verified','mid_reference_verified'},'all':{'original_verified','mid_reference_verified','thumb_reference_verified'}}
        return result.quality in (allowed[r.image_policy] if kind=='image' else {'reference_verified'})
    def already_archived(self,r,m):
        old=self.db.execute('SELECT seq,state,digest FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=?',(r.rule_id,*m.key)).fetchone()
        if not old: return False
        if old[0]!=m.sort_seq: raise CoreError('MESSAGE_IDENTITY_CHANGED')
        if old[1]!='archived': return False
        b=self.db.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(r.rule_id,old[2])).fetchone()
        if not b: raise CoreError('ARCHIVE_RECORD_MISSING')
        self._check_blob(b,old[2]); return True
    def _check_blob(self,b,h):
        p=self._safe(self.root/b[0]);
        if not p.is_file() or p.stat().st_size!=b[1] or digest(p)!=h: raise CoreError('ARCHIVE_MISSING_OR_CHANGED')
    def summary(self):
        return {'items':dict(self.db.execute('SELECT state,count(*) FROM items GROUP BY state')),'files':self.db.execute('SELECT count(*) FROM blobs').fetchone()[0],'cursor_committed':False,'production_enabled':False}

class FixtureCollector(_ArchiveCollector):
    """Synthetic test scope only."""
