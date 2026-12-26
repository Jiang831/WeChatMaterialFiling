"""Explicit destination-only rebind; retain old target and all local data.
History makes an interrupted state.db -> configured.db update retryable.
No layout migration, no delete or overwrite. Caller holds runtime mutex.
"""
from dataclasses import replace
import sqlite3,json
from contextlib import closing
from collection_core import CoreError
from configured_pilot import rule_fingerprint
from rule_store import RuleStore,GroupRule
from target_publish import checked,overlap,MARKER,MARKER_VALUE
from filesystem_probe import probe
import foundation as f

def binding_history(root,pilot,rule):
    root=checked(root);pilot=checked(pilot)
    if not pilot.is_relative_to(root) or not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
    p=checked(pilot/'configured.db')
    if not p.is_file():raise CoreError('PILOT_DATABASE_MISSING')
    with f.database(root) as con:
        current=con.execute('SELECT body FROM group_rules WHERE id=? AND deleted=0',(rule.rule_id,)).fetchone()
        if not current or GroupRule.from_dict(json.loads(current[0]))!=rule:raise CoreError('RULE_REVISION_CONFLICT')
        rows=con.execute('SELECT body FROM group_rule_history WHERE id=? AND revision<=? ORDER BY revision DESC',(rule.rule_id,rule.revision)).fetchall()
    hist=[GroupRule.from_dict(json.loads(x[0])) for x in rows]
    if not hist or hist[0]!=rule:raise CoreError('RULE_REVISION_CONFLICT')
    with closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True)) as con:
        if con.execute('PRAGMA quick_check').fetchone()!=('ok',):raise CoreError('PILOT_DATABASE_INVALID')
        old=con.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
    if not old or not old[1]:raise CoreError('RULE_BINDING_MISSING')
    matches=[h for h in hist if rule_fingerprint(h)==old[0]]
    if not matches:raise CoreError('RULE_BINDING_HISTORY_MISSING')
    # No automatic rebind across layout, identity, date range or type changes.
    if rule_fingerprint(replace(matches[0],destination=rule.destination))!=rule_fingerprint(rule):raise CoreError('NON_DESTINATION_CHANGE_REQUIRES_MIGRATION')
    return p,old

def rebind_destination(root,pilot,rule,*,approved=False):
    if not approved:raise CoreError('MIGRATION_APPROVAL_REQUIRED')
    p,old=binding_history(root,pilot,rule)
    if old[0]==rule_fingerprint(rule):return 'ALREADY_BOUND'
    con=sqlite3.connect(p)
    try:
        with con:
            con.execute('BEGIN IMMEDIATE')
            if con.execute('UPDATE rule_bindings SET fingerprint=? WHERE id=? AND fingerprint=? AND wxid=?',(rule_fingerprint(rule),rule.rule_id,*old)).rowcount!=1:raise CoreError('RULE_BINDING_CHANGED')
    finally:con.close()
    return 'DESTINATION_REBOUND'

def change_destination(root,pilot,rule,new_path,*,approved=False):
    if not approved:raise CoreError('MIGRATION_APPROVAL_REQUIRED')
    if rule.deleted or not rule.enabled:raise CoreError('RULE_DISABLED')
    new=replace(rule,destination=new_path).validate()
    binding_history(root,pilot,rule)
    target=checked(new.destination)
    if not target.is_dir() or overlap(target,root):raise CoreError('INVALID_MIGRATION_TARGET')
    if probe(target)['status']!='SUPPORTED_SAMPLE':raise CoreError('TARGET_UNSUPPORTED')
    if new.destination!=rule.destination:
        new=RuleStore(root).edit(rule.rule_id,rule.revision,{'destination':new.destination})
    return new,rebind_destination(root,pilot,new,approved=True)
