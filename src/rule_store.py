"""Persistent rule definitions in the owned state database, no archive mutations."""
import json, uuid, ntpath
from dataclasses import dataclass, asdict
from datetime import date
import foundation as f
from collection_core import Rule, CoreError

@dataclass(frozen=True)
class GroupRule:
    rule_id: str
    account: str
    chat: str
    display_name: str
    destination: str
    enabled: bool=True
    kinds: tuple=('image','video','file')
    image_policy: str='original_only'
    by_sender: bool=False
    start_date: str|None=None
    end_date: str|None=None
    revision: int=1
    deleted: bool=False
    layout: dict|None=None
    quality_override: dict|None=None
    def validate(self):
        if not all(isinstance(x,str) for x in (self.rule_id,self.account,self.chat,self.display_name,self.image_policy)) or not self.display_name.strip() or not self.account.strip(): raise CoreError('INVALID_DISPLAY_OR_IDENTITY')
        if not isinstance(self.kinds,tuple) or not all(isinstance(x,str) for x in self.kinds) or len(set(self.kinds))!=len(self.kinds): raise CoreError('INVALID_KINDS')
        Rule(self.rule_id,self.account,self.chat,self.enabled,self.kinds,self.image_policy,self.by_sender).validate()
        if not isinstance(self.destination,str): raise CoreError('INVALID_DESTINATION')
        drive,tail=ntpath.splitdrive(self.destination)
        if not drive or not tail.startswith(('\\','/')) or drive.startswith(('\\\\?','\\\\.')) or '..' in self.destination.replace('/','\\').split('\\') or any(c in self.destination for c in '\x00<>"|?*'): raise CoreError('DESTINATION_MUST_BE_ABSOLUTE_WINDOWS_PATH')
        if ':' in tail or not tail.strip('\\/'): raise CoreError('DESTINATION_ROOT_OR_ADS_NOT_ALLOWED')
        if type(self.revision) is not int or self.revision<1 or type(self.deleted) is not bool: raise CoreError('INVALID_REVISION')
        dates=[]
        for v in (self.start_date,self.end_date):
            if v is None: dates.append(None);continue
            try:
                d=date.fromisoformat(v)
                if d.isoformat()!=v: raise ValueError()
            except (ValueError,TypeError): raise CoreError('INVALID_DATE') from None
            dates.append(d)
        if all(dates) and dates[0]>dates[1]: raise CoreError('INVALID_DATE_RANGE')
        if self.deleted and self.enabled: raise CoreError('DELETED_RULE_ENABLED')
        if self.layout is not None:
            from r4d_archive import validate_options
            validate_options(self.layout)
        if self.quality_override is not None:
            from full_media import MediaPolicy
            if not isinstance(self.quality_override,dict) or set(self.quality_override)!={'image','video'}:raise CoreError('INVALID_MEDIA_POLICY')
            MediaPolicy(**self.quality_override).validate()
        return self
    def as_dict(self):
        d=asdict(self)
        if self.layout is None:d.pop("layout")
        if self.quality_override is None:d.pop("quality_override")
        return d
    @classmethod
    def from_dict(cls,d):
        d=dict(d)
        if 'kinds' in d:
            if not isinstance(d['kinds'],(tuple,list)): raise CoreError('INVALID_KINDS')
            d['kinds']=tuple(d['kinds'])
        return cls(**d).validate()

class RuleStore:
    def __init__(self,root):
        self.root=f.initialize(root)
        with f.database(self.root) as c,c:
            c.execute('CREATE TABLE IF NOT EXISTS group_rules (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, deleted INTEGER NOT NULL, body TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS group_rule_history (id TEXT, revision INTEGER, body TEXT NOT NULL, PRIMARY KEY(id,revision))')
    def list(self,include_deleted=False):
        with f.database(self.root) as c:
            rows=c.execute('SELECT body FROM group_rules WHERE deleted=0 OR ? ORDER BY id',(int(include_deleted),)).fetchall()
        return [GroupRule.from_dict(json.loads(r[0])) for r in rows]
    def create(self,values):
        if set(values)&{'rule_id','revision','deleted'}: raise CoreError('SYSTEM_FIELDS_NOT_EDITABLE')
        rule=GroupRule.from_dict(dict(values,rule_id=uuid.uuid4().hex))
        with f.database(self.root) as c,c:
            c.execute('BEGIN IMMEDIATE'); self._save(c,rule,True)
        return rule
    def edit(self,rid,revision,changes):
        if set(changes)&{'rule_id','revision','deleted','account','chat'}: raise CoreError('IDENTITY_IMMUTABLE_CREATE_NEW_RULE')
        return self._change(rid,revision,changes)
    def delete(self,rid,revision): return self._change(rid,revision,{'deleted':True,'enabled':False})
    def _change(self,rid,revision,changes):
        with f.database(self.root) as c,c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT body FROM group_rules WHERE id=? AND deleted=0',(rid,)).fetchone()
            if not row: raise CoreError('RULE_NOT_FOUND')
            old=GroupRule.from_dict(json.loads(row[0]))
            if type(revision) is not int or revision!=old.revision: raise CoreError('RULE_REVISION_CONFLICT')
            new=GroupRule.from_dict(dict(old.as_dict(),**changes,revision=revision+1));self._save(c,new,False);return new
    def _save(self,c,r,create):
        body=json.dumps(r.as_dict(),ensure_ascii=False,sort_keys=True)
        if create: c.execute('INSERT INTO group_rules VALUES(?,?,?,?)',(r.rule_id,r.revision,int(r.deleted),body))
        else: c.execute('UPDATE group_rules SET revision=?,deleted=?,body=? WHERE id=?',(r.revision,int(r.deleted),body,r.rule_id))
        c.execute('INSERT INTO group_rule_history VALUES(?,?,?)',(r.rule_id,r.revision,body))
