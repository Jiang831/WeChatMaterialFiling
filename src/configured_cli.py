"""Windows test-group collection pilot; the only live writes are in the owned pilot directory."""
import argparse, importlib.metadata, json, os, re, subprocess, sys, tempfile, uuid
from datetime import datetime, timezone
from pathlib import Path
import foundation as f
import runtime_manager as rm
from adapter import Adapter, AdapterError
from adapter.core import call, diagnostic_scope
from collection_core import CoreError
from collection_pilot import attachment
from configured_pilot import ConfiguredCollector,run_configured,resolve_saved_rule
from rule_store import RuleStore
from live_validation import quiet_upstream, pick
from filesystem_probe import probe

FILENAME='WMF_S3_P2_Configured_Report.json'
def safe_root(root):
    root=f.check_root(root)
    work=root/'work'; pilot=work/'configured-pilot'
    for p in (work,pilot,root/'logs'):
        if p.is_symlink() or (hasattr(p,'is_junction') and p.is_junction()) or not p.resolve().is_relative_to(root): raise f.Blocked('UNSAFE_PILOT_DIRECTORY')
    return root,pilot

def child(root,progress,events):
    rm.require_windows(); root,pilot=safe_root(root)
    if importlib.metadata.version(f.PACKAGE)!=f.LOCK['candidate']['version']: raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    print('本轮按保存的常用群聊规则试收集最近最多 60 条消息；普通附件合格则归档，图片及视频记录待办。\n不会写入正式目录、发送消息或提交扫描断点。')
    if input('确认授权测试：输入 PILOT，回车取消：').strip()!='PILOT': raise f.Blocked('USER_CANCELLED')
    WeChatDB,list_accounts,MediaDownloader,source=rm.provider_api()
    with diagnostic_scope(events,source),tempfile.TemporaryDirectory(prefix='pilot-upstream-',dir=root/'work') as work:
        progress['stage']='account_discovery'
        with quiet_upstream(): accounts=Adapter.accounts(list_accounts)
        progress['account_count']=len(accounts)
        store=RuleStore(root); rules=[r for r in store.list() if r.enabled and not r.deleted]
        choice=pick([None,*rules],lambda r: '新建常用群聊规则' if r is None else r.display_name+' | '+r.destination,'请选择规则：')
        if choice is None:
            account=pick(accounts,lambda x:x['account'],'请选择微信账号编号：')
        else:
            account=resolve_saved_rule(choice,accounts)
        with quiet_upstream():
            db=call(WeChatDB,account=account['account'],workdir=work); adapter=Adapter(account['account'],db);adapter.verify_account(account['wxid']);groups=adapter.discover_groups()['groups']
        progress['group_count']=len(groups); progress['stage']='rule_selection'
        if choice is None:
            group=pick(groups,lambda x:x['display_name']+' ['+x['chat']+']','请选择测试群编号：')
            destination=input('未来归档目录（Windows绝对路径；回车使用本轮隔离目录）：').strip().strip('"') or str(pilot/'archive')
            display=input('规则显示名称（回车使用群名）：').strip() or group['display_name']
            kinds_text=input('素材类型：1=图片 2=视频 3=文件（如 123；回车全部）：').strip() or '123'
            if not set(kinds_text)<=set('123') or len(set(kinds_text))!=len(kinds_text): raise f.Blocked('INVALID_MEDIA_SELECTION')
            kinds=tuple(k for i,k in zip('123',('image','video','file')) if i in kinds_text)
            by_sender=input('按发送者分类？输入 YES 启用，回车不启用：').strip()=='YES'
            start=input('开始日期 YYYY-MM-DD（回车不限）：').strip() or None
            end=input('结束日期 YYYY-MM-DD（回车不限）：').strip() or None
            print('将保存常用群聊规则；真实文件仍仅写入隔离目录：',pilot/'archive')
            if input('确认保存并试收集，输入 YES：').strip()!='YES': raise f.Blocked('USER_CANCELLED')
            rule=store.create(dict(account=account['account'],chat=group['chat'],display_name=display,destination=destination,kinds=kinds,by_sender=by_sender,start_date=start,end_date=end))
        else:
            rule=choice
            if not any(g['chat']==rule.chat for g in groups): raise f.Blocked('SAVED_GROUP_NOT_DISCOVERED')
            print('已载入规则：',rule.display_name,' | 实际试收集目录：',pilot/'archive')
            if input('确认按保存的规则试收集，输入 YES：').strip()!='YES': raise f.Blocked('USER_CANCELLED')
        if rule not in store.list(): raise f.Blocked('RULE_REVISION_CONFLICT')
        progress['rule_saved']=True;progress['rule_revision']=rule.revision;progress['reused_rule']=choice is not None
        progress['stage']='filesystem_probe'
        collector=ConfiguredCollector(pilot,rule,account['wxid'])
        try:
            fs=probe(collector.root/'archive');progress['filesystem']=fs
            if fs['status']!='SUPPORTED_SAMPLE': raise f.Blocked('PILOT_FILESYSTEM_UNSUPPORTED')
            with collector.db:
                recovered=collector.db.execute("UPDATE pilot_runs SET status='INTERRUPTED',finished=? WHERE status='running'",(datetime.now(timezone.utc).isoformat(),)).rowcount
            progress['interrupted_runs_detected']=recovered
            progress['stage']='history'
            with quiet_upstream():
                page=adapter.history_sample(rule.chat,limit=20,max_pages=3)
                adapter.media=call(MediaDownloader,db,save_dir=str(collector.root/'staging'),image_key_scan_timeout=30)
            progress['stage']='collection'
            def extract(m,stage):
                with quiet_upstream(): return attachment(adapter,m,stage)
            def tick(i,n,c): print(f'进度 {i}/{n} | {c}',flush=True)
            first=run_configured(collector,rule,page,extract,progress=tick)
            progress['stage']='replay'; second=None
            if first['status']!='CANCELLED':
                print('自动重放同一批次，验证去重及待办保留（不是新的历史扫描）。')
                second=run_configured(collector,rule,page,extract,progress=tick)
            target={'status':'SKIPPED'}
            try: test_target=input('是否对已存在的未来归档目录执行临时合成文件测试？输入 TEST，回车跳过：').strip()=='TEST'
            except (EOFError,KeyboardInterrupt): test_target=False
            if test_target: target=probe(Path(rule.destination))
            progress['stage']='complete'
            return {'history_count':len(page.messages),'history_diagnostic':page.diagnostic,'history_boundary':page.boundary,'page_budget':60,'filesystem':fs,'configured_destination_probe':target,'first':first,'replay':second,'replay_scope':'same_bounded_page','cursor_committed':False,'production_enabled':False}
        finally: collector.close()

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));p.add_argument('--child',action='store_true');p.add_argument('--run-id');a=p.parse_args();rid=a.run_id or uuid.uuid4().hex
    if not re.fullmatch('[0-9a-f]{32}',rid): return 2
    started=datetime.now(timezone.utc).isoformat(); progress={'stage':'runtime_precheck'};events=[]
    report={'anchor':f.ANCHOR,'version':f.VERSION,'batch':'S3_FINAL_P2_CONFIGURED_PILOT','run_id':rid,'started_utc':started,'production_gate':'BLOCKED','cursor_committed':False}
    print(f'WMF {f.VERSION} | {rid}',flush=True)
    try:
        root,_=safe_root(a.root)
        if not a.child:
            rm.require_windows()
            with rm.mutex(root) as base:
                key=rm.pointer(base)['active']
                if key is None: raise f.Blocked('SELECT_INTEGRATION_CANDIDATE_FIRST')
                rm.ready(base,key);folder=rm.candidate_path(base,key)
                code='import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("configured_cli",run_name="__main__")'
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
