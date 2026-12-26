"""C2 combined bounded scan and explicitly approved target publication."""
import sqlite3, argparse, importlib.metadata, re, subprocess, sys, uuid, json
from datetime import datetime, timezone
from pathlib import Path
import foundation as f
import runtime_manager as rm
from adapter import Adapter, AdapterError
from adapter.core import call, diagnostic_scope
from collection_core import CoreError
from rule_store import RuleStore
from live_validation import quiet_upstream, pick
from full_media_cli import safe_root

FILENAME='WMF_S3_C2_Combined_Report.json'
PRODUCT_FILENAME='WMF_S4_Product_Collection_Report.json'

from scan_cli import run_rule
from target_publish import publish
from history_checkpoint import LocalHistory

def publish_after_scan(root,pilot,rule,result,approved,*,progress=None,ledger=False,on_saved=None):
    if not approved or result.get('status') not in ('COMPLETE_OBSERVED','PARTIAL','PARTIAL_SCAN_BUDGET'):
        return {'status':'SKIPPED'}
    try:
        if rule not in RuleStore(root).list():raise CoreError('RULE_REVISION_CONFLICT')
        return publish(root,pilot,rule,approved=True,progress=progress,ledger=ledger,on_saved=on_saved)
    except (CoreError,OSError) as e:
        return {'status':'BLOCKED','reason':str(e) if isinstance(e,CoreError) else type(e).__name__}

