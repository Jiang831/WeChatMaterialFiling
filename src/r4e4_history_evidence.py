"""Summarize an existing WMF trial report and worker receipt without opening any database."""

import argparse
import hashlib
import json
import re
from collections import Counter
from pathlib import Path

from foundation import ANCHOR, VERSION


REASONS = ('UPSTREAM_CALL_FAILED', 'IMAGE_READ_TIMEOUT', 'IMAGE_KEY_UNAVAILABLE', 'ATTACHMENT_TYPE_UNCONFIRMED', 'MERGED_RECORD_UNCONFIRMED', 'MERGED_FILE_SOURCE_UNCONFIRMED', 'MERGED_MEDIA_NOT_DOWNLOADED',
           'MEDIA_NOT_AVAILABLE', 'MEDIA_DECODE_FAILED','VIDEO_EMPTY_PLACEHOLDER','VIDEO_EXPIRED_OR_DELETED','VIDEO_ORIGINAL_EXPIRED', 'ATTACHMENT_METADATA_MISSING', 'MESSAGE_METADATA_MISMATCH',
           'IMAGE_ORIGINAL_UNCONFIRMED', 'VIDEO_HIGH_QUALITY_UNCONFIRMED', 'SOURCE_IDENTITY_MISMATCH', 'SOURCE_MISSING')


def count(value):
    if type(value) is not int or value < 0:
        raise ValueError('Invalid report count')
    return value


