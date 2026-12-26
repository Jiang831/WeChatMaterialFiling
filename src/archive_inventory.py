"""Read-only diagnostic of configured archive counts, not a migration or rescan."""
import argparse, contextlib, json, sqlite3
from pathlib import Path
from product_service import read_rules
from full_media_cli import safe_root
from target_publish import checked, MARKER, MARKER_VALUE

def inventory(root):
    root,pilot=safe_root(root); rules=read_rules(root); db=checked(pilot/'configured.db')
    result={'runtime':str(root),'archive_db_exists':db.is_file(),'rules':[]}
    if not db.is_file():
        result['rules']=[{'rule_id':r['rule_id'],'name':r['display_name'],'status':'database_missing'} for r in rules];return result
    if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text(encoding='utf-8')!=MARKER_VALUE:raise ValueError('PILOT_OWNERSHIP_MISMATCH')
    with contextlib.closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True,timeout=5)) as c:
        tables={x[0] for x in c.execute('SELECT name FROM sqlite_master WHERE type=\'table\'')}
        result['quick_check']=c.execute('PRAGMA quick_check').fetchone()[0]
        result['total_items']=c.execute('SELECT count(*) FROM items').fetchone()[0]
        result['unmatched_rule_items']=result['total_items']
        for r in rules:
            rid=r['rule_id']; states=dict(c.execute('SELECT state,count(*) FROM items WHERE rule_id=? GROUP BY state',(rid,)))
            n=sum(states.values());result['unmatched_rule_items']-=n
            entry={'rule_id':rid,'name':r['display_name'],'bound':bool(c.execute('SELECT 1 FROM rule_bindings WHERE id=?',(rid,)).fetchone()),'items':n,'states':states}
            for table,key in [('blobs','blobs'),('r4d_source_versions','source_versions'),('r4d_publications','publications')]:
                entry[key]=c.execute(f'SELECT count(*) FROM {table} WHERE rule_id=?',(rid,)).fetchone()[0] if table in tables else None
            if 'r4e_legacy_evidence' in tables:
                from collections import Counter
                entry['legacy_evidence']=dict(Counter(json.loads(body).get('state','unknown') for body, in c.execute('SELECT body FROM r4e_legacy_evidence WHERE rule_id=?',(rid,))))
                entry['legacy_unresolved']=c.execute("SELECT count(*) FROM r4e_legacy_evidence e WHERE e.rule_id=? AND NOT EXISTS (SELECT 1 FROM r4d_publications p WHERE p.rule_id=e.rule_id AND p.digest=e.digest)",(rid,)).fetchone()[0]
            else:entry['legacy_evidence']=None;entry['legacy_unresolved']=None
            result['rules'].append(entry)
    return result

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,required=True);a=p.parse_args();print(json.dumps(inventory(a.root),ensure_ascii=False,indent=2))
if __name__=='__main__':main()
