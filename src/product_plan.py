"""S4 preview contract. A reviewed plan binds exact rule revisions and destinations."""
from rule_store import RuleStore
from collection_core import CoreError
from full_media import effective_policy, MediaPolicy
from product_bridge import policy_rows


def validate_plan(store, data):
    if isinstance(data,dict) and 'pending_only' in data:
        data=data.copy()
        if data.pop('pending_only') is not True or data.get('max_pages')!=20 or data.get('upgrade') is not False or data.get('force') is not False:
            raise CoreError('INVALID_SCAN_PLAN')
    if not isinstance(data, dict) or set(data) != {'approved','rules','max_pages','upgrade','force'} or data['approved'] is not True:
        raise CoreError('PLAN_APPROVAL_REQUIRED')
    full=data['max_pages']=='all_local'
    if (not full and (type(data['max_pages']) is not int or not 1 <= data['max_pages'] <= 200)
            or any(type(data[k]) is not bool for k in ('upgrade','force'))):
        raise CoreError('INVALID_SCAN_PLAN')
    records=data['rules']
    if not isinstance(records,list) or not records: raise CoreError('NO_ENABLED_RULES')
    if full and (data['upgrade'] or data['force']):raise CoreError('INVALID_SCAN_PLAN')
    if data['force'] and not data['upgrade'] and (len(records)!=1 or data['max_pages']!=20):
        raise CoreError('INVALID_SCAN_PLAN')
    current={r.rule_id:r for r in store.list() if r.enabled and not r.deleted}
    policies=policy_rows(store.root/'work/configured-pilot')
    seen=set();selected=[];approved=set()
    for entry in records:
        if not isinstance(entry,dict) or set(entry)!={'rule_id','revision','destination','copy','media_policy'} or type(entry['copy']) is not bool or type(entry['revision']) is not int or not isinstance(entry['rule_id'],str):
            raise CoreError('INVALID_SCAN_PLAN')
        rid=entry['rule_id']; rule=current.get(rid)
        if rid in seen or rule is None or rule.revision!=entry['revision'] or rule.destination!=entry['destination']:
            raise CoreError('RULE_REVISION_CONFLICT')
        if entry['media_policy']!=vars(effective_policy(rule,policies.get(rid))):raise CoreError('MEDIA_POLICY_CHANGED')
        seen.add(rid);selected.append(rule)
        if entry['copy']: approved.add(rid)
    return selected,approved,data['max_pages'],data['upgrade'],data['force']
