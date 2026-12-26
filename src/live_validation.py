"""Local, explicitly selected sample validation. Never archives or commits watermarks.
Only use your own account and a test group you are authorized to read. No report identifiers.
"""
import argparse, importlib.metadata, logging, sys, tempfile, hashlib, shutil, uuid
from datetime import datetime, timezone
from pathlib import Path
from contextlib import contextmanager
import foundation as f
import runtime_manager as rm
from adapter import Adapter, AdapterError, Result
from adapter.core import call, diagnostic_scope

@contextmanager
def quiet_upstream():
    # The upstream installs a root console handler. Suppress raw messages during
    # sample calls; Adapter.call still attaches its own warning counter.
    root=logging.getLogger(); old=root.handlers[:]; root.handlers[:]=[logging.NullHandler()]
    try: yield
    finally: root.handlers[:]=old

def pick(rows, label, prompt, ask=input, emit=print):
    if not rows: raise f.Blocked('NO_SAMPLE_CANDIDATES')
    for i,row in enumerate(rows,1): emit(f'{i}. {label(row)}')
    value=ask(prompt).strip()
    if not value: raise f.Blocked('USER_CANCELLED')
    if not value.isascii() or not value.isdecimal() or not 1<=int(value)<=len(rows): raise f.Blocked('INVALID_SELECTION')
    return rows[int(value)-1]

def keep_sample(root,kind,result):
    # Explicit local-only copy, never overwrite previous evidence or source files.
    if kind not in ('image','video','file'): raise f.Blocked('INVALID_MEDIA_KIND')
    base=root/'work'/'validation-results'
    if base.is_symlink() or not base.resolve().is_relative_to(root.resolve()): raise f.Blocked('UNSAFE_EVIDENCE_DIRECTORY')
    base.mkdir(exist_ok=True)
    suffix=Path(result.path).suffix.lower()
    if suffix not in ('.jpg','.jpeg','.png','.gif','.webp','.mp4','.zip','.pdf','.txt','.bin'): suffix='.bin'
    for i in range(1,10001):
        folder=base/f'sample-{i:04d}'
        try: folder.mkdir()
        except FileExistsError: continue
        out=folder/(kind+suffix)
        try:
            with Path(result.path).open('rb') as src,out.open('xb') as dst: shutil.copyfileobj(src,dst)
            if f.sha(out)!=result.sha256: raise f.Blocked('EVIDENCE_COPY_MISMATCH')
            return out
        except Exception:
            out.unlink(missing_ok=True);folder.rmdir();raise
    raise f.Blocked('EVIDENCE_DIRECTORY_LIMIT')

def verify_wechat_video(result, reference, independent, evidence, confirm):
    """Second reference must be independently exported by the operator from the
    selected message. No claim about the pre-send bytes or automatic playback."""
    if result.reason!='REFERENCE_HASH_MISMATCH' or not result.path or not result.sha256:
        return result
    candidate=Path(result.path); independent=Path(independent); reference=Path(reference)
    evidence['wechat_copy_operator_confirmed']=bool(confirm)
    if not confirm: return result
    try:
        if not independent.is_file() or independent.stat().st_size<=0:
            evidence['wechat_copy_check']='INVALID_REFERENCE'; return result
        # Disallow using the test output (including copies inside its designated
        # staging/evidence tree, checked by caller) or the original as the second reference.
        if independent.samefile(candidate) or independent.samefile(reference):
            evidence['wechat_copy_check']='REFERENCE_NOT_INDEPENDENT'; return result
        if evidence.get('extracted_format')!='mp4_family':
            evidence['wechat_copy_check']='VIDEO_FORMAT_UNCONFIRMED'; return result
        evidence['wechat_copy_size_bytes']=independent.stat().st_size
        evidence['wechat_copy_matches_reference']=f.sha(independent)==f.sha(reference)
        evidence['wechat_copy_sha256_match']=f.sha(independent)==result.sha256 and f.sha(candidate)==result.sha256
        if evidence['wechat_copy_sha256_match'] and not evidence['wechat_copy_matches_reference']:
            evidence['wechat_copy_check']='MATCH'
            return Result('wechat_copy_verified','wechat_copy_verified',result.path,result.sha256,result.size_bytes)
        evidence['wechat_copy_check']='MISMATCH'
    except OSError:
        evidence['wechat_copy_check']='REFERENCE_IO_FAILED'
    return result

