"""Read-only plan for one configured group, not a collector.
No filesystem publication, no cursor commit, no upstream access here.
"""
from collections import Counter
from datetime import datetime, date, tzinfo
from adapter import Message, Page
from rule_store import GroupRule
from collection_core import CoreError

def plan(rule: GroupRule, page: Page, *, zone: tzinfo):
    rule.validate()
    if not isinstance(page,Page) or zone is None:
        raise CoreError('INVALID_PLAN_INPUT')
    seen=set(); counts=Counter(); selected=[]
    for m in page.messages:
        if not isinstance(m,Message) or (m.account,m.chat)!=(rule.account,rule.chat):
            raise CoreError('RULE_IDENTITY_MISMATCH')
        if m.key in seen: raise CoreError('DUPLICATE_BATCH_IDENTITY')
        seen.add(m.key)
        kind='file' if m.kind=='file_candidate' else m.kind
        if rule.deleted or not rule.enabled or kind not in rule.kinds:
            counts['skipped']+=1; continue
        if rule.start_date or rule.end_date:
            try:
                if m.create_time is None: raise ValueError()
                day=datetime.fromtimestamp(m.create_time,zone).date()
            except (ValueError,OverflowError,OSError,TypeError):
                counts['date_unknown']+=1;continue
            if ((rule.start_date and day<date.fromisoformat(rule.start_date)) or
                (rule.end_date and day>date.fromisoformat(rule.end_date))):
                counts['outside_date_range']+=1;continue
        counts['eligible']+=1; selected.append(m)
    return tuple(selected), {'status':'PLAN_ONLY','counts':dict(counts), 'rule_revision':rule.revision,
        'coverage':page.diagnostic or 'UNVERIFIED','cursor_committed':False,'production_enabled':False}
