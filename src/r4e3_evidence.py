"""Read-only migration evidence: legacy rows, not only counts; never claims production PASS.
Capture with the application idle, immediately before/after historical initialization.
Only the evidence directory in the development project is written by the CLI.
"""
import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from archive_inventory import inventory
from full_media_cli import safe_root
from target_publish import checked

LEGACY_TABLES = ('rules', 'rule_bindings', 'items', 'blobs', 'observed_messages', 'media_versions', 'pilot_media_policy')
SCHEMA = 'wmf.r4e3.migration.v1'

def _fingerprints(path, names):
    if not path.is_file():
        raise ValueError('DATABASE_MISSING')
    result = {}
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=5)) as c:
        c.execute('BEGIN')
        if c.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise ValueError('DATABASE_INTEGRITY_FAILED')
        existing = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for name in names:
            if name not in existing:
                result[name] = None
                continue
            # names are fixed internal identifiers. Order by all columns, including nullable values.
            columns = [x[1] for x in c.execute(f'PRAGMA table_info("{name}")')]
            order = ','.join(str(i+1) for i in range(len(columns)))
            h = hashlib.sha256()
            h.update(json.dumps(columns, ensure_ascii=False, separators=(',', ':')).encode('utf-8')+b'\n')
            count = 0
            for row in c.execute(f'SELECT * FROM "{name}" ORDER BY {order}'):
                h.update(json.dumps(row, ensure_ascii=False, separators=(',', ':'), default=lambda x: {'sqlite_blob_hex': x.hex()} if isinstance(x, bytes) else str(x)).encode('utf-8')+b'\n')
                count += 1
            result[name] = {'count': count, 'sha256': h.hexdigest()}
    return result

def capture(root):
    root,pilot = safe_root(root)
    info = inventory(root)
    if not info.get('archive_db_exists') or info.get('quick_check') != 'ok':
        raise ValueError('ARCHIVE_NOT_READY')
    archive = checked(pilot/'configured.db'); state = checked(root/'data'/'state.db')
    old = _fingerprints(archive, LEGACY_TABLES)
    rules = _fingerprints(state, ('group_rules','group_rule_history'))
    # Detect concurrent changes between inventory and fingerprint reads; capture only when idle.
    if old != _fingerprints(archive, LEGACY_TABLES) or rules != _fingerprints(state, ('group_rules','group_rule_history')) or info != inventory(root):
        raise ValueError('DATABASE_CHANGED_DURING_CAPTURE')
    if old['items'] is None or old['items']['count'] != info['total_items']:
        raise ValueError('INVENTORY_COUNT_MISMATCH')
    # No names, account IDs, messages, paths, or file content in the shareable evidence report.
    groups = [{k:v for k,v in r.items() if k not in ('name','rule_id')} for r in info['rules']]
    return {'schema': SCHEMA, 'captured_utc': datetime.now(timezone.utc).isoformat(),
            'legacy_tables': old, 'rule_tables': rules, 'quick_check': info['quick_check'],
            'total_items': info['total_items'], 'unmatched_rule_items': info['unmatched_rule_items'],
            'groups': groups, 'scope': 'database rows only; no media-byte or production verification',
            'archive_initialized': all(group['source_versions'] is not None and group['publications'] is not None
                                       for group in groups) if groups else None}

def backfill_evidence(before,after,key):
    def count(snapshot):
        values=[group.get(key) for group in snapshot.get('groups',[])]
        return sum(values) if values and all(type(n) is int and n>=0 for n in values) else None
    start,end=count(before),count(after)
    return {'status':'DATABASE_COUNTS_RECORDED' if end is not None else 'NOT_VERIFIED',
            'before':start,'after':end,'delta':end-start if start is not None and end is not None else None}

def compare(before,after):
    if before.get('schema') != SCHEMA or after.get('schema') != SCHEMA:
        raise ValueError('INVALID_EVIDENCE_SCHEMA')
    changed=[]
    for key, names in [('legacy_tables',LEGACY_TABLES),('rule_tables',('group_rules','group_rule_history'))]:
        a,b=before[key],after[key]
        if set(a)!=set(names) or set(b)!=set(names):raise ValueError('INVALID_EVIDENCE_TABLES')
        changed.extend(f'{key}.{n}' for n in names if a[n]!=b[n])
    integrity=before['quick_check']==after['quick_check']=='ok' and before['unmatched_rule_items']==after['unmatched_rule_items']==0
    same=not changed and integrity and before['total_items']==after['total_items']
    initialized=after.get('archive_initialized')
    if initialized is None and after.get('groups'):
        initialized=all(group.get('source_versions') is not None and group.get('publications') is not None
                        for group in after['groups'])
    return {'schema':SCHEMA,'result':'LEGACY_ROWS_UNCHANGED' if same else 'REVIEW_REQUIRED','changed_tables':changed,
            'before_total':before['total_items'],'after_total':after['total_items'],
            'before':before,'after':after,'production_gate':'BLOCKED','media_validation':'NOT_RUN',
            'legacy_integrity':'PASS' if same else 'REVIEW_REQUIRED',
            'archive_initialization':'TABLES_PRESENT' if initialized is True else 'NOT_VERIFIED',
            'source_backfill':backfill_evidence(before,after,'source_versions'),
            'publication_backfill':backfill_evidence(before,after,'publications')}

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);p.add_argument('--evidence-dir',type=Path,required=True);p.add_argument('--stage',choices=['before','after'],required=True);a=p.parse_args()
    root,_=safe_root(a.root);dest=checked(a.evidence_dir.absolute())
    if dest.resolve().is_relative_to(root) or root.is_relative_to(dest.resolve()):raise ValueError('EVIDENCE_OVERLAPS_RUNTIME')
    dest.mkdir(parents=True,exist_ok=True);baseline=dest/'before.json';snap=capture(root)
    if a.stage=='before':
        with baseline.open('x',encoding='utf-8') as f:json.dump(snap,f,ensure_ascii=False,indent=2)
        print('Baseline saved:',baseline);return 0
    prior=json.loads(baseline.read_text(encoding='utf-8'));result=compare(prior,snap)
    target=dest/('after-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')+'.json')
    with target.open('x',encoding='utf-8') as f:json.dump(result,f,ensure_ascii=False,indent=2)
    print(result['result'],target);return 0 if result['result']=='LEGACY_ROWS_UNCHANGED' else 2

if __name__=='__main__':raise SystemExit(main())