def child(root,progress,events,plan=None,cancel_path=None,event=None):
    rm.require_windows();root,pilot=safe_root(root)
    if not rm.reviewed_version(importlib.metadata.version(f.PACKAGE)):raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    print('C2：复用规则，先收集后按明确授权发布。默认待办间隔1小时、图片升级间隔24小时；不操作微信界面、不提交正式水位。')
    if plan is None:
        if input('确认本人有权访问所选群聊，输入 PILOT：').strip()!='PILOT':raise f.Blocked('USER_CANCELLED')
    else:
        from product_plan import validate_plan
        selected,approved,value,do_upgrade,force=validate_plan(RuleStore(root),plan)
    WeChatDB,list_accounts,MediaDownloader,source=rm.provider_api()
    with diagnostic_scope(events,source):
        with quiet_upstream():accounts=Adapter.accounts(list_accounts)
        progress['account_count']=len(accounts)
        do_probe=False
        if plan is None:
            rules=[r for r in RuleStore(root).list() if r.enabled and not r.deleted]
            if not rules:raise f.Blocked('NO_ENABLED_RULES_USE_P3_SETUP')
            choice=pick([None,*rules],lambda r:'全部已启用规则' if r is None else r.display_name,'选择执行规则（1=全部）：')
            selected=rules if choice is None else [choice]
            value=input('最大分页数（每页100条，1-200；回车20）：').strip() or '20'
            if not value.isascii() or not value.isdecimal() or not 1<=int(value)<=200:raise f.Blocked('INVALID_SCAN_BUDGET')
            do_upgrade=input('尝试补收集更高图片档位？回车启用，输入 NO 跳过：').strip().upper()!='NO'
            force=input('强制重试本轮范围内的待办及图片升级？输入 RETRY，回车使用间隔：').strip()=='RETRY'
            do_probe=False
            approved=set()
            for i,r in enumerate(selected,1):
                print(f'规则 {i}：{r.display_name}\n目标：{r.destination}')
                if input('允许向此目标复制已验证素材？输入 COPY，回车仅收集：').strip()=='COPY':approved.add(r.rule_id)
            print('即将处理',len(selected),'条已保存规则。先收集至',pilot/'archive')
            if input('确认执行，输入 YES：').strip()!='YES':raise f.Blocked('USER_CANCELLED')
        results=[];cancelled=False;progress['rule_count']=len(selected)
        for i,rule in enumerate(selected,1):
            if cancel_path is not None and cancel_path.is_file():
                cancelled=True;break
            print(f'规则 {i}/{len(selected)}',flush=True);progress['rule_index']=i
            def emit(stage,**data):
                if event:event(stage,rule_index=i,rule_count=len(selected),**data)
            emit('rule_start')
            directories=set()
            def saved(path):
                directory=str(path.parent)
                if directory not in directories:
                    directories.add(directory);emit('saved_directory',saved_directory=directory)
            def publish_progress(a,n,c):
                if a%20==0 or a==n:print(f'发布 {a}/{n} | {c}',flush=True)
                emit('publication',processed=a,total=n,counts=c,throttle=a!=n)
            try:
                history=LocalHistory(pilot,rule,remember=True) if plan is not None and value=='all_local' else None
                def publish_scanned(report):
                    emit('publication',processed=None,total=None,counts=None)
                    publication=publish_after_scan(root,pilot,rule,report,rule.rule_id in approved,progress=publish_progress,ledger=plan is not None,on_saved=saved if event else None)
                    emit('publication_complete',status=publication['status'],counts=publication.get('counts'),reasons=publication.get('reasons'),reason=publication.get('reason'))
                    return publication
                mode=('fill' if plan and plan.get('pending_only') else
                      'explicit' if force else 'incremental' if plan and value==20 else 'history')
                result=run_rule(root,pilot,rule,accounts,progress,value if plan is not None else int(value),do_probe,do_upgrade,WeChatDB,MediaDownloader,collection_mode=mode,cooldown=True,force=force or mode=='fill',ledger=plan is not None,restore_missing=mode!="fill" and plan is not None and rule.rule_id in approved,event=emit if event else None,cancel_path=cancel_path,history=history,publish_scanned=publish_scanned if history else None)
                if result['status']=='CANCELLED':
                    results.append(result);progress['results_completed']=len(results)
                    emit('rule_complete',status='CANCELLED',reason=result.get('reason'))
                    cancelled=True;break
                if 'publication' not in result:
                    result['publication']=publish_scanned(result)
                if history is not None:
                    state=history.finish(result,cancel_path.is_file if cancel_path is not None else None)
                    result['coverage']['local_checkpoint']=state
                    if state not in ('SAVED','UNCHANGED') and result['status']=='COMPLETE_OBSERVED':
                        result['status']='PARTIAL'
            except (f.Blocked,CoreError,AdapterError) as e:result={'status':'BLOCKED','reason':str(e) if re.fullmatch('[A-Z0-9_]+',str(e)) else 'RULE_EXECUTION_BLOCKED'}
            except KeyboardInterrupt:result={'status':'CANCELLED'}
            except sqlite3.Error as e:
                result={'status':'ERROR','error_type':type(e).__name__,'sqlite_errorcode':getattr(e,'sqlite_errorcode',None)}
            except Exception as e:result={'status':'ERROR','error_type':type(e).__name__}
            results.append(result);progress['results_completed']=len(results)
            emit('rule_complete',status=result['status'],reason=result.get('reason') or result.get('error_type'),publication_status=result.get('publication',{}).get('status'),local_checkpoint=result.get('coverage',{}).get('local_checkpoint'),verified_identities=result.get('coverage',{}).get('verified_identities'))
            if result['status']=='CANCELLED':
                cancelled=True;break
            if i<len(selected) and cancel_path is not None and cancel_path.is_file():
                cancelled=True;break
        progress['stage']='complete'
        if event:event('report_commit',executed_rules=len(results),rule_count=len(selected))
        return {'rules':results,'rule_count':len(selected),'executed_rules':len(results),'cursor_committed':False,'production_enabled':False,'scan_strategy':'RECHECKED_RESCAN_WITH_DURABLE_RETRY_COOLDOWN_NO_WATERMARK','forced_retry':force,'cancelled':cancelled}

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));p.add_argument('--child',action='store_true');p.add_argument('--run-id');p.add_argument('--plan-stdin',action='store_true');p.add_argument('--r4-run',action='store_true');a=p.parse_args();rid=a.run_id or uuid.uuid4().hex
    if not re.fullmatch('[0-9a-f]{32}',rid): return 2
    if a.r4_run and not a.plan_stdin:return 2
    filename=Path('runs')/rid/'report.json' if a.r4_run else PRODUCT_FILENAME if a.plan_stdin else FILENAME
    started=datetime.now(timezone.utc).isoformat(); progress={'stage':'runtime_precheck'};events=[];journal=None
    report={'anchor':f.ANCHOR,'version':f.VERSION,'batch':'S4_PRODUCT_COLLECTION' if a.plan_stdin else 'S3_CLOSURE_C2_COMBINED','run_id':rid,'started_utc':started,'production_gate':'BLOCKED','cursor_committed':False}
    print(f'WMF {f.VERSION} | {rid}',flush=True)
    try:
        root,_=safe_root(a.root)
        plan=json.loads(sys.stdin.read(262145)) if a.plan_stdin else None
        if a.plan_stdin and not isinstance(plan,dict): raise f.Blocked('INVALID_SCAN_PLAN')
        if a.r4_run:
            from product_service import digest
            report['r4_scope_plan']=digest(plan)
            runpath=root/'logs'/'runs'/rid
            if not runpath.is_dir() or not runpath.resolve().is_relative_to(root/'logs') or runpath.is_symlink() or (hasattr(runpath,'is_junction') and runpath.is_junction()):return 2
        if not a.child:
            rm.require_windows()
            with rm.mutex(root) as base:
                key=rm.pointer(base)['active']
                if key is None: raise f.Blocked('SELECT_INTEGRATION_CANDIDATE_FIRST')
                rm.ready(base,key);folder=rm.candidate_path(base,key)
                code='import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("closure_cli",run_name="__main__")'
                cmd=[str(rm.python_at(folder)),'-I','-B','-X','utf8','-c',code,str(Path(__file__).parent),'--child','--root',str(root),'--run-id',rid]
                if a.plan_stdin:
                    from product_plan import validate_plan
                    validate_plan(RuleStore(root),plan)
                    rc=subprocess.run(cmd+['--plan-stdin']+(['--r4-run'] if a.r4_run else []),input=json.dumps(plan,ensure_ascii=True).encode('ascii'),env=rm.safe_env(),cwd=folder,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)).returncode
                else: rc=subprocess.call(cmd,env=rm.safe_env(),cwd=folder,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
                try: current=f.load(root/'logs'/filename)
                except (OSError,ValueError): current={}
                if current.get('run_id')==rid and current.get('version')==f.VERSION: return rc
                raise f.Blocked('CHILD_REPORT_MISSING_OR_STALE')
        if a.r4_run:
            from r4e4_events import Journal
            journal=Journal(root/'logs'/'runs'/rid,rid);event=journal.emit
            event('account_discovery')
        else:event=None
        pilot=(child(root,progress,events,plan,root/'logs'/'runs'/rid/'cancel.request',event=event) if a.r4_run else child(root,progress,events,plan)) if a.plan_stdin else child(root,progress,events);report.update(status='COMBINED_PILOT_COLLECTED',pilot=pilot)
    except (f.Blocked,CoreError,AdapterError) as e: report.update(status='BLOCKED',reason=str(e))
    except (Exception,KeyboardInterrupt) as e: report.update(status='ERROR',error_type=type(e).__name__)
    if journal is not None:report['telemetry']={'version':'wmf.product.event.v1','event_write_failed':journal.failed}
    report.update(progress=progress,diagnostics=events,finished_utc=datetime.now(timezone.utc).isoformat())
    try:
        report_target=safe_root(a.root)[0]/'logs'/filename
        if a.r4_run and (not report_target.parent.is_dir() or not report_target.resolve().is_relative_to(safe_root(a.root)[0]/'logs') or report_target.parent.is_symlink() or (hasattr(report_target.parent,'is_junction') and report_target.parent.is_junction())):return 2
        f.atomic_json(report_target,report)
    except Exception: print('无法写入报告。');return 1
    print('报告：',root/'logs'/filename if 'root' in locals() else filename)
    if report['status']!='COMBINED_PILOT_COLLECTED': print('未完成：',report.get('reason',report.get('error_type')));return 2
    print('本次收集及授权发布结束。观察到末尾不等于完整覆盖；正式门禁仍关闭。')
    return 0 if all(r['status']=='COMPLETE_OBSERVED' and r['coverage']['observed_end'] and r.get('publication',{}).get('status') in ('PUBLISHED_OBSERVED_ARCHIVES','NO_ELIGIBLE_FILES','ALREADY_PILOT_DESTINATION','SKIPPED') for r in report['pilot']['rules']) and report['pilot']['executed_rules']==report['pilot']['rule_count'] else 3
if __name__=='__main__': sys.exit(main())
