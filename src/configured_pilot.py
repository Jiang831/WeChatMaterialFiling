"""Persistent-rule bounded trial; never writes to the configured production destination."""
from datetime import datetime, timezone, timedelta
from pathlib import PureWindowsPath
import hashlib,json,re
from collection_pilot import PilotCollector,execute
from collection_core import CoreError,safe_name
from rule_store import GroupRule

ZONE=timezone(timedelta(hours=8))

def rule_fingerprint(rule):
    # Enabling/disabling and revision-only edits do not invalidate historical archives.
    body=rule.as_dict(); body.pop('enabled');body.pop('revision');body.pop('deleted');body.pop('layout',None);body.pop('quality_override',None)
    return hashlib.sha256(json.dumps(body,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

class ConfiguredCollector(PilotCollector):
    marker_name='.wmf-configured-pilot'
    marker_value='configured-bounded-attachments-v1'
    db_name='configured.db'
    def __init__(self,root,rule,wxid):
        rule.validate()
        if not rule.enabled or rule.deleted: raise CoreError('RULE_DISABLED')
        if not isinstance(wxid,str) or not wxid.strip(): raise CoreError('ACCOUNT_IDENTITY_UNCONFIRMED')
        self.configured_rule=rule
        super().__init__(root)
        try:
            with self.db:
                self.db.execute('CREATE TABLE IF NOT EXISTS rule_bindings(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, wxid TEXT NOT NULL)')
                self.db.execute('BEGIN IMMEDIATE')
                old=self.db.execute('SELECT fingerprint,wxid FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone()
                expected=(rule_fingerprint(rule),wxid)
                if old and old!=expected: raise CoreError('RULE_LAYOUT_OR_ACCOUNT_CHANGED_MIGRATION_REQUIRED')
                self.db.execute('INSERT OR IGNORE INTO rule_bindings VALUES(?,?,?)',(rule.rule_id,*expected))
        except BaseException:
            self.close();raise
    def _destination(self,r,m,kind,result,p):
        if r.rule_id!=self.configured_rule.rule_id: raise CoreError('RULE_IDENTITY_MISMATCH')
        if not result.original_name: raise CoreError('ORIGINAL_NAME_REQUIRED')
        # Original name from verified message metadata, not upstream's technical output name.
        name=PureWindowsPath(result.original_name).name
        ext=PureWindowsPath(name).suffix
        ext=ext.lower() if re.fullmatch(r'\.[a-zA-Z0-9]{1,10}',ext) else '.bin'
        stem=safe_name(PureWindowsPath(name).stem)[:40].rstrip(' .') or 'unknown'
        try: day=datetime.fromtimestamp(m.create_time,ZONE).strftime('%Y-%m-%d')
        except (ValueError,OverflowError,OSError,TypeError): day='日期未知'
        folder=self.root/'archive'/(safe_name(self.configured_rule.display_name)[:24]+'-'+r.rule_id)/'文件'/day
        if r.by_sender:
            sender=m.sender or 'unknown'; folder=folder/(safe_name(sender)[:20]+'-'+hashlib.sha256(sender.encode()).hexdigest()[:10])
        # Short display suffix, full digest checked by archive core. A collision blocks, never overwrites.
        return folder/(stem+'__'+result.sha256[:16]+ext)
    def _quality_allowed(self,r,kind,result):
        return super()._quality_allowed(r,kind,result) and bool(result.original_name)

def run_configured(collector,rule,page,extract,**kwargs):
    if not isinstance(collector,ConfiguredCollector) or collector.configured_rule!=rule: raise CoreError('CONFIGURED_RULE_MISMATCH')
    return execute(collector,rule,page,extract,**kwargs)

def resolve_saved_rule(rule,accounts):
    rule.validate()
    if not rule.enabled or rule.deleted: raise CoreError('RULE_DISABLED')
    found=[a for a in accounts if a.get('account')==rule.account]
    if len(found)!=1: raise CoreError('SAVED_ACCOUNT_UNAVAILABLE')
    return found[0]
