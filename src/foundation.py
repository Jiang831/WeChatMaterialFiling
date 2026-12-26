"""WMF S1 engineering support tooling. No WeChat access or media export."""
import argparse, contextlib, hashlib, json, os, pathlib, platform, shutil, sqlite3, struct, sys, tempfile, urllib.request, urllib.parse
from datetime import datetime, timezone
ANCHOR='WMF-2.0-PRODUCT-BASELINE-20261124'
VERSION='2.0.0-dev.S4-R4-D-DEV4'
HERE=pathlib.Path(__file__).resolve().parent.parent
LOCK=json.loads((HERE/'config/upstream.lock.json').read_text(encoding='utf-8'))
PROVIDER=LOCK['provider']
PACKAGE=PROVIDER['package']
if not __import__('re').fullmatch('[a-z0-9]+(?:-[a-z0-9]+)*',PACKAGE):raise ValueError('Invalid provider package')

def tool_version(name):
    import subprocess, re
    path=shutil.which(name)
    if not path:return None
    try:
        proc=subprocess.run([path,'-version'],capture_output=True,timeout=4,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        match=re.match(rb'(?:ffmpeg|ffprobe) version ([A-Za-z0-9._+~-]{1,100})',proc.stdout)
        return match[1].decode('ascii') if match else None
    except (OSError,subprocess.SubprocessError):return None

def _file_version_win(path):
    if os.name!='nt':return None
    try:
        import ctypes
        from ctypes import wintypes
        ver=ctypes.windll.version
        size=ver.GetFileVersionInfoSizeW(str(path),None)
        if not size:return None
        buf=ctypes.create_string_buffer(size)
        if not ver.GetFileVersionInfoW(str(path),0,size,buf):return None
        ptr=ctypes.c_void_p()
        length=wintypes.UINT()
        if not ver.VerQueryValueW(buf,'\\',ctypes.byref(ptr),ctypes.byref(length)) or length.value<52:return None
        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_=[('dwSignature',wintypes.DWORD),('dwStrucVersion',wintypes.DWORD),('dwFileVersionMS',wintypes.DWORD),('dwFileVersionLS',wintypes.DWORD)]
        info=ctypes.cast(ptr,ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        if info.dwSignature!=0xFEEF04BD:return None
        return f'{info.dwFileVersionMS>>16}.{info.dwFileVersionMS&0xFFFF}.{info.dwFileVersionLS>>16}.{info.dwFileVersionLS&0xFFFF}'
    except Exception:return None

def detect_wechat_version():
    """Read-only check for installed or running Weixin.exe file version on Windows."""
    if os.name!='nt':return None
    candidates=[]
    try:
        import ctypes
        from ctypes import wintypes
        k32=ctypes.windll.kernel32
        snap=k32.CreateToolhelp32Snapshot(0x2,0)
        if snap not in (0,-1,wintypes.HANDLE(-1).value):
            class PROCESSENTRY32W(ctypes.Structure):
                _fields_=[('dwSize',wintypes.DWORD),('cntUsage',wintypes.DWORD),('th32ProcessID',wintypes.DWORD),
                          ('th32DefaultHeapID',ctypes.c_void_p),('th32ModuleID',wintypes.DWORD),('cntThreads',wintypes.DWORD),
                          ('th32ParentProcessID',wintypes.DWORD),('pcPriClassBase',wintypes.LONG),('dwFlags',wintypes.DWORD),
                          ('szExeFile',wintypes.WCHAR*260)]
            entry=PROCESSENTRY32W(); entry.dwSize=ctypes.sizeof(PROCESSENTRY32W)
            try:
                ok=k32.Process32FirstW(snap,ctypes.byref(entry))
                while ok:
                    if entry.szExeFile.lower()=='weixin.exe':
                        h=k32.OpenProcess(0x1000,False,entry.th32ProcessID)
                        if h:
                            try:
                                buf=ctypes.create_unicode_buffer(1024); sz=wintypes.DWORD(1024)
                                if k32.QueryFullProcessImageNameW(h,0,buf,ctypes.byref(sz)):
                                    candidates.append(pathlib.Path(buf.value))
                            finally: k32.CloseHandle(h)
                    ok=k32.Process32NextW(snap,ctypes.byref(entry))
            finally: k32.CloseHandle(snap)
    except Exception: pass
    for env in ('ProgramFiles','ProgramFiles(x86)'):
        base=os.environ.get(env)
        if base: candidates.append(pathlib.Path(base)/'Tencent'/'Weixin'/'Weixin.exe')
    seen=set()
    for p in candidates:
        key=str(p).lower()
        if key in seen: continue
        seen.add(key)
        if p.is_file():
            v=_file_version_win(p)
            if v: return v
    return None

def deployment_root(project, default_home=pathlib.Path(r'C:\Jzh.software\WeChatMaterialFiling')):
    versions=project.parent
    home=(versions.parent if versions.name=='versions' and
          versions.parent.name.casefold()=='wechatmaterialfiling' else default_home)
    state=home/'state'
    legacy=default_home.parent/'WMF-2.0'
    if home==default_home and not state.exists() and (legacy/'.wmf-project.json').is_file():
        return legacy
    return state

DEFAULT_ROOT=str(deployment_root(pathlib.Path(__file__).resolve().parents[1]))
DIRS=('data','runtime/python','runtime/upstream','runtime/downloads','work/staging','work/downloads','logs')
SETTINGS={'schema_version':1,'image_policy':'original_only','allow_gui_fetch':False,'dedup_scope':'rule','run_mode':'once','upstream_candidate':'1.3.0.1'}
GROUPS={'schema_version':1,'groups':[]}
class Blocked(Exception): pass

def sha(p):
    with open(p,'rb') as f: return hashlib.file_digest(f,'sha256').hexdigest()

def load(p): return json.loads(p.read_text(encoding='utf-8-sig'))
def atomic_json(p,obj):
    p.parent.mkdir(parents=True,exist_ok=True)
    fd,n=tempfile.mkstemp(prefix='.'+p.name+'.',suffix='.tmp',dir=p.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(obj,f,ensure_ascii=False,indent=2);f.write('\n');f.flush();os.fsync(f.fileno())
        os.replace(n,p)
    finally:
        if os.path.exists(n): os.unlink(n)

def check_root(root,create=False):
    root=root.resolve(); marker=root/'.wmf-project.json'
    if root.exists() and not root.is_dir(): raise Blocked('ROOT_NOT_DIRECTORY')
    if marker.exists():
        if load(marker).get('anchor')!=ANCHOR or load(marker).get('schema_version')!=1: raise Blocked('ROOT_OWNERSHIP_MISMATCH')
    elif root.exists() and any(root.iterdir()): raise Blocked('NONEMPTY_UNOWNED_ROOT')
    elif create:
        root.mkdir(parents=True,exist_ok=True)
        # Exclusive marker creation; never adopt a nonempty legacy directory.
        try:
            with marker.open('x',encoding='utf-8') as f: json.dump({'anchor':ANCHOR,'schema_version':1},f)
        except FileExistsError:
            if load(marker).get('anchor')!=ANCHOR or load(marker).get('schema_version')!=1: raise Blocked('ROOT_OWNERSHIP_MISMATCH')
    else: raise Blocked('NOT_INITIALIZED')
    return root

@contextlib.contextmanager
def database(root):
    con=sqlite3.connect(root/'data/state.db',timeout=10)
    try:
        con.execute('PRAGMA foreign_keys=ON'); con.execute('PRAGMA busy_timeout=10000')
        yield con
    finally: con.close()

def initialize(root):
    if os.name=='nt' and (sys.version_info[:2]!=(3,12) or struct.calcsize('P')!=8): raise Blocked('PYTHON_312_X64_REQUIRED')
    root=check_root(root,True)
    for d in DIRS: (root/d).mkdir(parents=True,exist_ok=True)
    with database(root) as con:
        con.execute('BEGIN IMMEDIATE')
        try:
            ver=con.execute('PRAGMA user_version').fetchone()[0]
            if ver not in (0,1): raise Blocked('UNSUPPORTED_DB_SCHEMA')
            if ver==0:
                for sql in (HERE/'config/schema.sql').read_text(encoding='utf-8').split(';'):
                    if sql.strip(): con.execute(sql)
                con.execute('PRAGMA user_version=1')
            for file,obj in [('settings.json',SETTINGS),('groups.json',GROUPS)]:
                p=root/'data'/file
                if not p.exists(): atomic_json(p,obj)
                elif not isinstance(load(p),dict) or load(p).get('schema_version')!=1: raise Blocked('UNSUPPORTED_CONFIG_SCHEMA')
            con.commit()
        except: con.rollback();raise
    return root

def status(root):
    root=check_root(root)
    with database(root) as con:
        schema=con.execute('PRAGMA user_version').fetchone()[0]
        if schema!=1: raise Blocked('UNSUPPORTED_DB_SCHEMA')
        result=con.execute('PRAGMA quick_check').fetchone()[0]
        candidate=con.execute('SELECT version, status, sha256 FROM upstream_candidates ORDER BY version').fetchall()
        counts={t:con.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ['scan_state','media_records','pending_media','archive_records','runs']}
        group_rule_count=con.execute('SELECT count(*) FROM group_rules WHERE deleted=0').fetchone()[0] if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='group_rules'").fetchone() else 0
    settings=load(root/'data/settings.json'); groups=load(root/'data/groups.json')
    if settings.get('schema_version')!=1 or groups.get('schema_version')!=1: raise Blocked('UNSUPPORTED_CONFIG_SCHEMA')
    return {'schema':schema,'db_check':result,'group_count':len(groups['groups']),'stored_rule_count':group_rule_count,'candidates':[{'version':v,'status':s if (root/'runtime/upstream'/f'{PACKAGE.replace(chr(45),chr(95))}-{v}-py3-none-any.whl').is_file() and sha(root/'runtime/upstream'/f'{PACKAGE.replace(chr(45),chr(95))}-{v}-py3-none-any.whl')==h else 'MISSING_OR_HASH_MISMATCH'} for v,s,h in candidate], 'counts':counts,'active_upstream':None,'collection_enabled':False,'gate':'S0_MEDIA_NOT_VERIFIED'}

def validate_url(url,host):
    p=urllib.parse.urlparse(url)
    if p.scheme!='https' or p.hostname!=host or p.port not in (None,443) or p.username or p.password: raise Blocked('UNTRUSTED_DOWNLOAD_URL')

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): raise Blocked('UNEXPECTED_REDIRECT')

def download_locked(dest, entry):
    opener=urllib.request.build_opener(NoRedirect())
    url='https://pypi.org/pypi/'+PACKAGE+'/'+entry['version']+'/json'
    with opener.open(url,timeout=30) as r: meta=json.loads(r.read(2_000_001))
    item=next((i for i in meta['urls'] if i['filename']==entry['filename']),None)
    if not item or item['digests']['sha256']!=entry['sha256']: raise Blocked('PYPI_LOCK_MISMATCH')
    validate_url(item['url'],'files.pythonhosted.org')
    with opener.open(item['url'],timeout=60) as r, dest.open('wb') as f:
        total=0
        while chunk:=r.read(65536):
            total+=len(chunk)
            if total>20_000_000: raise Blocked('WHEEL_TOO_LARGE')
            f.write(chunk)

def stage(root, source=None, fetch=False, entry=None):
    root=check_root(root); entry=entry or LOCK['candidate']
    if bool(source)==bool(fetch): raise Blocked('CHOOSE_LOCAL_OR_DOWNLOAD')
    target=root/'runtime/upstream'/entry['filename']
    fd,tmp=tempfile.mkstemp(prefix='.candidate-',suffix='.tmp',dir=target.parent);os.close(fd);tmp=pathlib.Path(tmp)
    try:
        if fetch: download_locked(tmp,entry)
        else: shutil.copyfile(source,tmp)
        if sha(tmp)!=entry['sha256']: raise Blocked('WHEEL_HASH_MISMATCH')
        # Hash checked before replacing. No wheel import, installation or execution.
        os.replace(tmp,target)
        with database(root) as con,con:
            con.execute('INSERT INTO upstream_candidates(version,sha256,status) VALUES(?,?,?) ON CONFLICT(version) DO UPDATE SET sha256=excluded.sha256,status=excluded.status',(entry['version'],entry['sha256'],'HASH_VERIFIED_NOT_ACTIVATED'))
        return {'version':entry['version'],'sha256':entry['sha256'],'status':'HASH_VERIFIED_NOT_ACTIVATED'}
    finally: tmp.unlink(missing_ok=True)

def audit_report(path):
    p=load(path)
    if p.get('anchor')!=ANCHOR or p.get('batch')!='S0-B2': raise Blocked('REPORT_ANCHOR_MISMATCH')
    s=p['static']; old,new=(s['versions'][v] for v in ('1.2.0.3','1.3.0.1')); a,b=old['files'],new['files']; r=p['runtime']; sample=r['sample']
    expected={'WeChatDB.get_messages','WeChatDB.get_new_messages','WeChatDB.get_message_row','MediaDownloader.image_status','MediaDownloader.download_image','MediaDownloader.download_video','MediaDownloader.download_file','WeChatDB.get_sessions'}
    passed=sum(r['api'].get(n,{}).get('required_parameters_present') is True for n in expected)
    return {'report_sha256':sha(path),'static_status':s['static_status'],'old_python_files':len(a),'new_python_files':len(b),'added':len(b.keys()-a.keys()),'removed':len(a.keys()-b.keys()),'changed':sum(a[k]!=b[k] for k in a.keys()&b.keys()),'parse_error_count':len(old['parse_errors'])+len(new['parse_errors']),'runtime_version':r['version'],'api_pass':passed,'api_expected':len(expected),'sample':{k:sample.get(k) for k in ('account_info_nonempty','sessions_count','group_count_in_sample','session_identity_fields','repeat_first_page_equal','cross_page_overlap_count','sender_field_count','incremental_after_watermark')},'page_counts':[sample['page1']['count'],sample['page2']['count']],'incremental_count':sample['incremental']['count'],'reported_gate':p['final_gate'],'media_gate':'NOT_VERIFIED'}

def main(argv=None):
    ap=argparse.ArgumentParser(description='WMF S1 foundation (not a collector)');ap.add_argument('--root',type=pathlib.Path,default=pathlib.Path(DEFAULT_ROOT) if os.name=='nt' else None)
    sub=ap.add_subparsers(dest='cmd',required=True)
    for c in ['init','status','collect','environment','update','open','groups']: sub.add_parser(c)
    a=sub.add_parser('audit-report');a.add_argument('path',type=pathlib.Path)
    a=sub.add_parser('stage');g=a.add_mutually_exclusive_group(required=True);g.add_argument('--wheel',type=pathlib.Path);g.add_argument('--download',action='store_true')
    args=ap.parse_args(argv); result={'anchor':ANCHOR,'version':VERSION,'command':args.cmd};code=0
    try:
        if args.cmd=='audit-report': result.update(status='EVIDENCE_SUMMARIZED',data=audit_report(args.path))
        elif args.cmd=='environment':
            try:
                import PIL
                from PIL import Image
                Image.new('RGB',(1,1));pillow=PIL.__version__
            except Exception:pillow=None
            result.update(status='CHECKED',data={'system':platform.system(),'os_version':platform.version(),'ffmpeg_version':tool_version('ffmpeg'),'ffprobe_version':tool_version('ffprobe'),'python':platform.python_version(),'bits':struct.calcsize('P')*8,'python_target_match':sys.version_info[:2]==(3,12) and struct.calcsize('P')==8,'sqlite':sqlite3.sqlite_version,'pillow':pillow,'ffmpeg':bool(shutil.which('ffmpeg')),'ffprobe':bool(shutil.which('ffprobe')),'wechat_version':detect_wechat_version(),'windows_acceptance':False})
        else:
            if args.root is None: raise Blocked('ROOT_REQUIRED_OUTSIDE_WINDOWS')
            if args.cmd=='init': result.update(status='INITIALIZED',data=status(initialize(args.root)))
            elif args.cmd=='status': result.update(status='CHECKED',data=status(args.root))
            elif args.cmd=='stage': result.update(stage(args.root,args.wheel,args.download))
            elif args.cmd=='collect': raise Blocked('S0_MEDIA_GATE_NOT_PASSED')
            else: raise Blocked('UI_AND_BUSINESS_COMMAND_NOT_IMPLEMENTED')
    except Blocked as e: result.update(status='BLOCKED',reason=str(e));code=2
    except Exception as e: result.update(status='ERROR',error_type=type(e).__name__);code=1
    print(json.dumps(result,ensure_ascii=True,indent=2));return code
if __name__=='__main__': sys.exit(main())
