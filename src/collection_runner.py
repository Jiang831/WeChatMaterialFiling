"""Bounded synthetic collection runner; deliberately no production cursor or writes."""
from collections import Counter
from collection_core import FixtureCollector, Rule, CoreError
from adapter import Adapter, Message
import threading

def execute_fixture(collector,rule,messages,extract,cancel=None,progress=None):
    if not isinstance(collector,FixtureCollector): raise CoreError('FIXTURE_COLLECTOR_REQUIRED')
    rule.validate(); messages=tuple(messages)
    if any(not isinstance(m,Message) or m.account!=rule.account or m.chat!=rule.chat for m in messages): raise CoreError('RULE_IDENTITY_MISMATCH')
    if len({m.key for m in messages})!=len(messages): raise CoreError('DUPLICATE_BATCH_IDENTITY')
    cancel=cancel or threading.Event(); counts=Counter(); total=len(messages)
    for m in messages:
        if cancel.is_set(): break
        kind='file' if m.kind=='file_candidate' else m.kind
        if not rule.enabled or kind not in rule.kinds: counts['skipped']+=1
        else:
            try: counts[collector.process(rule,m,extract(m))]+=1
            except (CoreError,OSError): counts['failed']+=1
        if progress: progress({'processed':sum(counts.values()),'total':total,'counts':dict(counts)})
    return {'status':'CANCELLED' if sum(counts.values())<total else 'COMPLETED_WITH_PENDING' if counts['pending'] or counts['failed'] else 'COMPLETED','processed':sum(counts.values()),'total':total,'counts':dict(counts),'cursor_committed':False,'production_enabled':False}
