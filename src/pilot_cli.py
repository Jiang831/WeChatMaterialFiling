"""Windows test-group collection pilot; the only live writes are in the owned pilot directory."""
import argparse, importlib.metadata, json, os, re, subprocess, sys, tempfile, uuid
from datetime import datetime, timezone
from pathlib import Path
import foundation as f
import runtime_manager as rm
from adapter import Adapter, AdapterError
from adapter.core import call, diagnostic_scope
from collection_core import CoreError
from collection_pilot import PilotCollector, make_rule, execute, attachment
from live_validation import quiet_upstream, pick
from filesystem_probe import probe

FILENAME='WMF_S3_Collection_Pilot_Report.json'
def safe_root(root):
    root=f.check_root(root)
    work=root/'work'; pilot=work/'collection-pilot'
    for p in (work,pilot,root/'logs'):
        if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()) or not p.resolve().is_relative_to(root): raise f.Blocked('UNSAFE_PILOT_DIRECTORY')
    return root,pilot

def child(root,progress,events):
    rm.require_windows(); root,pilot=safe_root(root)
    if importlib.metadata.version(f.PACKAGE)!=f.LOCK['candidate']['version']: raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    print('本轮仅收集本人有权访问的测试群最近最多 60 条消息中的普通附件；图片及视频记录待办。\n不会写入正式目录、发送消息或提交扫描断点。')
    if input('确认授权测试：输入 PILOT，回车取消：').strip()!='PILOT': raise f.Blocked('USER_CANCELLED')
    WeChatDB,list_accounts,MediaDownloader,source=rm.provider_api()
    with diagnostic_scope(events,source),tempfile.TemporaryDirectory(prefix='pilot-upstream-',dir=root/'work') as work:
        progress['stage']='account_discovery'
        with quiet_upstream(): accounts=Adapter.accounts(list_accounts)
        progress['account_count']=len(accounts); account=pick(accounts,lambda x:x['account'],'请选择微信账号编号：')
        with quiet_upstream():
            db=call(WeChatDB,account=account['account'],workdir=work); adapter=Adapter(account['account'],db);adapter.verify_account(account['wxid']);groups=adapter.discover_groups()['groups']
        progress['group_count']=len(groups); progress['stage']='group_selection'
        group=pick(groups,lambda x:x['display_name']+' ['+x['chat']+']','请选择原来的测试群编号：')
        print('测试输出目录：',pilot/'archive')
        if input('确认只处理该测试群并允许在本机测试目录保存附件，输入 YES：').strip()!='YES': raise f.Blocked('USER_CANCELLED')
        progress['stage']='filesystem_probe'
        collector=PilotCollector(pilot)
        try:
            fs=probe(collector.root/'archive');progress['filesystem']=fs
            if fs['status']!='SUPPORTED_SAMPLE': raise f.Blocked('PILOT_FILESYSTEM_UNSUPPORTED')
            with collector.db:
                recovered=collector.db.execute("UPDATE pilot_runs SET status='INTERRUPTED',finished=? WHERE status='running'",(datetime.now(timezone.utc).isoformat(),)).rowcount
            progress['interrupted_runs_detected']=recovered
            rule=make_rule(account['account'],group['chat'],group['display_name'],str(pilot/'archive'))
            progress['stage']='history'
            with quiet_upstream():
                page=adapter.history_sample(group['chat'],limit=20,max_pages=3)
                adapter.media=call(MediaDownloader,db,save_dir=str(collector.root/'staging'),image_key_scan_timeout=30)
            progress['stage']='collection'
            def extract(m,stage):
                with quiet_upstream(): return attachment(adapter,m,stage)
            def tick(i,n,c): print(f'进度 {i}/{n} | {c}',flush=True)
            first=execute(collector,rule,page,extract,progress=tick)
            progress['stage']='replay'; second=None
            if first['status']!='CANCELLED':
                print('自动重放同一批次，验证去重及待办保留（不是新的历史扫描）。')
                second=execute(collector,rule,page,extract,progress=tick)
            progress['stage']='complete'
            return {'history_count':len(page.messages),'history_diagnostic':page.diagnostic,'filesystem':fs,'first':first,'replay':second,'replay_scope':'same_bounded_page','cursor_committed':False,'production_enabled':False}
        finally: collector.close()

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));p.add_argument('--child',action='store_true');p.add_argument('--run-id');a=p.parse_args();rid=a.run_id or uuid.uuid4().hex
    if not re.fullmatch('[0-9a-f]{32}',rid): return 2
    started=datetime.now(timezone.utc).isoformat(); progress={'stage':'runtime_precheck'};events=[]
    report={'anchor':f.ANCHOR,'version':f.VERSION,'batch':'S3_FINAL_P1_COLLECTION_PILOT','run_id':rid,'started_utc':started,'production_gate':'BLOCKED','cursor_committed':False}
    print(f'WMF {f.VERSION} | {rid}',flush=True)
    try:
        root,_=safe_root(a.root)
        if not a.child:
            rm.require_windows()
            with rm.mutex(root) as base:
                key=rm.pointer(base)['active']
                if key is None: raise f.Blocked('SELECT_INTEGRATION_CANDIDATE_FIRST')
                rm.ready(base,key);folder=rm.candidate_path(base,key)
                code='import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("pilot_cli",run_name="__main__")'
                cmd=[str(rm.python_at(folder)),'-I','-X','utf8','-c',code,str(Path(__file__).parent),'--child','--root',str(root),'--run-id',rid]
                rc=subprocess.call(cmd,env=rm.safe_env(),cwd=folder)
                try: current=f.load(root/'logs'/FILENAME)
                except (OSError,ValueError): current={}
                if current.get('run_id')==rid and current.get('version')==f.VERSION: return rc
                raise f.Blocked('CHILD_REPORT_MISSING_OR_STALE')
        pilot=child(root,progress,events);report.update(status='PILOT_COLLECTED',pilot=pilot)
    except (f.Blocked,CoreError,AdapterError) as e: report.update(status='BLOCKED',reason=str(e))
    except (Exception,KeyboardInterrupt) as e: report.update(status='ERROR',error_type=type(e).__name__)
    report.update(progress=progress,diagnostics=events,finished_utc=datetime.now(timezone.utc).isoformat())
    try: f.atomic_json(safe_root(a.root)[0]/'logs'/FILENAME,report)
    except Exception: print('无法写入报告。');return 1
    print('报告：',root/'logs'/FILENAME if 'root' in locals() else FILENAME)
    if report['status']!='PILOT_COLLECTED': print('未完成：',report.get('reason',report.get('error_type')));return 2
    print('本次有限试收集结束。待办不代表已归档；正式收集仍关闭。')
    return 0 if report['pilot']['first']['status']=='COMPLETED_BOUNDED' and report['pilot']['replay'] and report['pilot']['replay']['status']=='COMPLETED_BOUNDED' else 3
if __name__=='__main__': sys.exit(main())
