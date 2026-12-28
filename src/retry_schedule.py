"""Durable, policy-scoped retry cooldown. Never a scan watermark."""
import json, hashlib, time
from collection_core import CoreError

class RetrySchedule:
    def __init__(self, collector, *, force=False, now=None):
        self.db=collector.db
        self.rule_id=collector.configured_rule.rule_id
        self.policy=hashlib.sha256(json.dumps([collector.policy.image,collector.policy.video, 'C2-v1']).encode()).hexdigest()
        self.force=force
        self._fixed_now=None if now is None else int(now)
        with self.db:
            self.db.execute('''CREATE TABLE IF NOT EXISTS retry_schedule(rule_id TEXT,account TEXT,chat TEXT,shard TEXT,local_id INTEGER,seq INTEGER, purpose TEXT, policy TEXT, attempted INTEGER, PRIMARY KEY(rule_id,account,chat,shard,local_id,purpose))''')
    @property
    def now(self):
        # A long scan must not backdate newly recorded failures to its start.
        return int(time.time()) if self._fixed_now is None else self._fixed_now

    def due(self,key,seq,purpose,*,local_ready=False):
        if purpose not in ('pending','upgrade'):raise CoreError('INVALID_RETRY_PURPOSE')
        if self.force:return True
        row=self.db.execute('SELECT seq,policy,attempted FROM retry_schedule WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND purpose=?',(self.rule_id,*key,purpose)).fetchone()
        if not row or row[0]!=seq:return True
        transient=purpose=='pending' and row[1]==self.policy+'-transient'
        local_failed=purpose=='pending' and row[1]==self.policy+'-local-failed'
        if local_ready and purpose=='pending' and not local_failed:return True
        if not transient and not local_failed and row[1]!=self.policy:return True
        age=self.now-row[2]
        return age<0 or age >= (30 if transient else 3600 if purpose=='pending' else 86400)
    def mark(self,m,purpose,*,transient=False,local_failed=False):
        self.mark_identity(m.key,m.sort_seq,purpose,transient=transient,local_failed=local_failed)
    def mark_identity(self,key,seq,purpose,*,transient=False,local_failed=False):
        if purpose not in ('pending','upgrade'):raise CoreError('INVALID_RETRY_PURPOSE')
        policy=(self.policy+'-local-failed' if local_failed and purpose=='pending'
                else self.policy+'-transient' if transient and purpose=='pending' else self.policy)
        with self.db:
            self.db.execute('INSERT INTO retry_schedule VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(rule_id,account,chat,shard,local_id,purpose) DO UPDATE SET seq=excluded.seq,policy=excluded.policy,attempted=excluded.attempted',(self.rule_id,*key,seq,purpose,policy,self.now))

    def recovery_order(self,rows,rule):
        """Rotate the bounded recovery queue even if the same old sources stay unavailable."""
        if rule.rule_id!=self.rule_id:raise CoreError('RULE_IDENTITY_MISMATCH')
        prior={(s,lid,purpose):attempted for s,lid,purpose,attempted in self.db.execute(
            'SELECT shard,local_id,purpose,attempted FROM retry_schedule WHERE rule_id=? AND account=? AND chat=? AND policy IN (?,?,?)',
            (self.rule_id,rule.account,rule.chat,self.policy,self.policy+'-transient',self.policy+'-local-failed'))}
        return sorted(rows,key=lambda row:prior.get((row[0],row[1],'upgrade' if row[4]=='archived' else 'pending'),-1))