def validate_samples(adapter,chat,root,ask=input,emit=print,*,video_only=False):
    # User selected this one test group. Bounded, double-checked metadata sample.
    with quiet_upstream(): page=adapter.history_sample(chat,limit=20,max_pages=3)
    report={'history_count':len(page.messages),'history_diagnostic':page.diagnostic,'cursor_committed':False,'samples':{}}
    for kind in ('image','video','file'):
        if video_only and kind!='video':
            report['samples'][kind]={'status':'SKIPPED_VIDEO_ONLY'};continue
        options=[m for m in page.messages if m.kind==kind or (kind=='file' and m.kind=='file_candidate')]
        if not options:
            report['samples'][kind]={'status':'NO_CANDIDATE'}; continue
        emit(f'\n{kind}: select your known test message; Enter skips this type. Newest first.')
        with quiet_upstream(): labels={m.key:adapter.sample_label(m) for m in options}
        try: m=pick(options,lambda x:labels[x.key], 'Sample number / 消息编号: ',ask,emit)
        except f.Blocked as e:
            if str(e)!='USER_CANCELLED': raise
            report['samples'][kind]={'status':'SKIPPED'};continue
        raw=ask('Path of the matching known original file (Enter skips): ').strip().strip('"')
        if not raw: report['samples'][kind]={'status':'SKIPPED'};continue
        ref=Path(raw)
        if not ref.is_file() or ref.stat().st_size<=0: report['samples'][kind]={'status':'INVALID_REFERENCE'};continue
        evidence={'reference_size_bytes':ref.stat().st_size,'candidate_count':len(options)}
        reference_hash=f.sha(ref)
        reference_md5=None
        if kind=='file':
            with ref.open('rb') as stream: reference_md5=hashlib.file_digest(stream,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()
        emit(f'参考原件：{ref.name} | {evidence["reference_size_bytes"]} bytes')
        with tempfile.TemporaryDirectory(prefix='sample-',dir=root/'work/staging') as stage:
            with quiet_upstream(): result=adapter.extract_sample(m,stage,reference_hash,'original_only',evidence=evidence,reference_mid=(kind=='image'),reference_md5=reference_md5)
            if kind=='video' and result.reason=='REFERENCE_HASH_MISMATCH' and result.path:
                emit('视频与发送前原件不同。可在微信中找到刚选中的同一条视频，使用微信自带的保存功能另存到测试目录，再确认可完整播放。不要使用 WMF 提取文件作为对照。')
                second=ask('微信独立另存的同一条视频路径（回车跳过）: ').strip().strip('"')
                if second:
                    independent=Path(second)
                    try: inside_work=independent.resolve().is_relative_to((root/'work').resolve())
                    except OSError: inside_work=True
                    if inside_work: evidence['wechat_copy_check']='REFERENCE_NOT_INDEPENDENT'
                    else:
                        confirm=ask('确认该文件直接由微信另存、对应同一消息且完整播放正常？输入 YES: ').strip()=='YES'
                        result=verify_wechat_video(result,ref,independent,evidence,confirm)
                        # Sample-only fallback, with independently confirmed reference.
                        # Do not search if the reference is invalid or the first result matched.
                        if confirm and result.reason=='REFERENCE_HASH_MISMATCH' and evidence.get('wechat_copy_check')=='MISMATCH' and hasattr(adapter.db,'account_dir'):
                            from video_candidates import find_verified_candidate
                            with quiet_upstream(): alternate=find_verified_candidate(adapter,m,independent,stage,evidence)
                            if alternate is not None:
                                evidence['initial_extracted_size_bytes']=evidence.get('extracted_size_bytes')
                                evidence['extracted_size_bytes']=alternate.size_bytes
                                evidence['reference_sha256_match']=f.sha(ref)==alternate.sha256
                                evidence['wechat_copy_sha256_match']=True
                                evidence['wechat_copy_check']='MATCH_ALTERNATE_CANDIDATE'
                                result=alternate
            report['samples'][kind]=dict(result.public(),evidence=evidence)
            emit(f'{kind}: {result.status} / {result.reason or result.quality}')
            if evidence.get('image_status_reason'): emit(f'本地图片档位：{evidence["image_status_reason"]} | {evidence["image_tiers_bytes"]}')
            if evidence.get('extracted_size_bytes') is not None: emit(f'提取大小：{evidence["extracted_size_bytes"]} bytes | 格式：{evidence.get("extracted_format","unknown")}')
            if result.reason in ('REFERENCE_HASH_MISMATCH','MESSAGE_METADATA_MISMATCH') and result.path and ask('保留本次不匹配的提取文件供本机比对？输入 KEEP 确认，回车跳过: ').strip()=='KEEP':
                try:
                    saved=keep_sample(root,kind,result); evidence['local_comparison_saved']=True; emit(f'仅本机保存：{saved}')
                except (OSError,f.Blocked): evidence['local_comparison_saved']=False; emit('本机比较文件保存失败；诊断报告仍将保留。')
    report['all_three_reference_verified']=all(report['samples'].get(k,{}).get('status')=='sample_verified' for k in ('image','video','file'))
    report['wechat_media_sample_verified']={k:report['samples'].get(k,{}).get('status') in (('sample_verified','wechat_copy_verified') if k=='video' else ('sample_verified',)) for k in ('image','video','file')}
    return report

def child(root, progress=None, events=None, *, video_only=False):
    progress={} if progress is None else progress
    events=[] if events is None else events
    def stage(name, label):
        progress["stage"]=name; print(label,flush=True)
    stage("environment", "[1/6] 检查独立运行环境")
    rm.require_windows(); root=f.check_root(root)
    if importlib.metadata.version(f.PACKAGE)!=f.LOCK['candidate']['version']: raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    if input('Only your own authorized account/test group. Upstream may create local cache files. No sending or UI automation. Type SAMPLE to continue: ').strip()!='SAMPLE': raise f.Blocked('USER_CANCELLED')
    stage("upstream_import", "[2/6] 加载锁定上游")
    WeChatDB,list_accounts,MediaDownloader,source=rm.provider_api()
    with diagnostic_scope(events,source):
        return sample_work(root,progress,stage,WeChatDB,list_accounts,MediaDownloader,video_only=video_only)

def sample_work(root,progress,stage,WeChatDB,list_accounts,MediaDownloader,*,video_only=False):
    stage('account_discovery','[3/6] 查找微信账号')
    with quiet_upstream(): accounts=Adapter.accounts(list_accounts)
    progress['account_count']=len(accounts)
    stage('account_selection','请选择本人有权访问的微信账号')
    account=pick(accounts,lambda r:r['account'],'Choose your account / 账号编号: ')
    # The upstream owns its local cache management; do not export cache or credentials.
    # A new temporary workdir is scoped to this validation and removed on normal exit.
    with tempfile.TemporaryDirectory(prefix='validation-',dir=root/'work') as work:
        stage('database_open','[4/6] 打开选定账号的数据环境')
        with quiet_upstream():
            db=call(WeChatDB,account=account['account'],workdir=work)
            adapter=Adapter(account['account'],db)
            adapter.verify_account(account['wxid'])
        stage('group_discovery','[5/6] 读取测试群聊列表')
        with quiet_upstream(): groups=adapter.discover_groups()['groups']
        progress['group_count']=len(groups)
        group=pick(groups,lambda r:r['display_name']+' ['+r['chat']+']','Select your authorized test group: ')
        if input('Confirm this is the test group containing your own test media. Type YES: ').strip()!='YES': raise f.Blocked('USER_CANCELLED')
        stage('media_initialize','[6/6] 初始化媒体验证')
        with quiet_upstream(): adapter.media=call(MediaDownloader,db,save_dir=str(root/'work/staging'),image_key_scan_timeout=30)
        stage('media_samples','请选择同一条视频及两个参考文件' if video_only else '请选择图片、视频、文件对应的测试消息及原件')
        report=validate_samples(adapter,group['chat'],root,video_only=video_only)
    stage('filesystem','可选目录写入测试（直接回车跳过）')
    from filesystem_probe import probe
    report['filesystem']={}
    for kind in ('local','network'):
        if video_only:
            report['filesystem'][kind]={'status':'SKIPPED_VIDEO_ONLY'};continue
        path=input(f'Optional {kind} directory for synthetic write/no-clobber test (Enter skips): ').strip().strip('"')
        report['filesystem'][kind]=probe(Path(path)) if path and input('Create and remove a temporary synthetic test folder only? Type TEST: ').strip()=='TEST' else {'status':'SKIPPED'}
    progress['stage']='complete'
    return report

def main():
    ap=argparse.ArgumentParser();ap.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));ap.add_argument('--child',action='store_true'); ap.add_argument('--video-only',action='store_true'); ap.add_argument('--run-id'); args=ap.parse_args()
    run_id=args.run_id or uuid.uuid4().hex
    if not __import__('re').fullmatch(r'[0-9a-f]{32}',run_id): return 2
    filename='WMF_A7_Video_Report.json' if args.video_only else 'WMF_S2R03_Media_Report.json'
    started=datetime.now(timezone.utc).isoformat()
    print(f'WMF {f.VERSION} | {filename} | run {run_id}',flush=True)
    progress={'stage':'runtime_precheck'}; events=[]
    try:
        root=f.check_root(args.root)
        if not args.child:
            rm.require_windows()
            with rm.mutex(root) as p:
                key=rm.pointer(p)['active']
                if key is None: raise f.Blocked('SELECT_INTEGRATION_CANDIDATE_FIRST')
                rm.ready(p,key)
                folder=rm.candidate_path(p,key)
                # -I disables global Python path; explicitly add only this project src.
                code='import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("live_validation",run_name="__main__")'
                import subprocess
                cmd=[str(rm.python_at(folder)),'-I','-c',code,str(Path(__file__).parent),'--child','--root',str(root),'--run-id',run_id]
                if args.video_only: cmd.append('--video-only')
                rc=subprocess.call(cmd,env=rm.safe_env(),cwd=folder)
                if not args.video_only: return rc
                try: current=f.load(root/'logs'/filename)
                except (OSError,ValueError): current={}
                if current.get('run_id')==run_id and current.get('version')==f.VERSION: return rc
                raise f.Blocked('CHILD_REPORT_MISSING_OR_STALE')
        report={'anchor':f.ANCHOR,'version':f.VERSION,'upstream':f.LOCK['candidate']['version'],'production_gate':'BLOCKED','status':'SAMPLE_COLLECTED','sample':child(root,progress,events,video_only=True) if args.video_only else child(root,progress,events)}
    except (f.Blocked,AdapterError) as e:
        report={'anchor':f.ANCHOR,'version':f.VERSION,'production_gate':'BLOCKED','status':'BLOCKED','reason':str(e)}
    except (Exception,KeyboardInterrupt) as e:
        report={'anchor':f.ANCHOR,'version':f.VERSION,'production_gate':'BLOCKED','status':'ERROR','error_type':type(e).__name__}
    report['progress']=progress; report['diagnostics']=events
    report.update(run_id=run_id,started_utc=started,finished_utc=datetime.now(timezone.utc).isoformat(),batch='A7_VIDEO_ONLY' if args.video_only else 'MEDIA_SAMPLE')
    if report['status']!='SAMPLE_COLLECTED':
        print('测试未完成 / BLOCKED:',report.get('reason',report.get('error_type')), '阶段 / stage:',progress['stage'],flush=True)
    if report['status']=='SAMPLE_COLLECTED':
        if args.video_only:
            print('视频专项参考匹配通过' if report['sample']['wechat_media_sample_verified']['video'] else '视频专项尚未通过或已跳过；请上传本轮报告。',flush=True)
        else:
            print('三类样本全部通过' if report['sample']['all_three_reference_verified'] else '测试流程完成，但存在未通过或跳过的样本。',flush=True)
    if events:
        print('已记录脱敏诊断信息，详见 JSON 报告。',flush=True)
    try: f.atomic_json(f.check_root(args.root)/'logs'/filename,report)
    except Exception: print('Report write failed.');return 1
    print('Report:',f.check_root(args.root)/'logs'/filename)
    if report['status']!='SAMPLE_COLLECTED': return 2
    passed=report['sample']['wechat_media_sample_verified']['video'] if args.video_only else report['sample']['all_three_reference_verified']
    return 0 if passed else 3
if __name__=='__main__':sys.exit(main())