def summarize(report,worker):
    run_id=report['run_id']
    if (not isinstance(run_id,str) or not re.fullmatch(r'[a-f0-9]{32}',run_id)
            or run_id!=worker['run_id'] or report['anchor']!=ANCHOR or report['version']!=VERSION
            or '2.0.0-dev.'+worker['host_version']!=VERSION):
        raise ValueError('Report and worker identities do not match')
    pilot=report['pilot']
    exit_code=worker['exit_code']
    if (report['status']!='COMBINED_PILOT_COLLECTED' or type(exit_code) is not int or exit_code not in (0,3)
            or report['production_gate']!='BLOCKED' or report['cursor_committed'] is not False
            or pilot['cursor_committed'] is not False or pilot['production_enabled'] is not False or pilot.get('cancelled',False) is not False):
        raise ValueError('Expected a completed trial observation with the production gate blocked')
    rules=pilot['rules']
    if len(rules)!=count(pilot['executed_rules']) or len(rules)!=count(pilot['rule_count']) or not rules:
        raise ValueError('Trial rule counts do not match')
    groups=[]
    total=Counter()
    all_reasons=Counter()
    all_complete=True
    for index,rule in enumerate(rules,1):
        coverage=rule['coverage']
        collection=rule['collection']
        counts=collection['counts']
        reasons=Counter()
        for name,value in collection['pending_reasons'].items():
            reasons[name if name in REASONS else 'OTHER_PENDING']+=count(value)
        numbers={'observations':count(coverage['messages']),'new_archived':count(counts.get('archived',0)),
                 'new_published':count(rule['publication']['counts'].get('published',0)),
                 'pending':count(counts.get('pending',0))}
        if sum(reasons.values())!=numbers['pending']:
            raise ValueError(f'Trial pending counts do not match for group {index}')
        status=rule['status']
        if coverage['coverage_proven'] is not False or coverage['cursor_committed'] is not False or status not in ('PARTIAL','COMPLETE_OBSERVED','PARTIAL_SCAN_BUDGET'):
            raise ValueError(f'Unexpected coverage result for historical trial group {index}')
        if collection.get('cursor_committed',False) is not False or collection.get('production_enabled',False) is not False:
            raise ValueError('Unexpected production state')
        if status=='COMPLETE_OBSERVED':
            if (coverage.get('observed_end') is not True or coverage.get('budget_exhausted') is not False
                    or numbers['pending'] or count(counts.get('failed',0))
                    or collection.get('status')!='COMPLETE_OBSERVED'
                    or rule['publication'].get('status') not in ('PUBLISHED_OBSERVED_ARCHIVES','NO_ELIGIBLE_FILES','ALREADY_PILOT_DESTINATION','SKIPPED')):
                raise ValueError('Inconsistent completed observation')
        else:
            all_complete=False
        if status=='PARTIAL_SCAN_BUDGET' and (coverage.get('budget_exhausted') is not True or coverage.get('observed_end') is not False):
            raise ValueError('Inconsistent scan limit')
        breakdown=collection.get('nonfile_counts')
        if breakdown is not None:
            if not isinstance(breakdown,dict) or set(breakdown)-{'reply','mini_program','merged','web_card','finder_profile','finder_post','finder_live','solitaire','text_notice','other'}:
                raise ValueError('Invalid non-file categories')
            if sum(count(n) for n in breakdown.values())!=count(counts.get('excluded',0)):
                raise ValueError('Non-file totals do not match')
        total.update(numbers)
        all_reasons.update(reasons)
        groups.append({'group_index':index,'state':status,'coverage_proven':False,'cursor_committed':False,
                       'counts':numbers,'pending_reasons':dict(reasons)})
        if 'retry_by_reason' in collection:
            breakdown_by_reason=collection['retry_by_reason']
            retry=collection.get('retry_outcome')
            states=('archived','linked','excluded','pending')
            transitions=Counter()
            if (not isinstance(breakdown_by_reason,dict) or not isinstance(retry,dict)
                    or set(breakdown_by_reason)-set(REASONS)-{'OTHER_PENDING'}):
                raise ValueError('Invalid retry categories')
            for outcomes in breakdown_by_reason.values():
                if (not isinstance(outcomes,dict) or set(outcomes)-set(states)-{'reason_changed'}
                        or count(outcomes.get('reason_changed',0))>count(outcomes.get('pending',0))):
                    raise ValueError('Invalid retry transitions')
                transitions.update({k:count(outcomes.get(k,0)) for k in states})
            if (sum(transitions.values())!=count(retry.get('previous'))
                    or any(transitions[k]!=count(retry.get(k,0)) for k in states)):
                raise ValueError('Mismatched retry totals')
            groups[-1]['retry_by_reason']=breakdown_by_reason
        if any(k in coverage for k in ('all_local','reverse_matched','reverse_windows','scan_attempts','previously_absent')):
            matched=count(coverage.get('reverse_matched'))
            attempts=count(coverage.get('scan_attempts'))
            windows=count(coverage.get('reverse_windows'))
            full=coverage.get('all_local')
            ended=coverage.get('observed_end')
            absent=count(coverage.get('previously_absent')) if ended else None
            if (type(full) is not bool or type(ended) is not bool or full and not ended or
                    coverage.get('budget_exhausted') is not (not ended) or not windows or
                    attempts not in (1,2) or matched!=numbers['observations'] or
                    absent and status=='COMPLETE_OBSERVED'):
                raise ValueError('Inconsistent reverse scan')
            groups[-1]['history_check']=dict(all_local=full,reverse_matched=matched,reverse_windows=windows,
                                              scan_attempts=attempts,previously_absent=absent)
        if any(k in coverage for k in ('index_matched','index_shards','index_passes')):
            if ('history_check' not in groups[-1] or not coverage.get('all_local')
                    or count(coverage.get('index_matched'))!=numbers['observations']
                    or not count(coverage.get('index_shards')) or count(coverage.get('index_passes'))!=2):
                raise ValueError('Inconsistent group inventory')
            groups[-1]['history_check'].update({k:coverage[k] for k in ('index_matched','index_shards','index_passes')})
        if 'local_checkpoint' in coverage:
            checkpoint=coverage['local_checkpoint']
            accepted=checkpoint in ('SAVED','UNCHANGED')
            if ('index_matched' not in coverage or not accepted and checkpoint not in ('GAP','HELD','UNAVAILABLE','CHANGED','STALE','UNVERIFIED')
                    or accepted!=(status=='COMPLETE_OBSERVED')
                    or accepted and (coverage.get('history_final_match') is not True or coverage.get('history_unreadable')
                                     or coverage.get('history_missing') or coverage.get('history_missing_shards')
                                     or rule['publication']['status'] not in ('NO_ELIGIBLE_FILES','PUBLISHED_OBSERVED_ARCHIVES'))):
                raise ValueError('Inconsistent local checkpoint')
            groups[-1]['history_check']['local_checkpoint']=checkpoint
            if 'receipts_verified' in coverage:
                verified=coverage['receipts_verified']
                if type(verified) is not bool or accepted and not verified or verified and (
                        count(coverage.get('verified_identities'))!=count(collection.get('selected'))
                        or count(collection.get('processed'))!=collection['selected']):
                    raise ValueError('Inconsistent publication receipts')
                groups[-1]['history_check']['receipts_verified']=verified
                if verified:groups[-1]['history_check']['verified_identities']=coverage['verified_identities']
            for field in ('history_baseline','history_missing','history_missing_shards','history_late','history_unreadable'):
                if field in coverage:groups[-1]['history_check'][field]=count(coverage[field])
        if breakdown is not None:groups[-1]['nonfile_counts']=dict(breakdown)
    if all_complete!=(exit_code==0):
        raise ValueError('Trial status and exit code do not match')
    return {'schema':'wmf.e4d.historical-trial-summary.v1','report_worker_match':True,'worker_exit_code':exit_code,
            'groups':groups,'counts':dict(total),'pending_reasons':dict(all_reasons),
            'media_validation':'NOT_RUN','production_gate':'BLOCKED'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report',type=Path,required=True)
    parser.add_argument('--worker',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    report=args.report.read_bytes()
    worker=args.worker.read_bytes()
    result=summarize(json.loads(report),json.loads(worker))
    result['input_sha256']={'report':hashlib.sha256(report).hexdigest(),'worker':hashlib.sha256(worker).hexdigest()}
    with args.output.open('x',encoding='utf-8',newline='\n') as stream:
        json.dump(result,stream,ensure_ascii=False,indent=2)
        stream.write('\n')


if __name__=='__main__':
    main()
