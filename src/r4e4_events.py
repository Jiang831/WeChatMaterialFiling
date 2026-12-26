"""E4-A telemetry only. Separate from business data and approval state.
Single run journal, durable sequence, bounded reads; never infer counts from text logs.
"""
import contextlib, json, os, re, sqlite3, threading, time
from datetime import datetime, timezone
from pathlib import Path
from target_publish import checked
from collection_core import CoreError

VERSION = 'wmf.product.event.v1'
LOG_LIMIT = 2 * 1024 * 1024

def now(): return datetime.now(timezone.utc).isoformat()

def run_dir(root, rid):
    if not isinstance(rid, str) or not re.fullmatch('[0-9a-f]{32}', rid):
        raise CoreError('INVALID_RUN_ID')
    return checked(Path(root) / 'logs' / 'runs' / rid)

class Journal:
    def __init__(self, path, rid):
        self.path = checked(Path(path) / 'events.db'); self.rid = rid
        self.last = {}; self.failed = False; self.gap = False
    def emit(self, stage, *, rule_index=None, rule_count=None, terminal=False, throttle=False, **payload):
        # Throttle noisy item updates, never stage changes, committed directory records or final counts.
        key = (stage, rule_index)
        if throttle and time.monotonic() - self.last.get(key, -1e9) < .35: return
        event = dict(version=VERSION, run_id=self.rid, timestamp=now(), stage=stage,
                     terminal=terminal, rule_index=rule_index, rule_count=rule_count, gap_before=self.gap, **payload)
        try:
            with contextlib.closing(sqlite3.connect(checked(self.path), timeout=2)) as c, c:
                c.execute('CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY, body TEXT NOT NULL)')
                c.execute('CREATE TABLE IF NOT EXISTS journal_identity(id INTEGER PRIMARY KEY CHECK(id=1), run_id TEXT NOT NULL, version TEXT NOT NULL)')
                c.execute('BEGIN IMMEDIATE')
                c.execute('INSERT OR IGNORE INTO journal_identity VALUES(1,?,?)',(self.rid,VERSION))
                if c.execute('SELECT run_id,version FROM journal_identity WHERE id=1').fetchone()!=(self.rid,VERSION):raise CoreError('EVENT_RUN_MISMATCH')
                last = c.execute('SELECT seq,body FROM events ORDER BY seq DESC LIMIT 1').fetchone()
                if last and json.loads(last[1])['terminal']: return
                seq = last[0]+1 if last else 1
                event['seq'] = seq
                c.execute('INSERT INTO events VALUES(?,?)', (seq, json.dumps(event, ensure_ascii=False)))
            self.last[key] = time.monotonic(); self.gap=False
        except (OSError, sqlite3.Error, CoreError, ValueError):
            self.failed = True; self.gap=True
            # Instrumentation failure must not change an authorized business operation.
            # The consumer marks missing/stale telemetry as unknown.
    def read(self, after=0):
        if type(after) is not int or after < 0: raise CoreError('INVALID_EVENT_CURSOR')
        if not self.path.is_file(): return {'available':False,'events':[], 'latest':None,'rules':[], 'directories':[], 'next_seq':after,'more':False}
        try:
            with contextlib.closing(sqlite3.connect(checked(self.path).as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
                c.execute('BEGIN')
                if c.execute('SELECT run_id,version FROM journal_identity WHERE id=1').fetchone()!=(self.rid,VERSION):raise CoreError('EVENT_RUN_MISMATCH')
                def decode(rows):
                    events=[json.loads(r[0]) for r in rows]
                    if any(e.get('run_id')!=self.rid or e.get('version')!=VERSION for e in events):raise CoreError('EVENT_RUN_MISMATCH')
                    return events
                batch=decode(c.execute('SELECT body FROM events WHERE seq>? ORDER BY seq LIMIT 101',(after,)))
                latest=decode(c.execute('SELECT body FROM events ORDER BY seq DESC LIMIT 1'))
                # Latest event per stage per rule, preserving final collection and publication counts.
                rules=decode(c.execute("SELECT body FROM events WHERE seq IN (SELECT max(seq) FROM events WHERE json_extract(body,'$.rule_index') IS NOT NULL GROUP BY json_extract(body,'$.rule_index'),json_extract(body,'$.stage')) ORDER BY seq"))
                gap=bool(c.execute("SELECT 1 FROM events WHERE json_extract(body,'$.gap_before')=1 LIMIT 1").fetchone())
                dirs=decode(c.execute("SELECT body FROM events WHERE seq IN (SELECT max(seq) FROM events WHERE json_extract(body,'$.saved_directory') IS NOT NULL GROUP BY json_extract(body,'$.saved_directory')) ORDER BY seq DESC LIMIT 101"))
            return {'available':True,'gap_detected':gap,'events':batch[:100], 'latest':latest[0] if latest else None,'rules':rules,
                    'directories':[x['saved_directory'] for x in dirs[:100]],'directories_truncated':len(dirs)>100,
                    'next_seq':batch[min(100,len(batch))-1]['seq'] if batch else after,'more':len(batch)>100}
        except (OSError, sqlite3.Error, CoreError, ValueError):
            return {'available':False,'events':[], 'latest':None,'rules':[], 'directories':[], 'next_seq':after,'more':False}

@contextlib.contextmanager
def captured_logs(path):
    """Drain stdout/stderr concurrently into independent bounded local files.
    Keep previous and most recent segment; drain even if log writing fails.
    """
    threads=[]; writers=[]
    def drain(reader, dest):
        out=None; size=0
        try:
            while True:
                data=reader.read(65536)
                if not data: break
                try:
                    if out is None: out=checked(dest).open('ab');size=out.tell()
                    if size+len(data)>LOG_LIMIT:
                        out.close();out=None
                        checked(dest).replace(checked(dest.with_suffix('.previous.log')))
                        out=checked(dest).open('wb');size=0
                    out.write(data);out.flush();size+=len(data)
                except (OSError, CoreError):
                    if out: out.close();out=None
        finally:
            reader.close()
            if out:out.close()
    try:
        for name in ('stdout','stderr'):
            r,w=os.pipe();reader=os.fdopen(r,'rb',buffering=0);writer=os.fdopen(w,'wb',buffering=0)
            writers.append(writer);t=threading.Thread(target=drain,args=(reader,Path(path)/(name+'.log')),daemon=True);threads.append(t);t.start()
        yield tuple(writers)
    finally:
        for w in writers:w.close()
        for t in threads:t.join()
