"""Scope edits with a single rollback-journal transaction across the owned DBs.
No cursor reset, source deletion, or historical publication rewriting.
Caller holds both writer locks. Unsupported journal modes fail closed.
"""
import json
from dataclasses import replace
from collection_core import CoreError, Rule
from configured_pilot import rule_fingerprint
from rule_store import GroupRule
from target_publish import checked, MARKER, MARKER_VALUE
import foundation as f


def signature(r):
    # All actual collection rules are enabled; disabling a rule doesn't rewrite archives.
    return Rule(r.rule_id,r.account,r.chat,True,r.kinds,r.image_policy,r.by_sender).signature()


def edit(store,pilot,rule,changes):
    new=GroupRule.from_dict(dict(rule.as_dict(),**changes,revision=rule.revision+1))
    if (new.rule_id,new.account,new.chat,new.destination)!=(rule.rule_id,rule.account,rule.chat,rule.destination):raise CoreError('IDENTITY_OR_DESTINATION_NOT_EDITABLE')
    db=checked(pilot/'configured.db')
    if not db.is_file():return store.edit(rule.rule_id,rule.revision,changes)
    if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
    with f.database(store.root) as c:
        c.execute('ATTACH DATABASE ? AS archive',(str(db),))
        # SQLite multi-db atomic commit requires rollback journals, not WAL or memory.
        for schema in ('main','archive'):
            if c.execute(f'PRAGMA {schema}.journal_mode').fetchone()[0].lower() not in ('delete','truncate','persist'):raise CoreError('RULE_MIGRATION_JOURNAL_UNSUPPORTED')
            c.execute(f'PRAGMA {schema}.synchronous=FULL')
        with c:
            c.execute('BEGIN IMMEDIATE')
            current=c.execute('SELECT body FROM group_rules WHERE id=? AND deleted=0',(rule.rule_id,)).fetchone()
            if not current or GroupRule.from_dict(json.loads(current[0]))!=rule:raise CoreError('RULE_REVISION_CONFLICT')
            if c.execute('PRAGMA archive.quick_check').fetchone()!=('ok',):raise CoreError('PILOT_DATABASE_INVALID')
            bound=c.execute('SELECT fingerprint,wxid FROM archive.rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
            oldsig=c.execute('SELECT signature FROM archive.rules WHERE id=?',(rule.rule_id,)).fetchone()
            if (bound and (bound[0]!=rule_fingerprint(rule) or not bound[1])) or (oldsig and oldsig[0]!=signature(rule)) or (oldsig and not bound):raise CoreError('RULE_BINDING_MIGRATION_CONFLICT')
            if c.execute('SELECT 1 FROM archive.items WHERE rule_id=? AND (account<>? OR chat<>?) LIMIT 1',(rule.rule_id,rule.account,rule.chat)).fetchone():raise CoreError('RULE_IDENTITY_MISMATCH')
            if bound:c.execute('UPDATE archive.rule_bindings SET fingerprint=? WHERE id=?',(rule_fingerprint(new),rule.rule_id))
            if oldsig:c.execute('UPDATE archive.rules SET signature=? WHERE id=?',(signature(new),rule.rule_id))
            store._save(c,new,False)
    return new
