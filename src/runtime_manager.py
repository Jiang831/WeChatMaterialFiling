"""S1-R02: explicit, isolated integration environments. Never enables collection."""
import argparse, ast, contextlib, email, hashlib, json, os, pathlib, platform, re, shutil, sqlite3, struct, subprocess, sys, venv, zipfile
import foundation as f

REQ = {
 'WeChatDB.get_messages': ('user','limit','offset'),
 'WeChatDB.get_new_messages': ('user','since_seq','limit'),
 'WeChatDB.get_message_row': ('user','local_id','shard'),
 'WeChatDB.get_message_rows_for_media': ('user','local_id'),
 'WeChatDB.sender_username': ('shard','sender_id'),
 'WeChatDB.get_sessions': ('limit',),
 'MediaDownloader.image_status': ('user','local_id','verify','shard'),
 'MediaDownloader.download_image': ('user','local_id','tier','shard'),
 'MediaDownloader.download_video': ('user','local_id','shard'),
 'MediaDownloader.download_file': ('user','local_id','shard'),
}
HEX = re.compile(r'[0-9a-f]{64}\Z')
NAME = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\Z')
VER = re.compile(r'[A-Za-z0-9][A-Za-z0-9.+!_-]{0,79}\Z')
WHEEL = re.compile(r'[A-Za-z0-9_.+!()-]+\.whl\Z')
def canon(s): return re.sub(r'[-_.]+','-',s).lower()
def digest(obj): return hashlib.sha256(json.dumps(obj,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def target(): return {'system':platform.system(),'machine':platform.machine(),'python':platform.python_version(),'bits':struct.calcsize('P')*8}
def require_windows():
    if os.name!='nt' or sys.version_info[:2]!=(3,12) or struct.calcsize('P')!=8 or platform.machine().lower() not in ('amd64','x86_64'):
        raise f.Blocked('WINDOWS_PYTHON_312_X64_REQUIRED')
def base(root):
    root=f.check_root(root); p=root/'runtime/integration'; p.mkdir(exist_ok=True); return p
@contextlib.contextmanager
def mutex(root):
    p=base(root); c=sqlite3.connect(p/'manager.db',timeout=1)
    try:
        c.execute('BEGIN IMMEDIATE'); yield p; c.commit()
    except sqlite3.OperationalError as e:
        c.rollback()
        if 'locked' in str(e).lower(): raise f.Blocked('RUNTIME_MANAGER_BUSY') from None
        raise
    finally: c.close()
def safe_env():
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(('PIP_','PYTHON'))}
    env['PIP_CONFIG_FILE']=os.devnull; env['PYTHONNOUSERSITE']='1'; return env

def run(args, timeout=300, cwd=None, log_path=None):
    try:
        p=subprocess.run([str(a) for a in args],env=safe_env(),cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    except subprocess.TimeoutExpired as e:
        if log_path:
            log_path.write_bytes(b'TIMEOUT\n'+(e.stdout or b'')+b'\n--- STDERR ---\n'+(e.stderr or b''))
            print('Local pip log:',log_path,flush=True)
        raise f.Blocked('SUBPROCESS_TIMEOUT') from None
    if log_path:
        log_path.write_bytes(('Exit code: %s\n'%p.returncode).encode()+p.stdout+b'\n--- STDERR ---\n'+p.stderr)
        if p.returncode: print('Local pip log:',log_path,flush=True)
    if p.returncode: raise f.Blocked('SUBPROCESS_FAILED_'+str(p.returncode))
    return p.stdout.decode('utf-8',errors='strict')
def wheel_info(path):
    if not path.is_file() or path.is_symlink() or not WHEEL.fullmatch(path.name): raise f.Blocked('INVALID_WHEEL_FILENAME')
    with zipfile.ZipFile(path) as z:
        matches=[n for n in z.namelist() if n.endswith('.dist-info/METADATA') and n.count('/')==1]
        if len(matches)!=1 or z.getinfo(matches[0]).file_size>2_000_000: raise f.Blocked('INVALID_WHEEL_METADATA')
        m=email.message_from_bytes(z.read(matches[0]))
    if any('@' in req for req in m.get_all('Requires-Dist', [])):
        raise f.Blocked('DIRECT_URL_DEPENDENCY_NOT_ALLOWED')
    name=canon(m.get('Name','')); version=m.get('Version','')
    if not NAME.fullmatch(name) or not VER.fullmatch(version): raise f.Blocked('INVALID_PACKAGE_METADATA')
    return {'name':name,'version':version,'filename':path.name,'sha256':f.sha(path)}
def lock_wheels(folder, entry=None, platform_target=None):
    entry=entry or f.LOCK['candidate']; files=sorted(folder.iterdir())
    if not files: raise f.Blocked('EMPTY_WHEELHOUSE')
    items=[wheel_info(p) for p in files]; names=[i['name'] for i in items]
    if len(names)!=len(set(names)) or 'pip' in names: raise f.Blocked('DUPLICATE_OR_BOOTSTRAP_PACKAGE')
    top=next((i for i in items if i['name']==f.PACKAGE),None)
    if not top or any(top[k]!=entry[k] for k in ('version','filename','sha256')): raise f.Blocked('TOP_LEVEL_LOCK_MISMATCH')
    return {'schema_version':1,'anchor':f.ANCHOR,'target':platform_target or target(),'upstream':entry['version'],'wheels':sorted(items,key=lambda i:i['name'])}
def validate_lock(lock,folder,entry=None,platform_target=None):
    actual=lock_wheels(folder,entry,platform_target)
    if actual!=lock: raise f.Blocked('DEPENDENCY_LOCK_MISMATCH')
    return digest(lock)
def resolve(root, refresh=False, allow_source_build=False):
    require_windows(); root=f.initialize(root)
    with mutex(root) as p:
        folder=p/'resolve-staging'; folder.mkdir(exist_ok=True)
        lp=p/'dependency-lock.json'
        if lp.exists() and not refresh:
            lock=f.load(lp); validate_lock(lock,p/'wheelhouses'/digest(lock)); return {'lock_sha256':digest(lock),'wheel_count':len(lock['wheels']),'status':'LOCK_ALREADY_PRESENT'}
        if any(folder.iterdir()): raise f.Blocked('INCOMPLETE_WHEELHOUSE_USE_NEW_EMPTY_TEST_ROOT_OR_REVIEW_CACHE')
        try:
            upstream=root/'runtime/upstream'/f.LOCK['candidate']['filename']
            if not upstream.exists(): f.stage(root,fetch=True)
            elif f.sha(upstream)!=f.LOCK['candidate']['sha256']: raise f.Blocked('WHEEL_HASH_MISMATCH')
            log=root/'logs/WMF_dependency_prepare_local.log'
            if allow_source_build:
                # Explicitly approved test-only build. PEP 517 may download and execute
                # build dependencies; only resulting wheels are hash-locked below.
                build=p/'resolve-build'
                if build.exists(): raise f.Blocked('BUILD_WORKDIR_EXISTS_REVIEW_BEFORE_RETRY')
                build.mkdir()
                try:
                    venv.EnvBuilder(with_pip=True,system_site_packages=False).create(build/'venv')
                    run([python_at(build),'-I','-m','pip','--disable-pip-version-check','--no-input','wheel','--prefer-binary','--index-url','https://pypi.org/simple','--wheel-dir',folder,upstream],timeout=1200,cwd=build,log_path=log)
                finally: shutil.rmtree(build,ignore_errors=True)
            else:
                # Original strict policy remains available.
                run([sys.executable,'-I','-m','pip','--disable-pip-version-check','--no-input','download','--only-binary=:all:','--index-url','https://pypi.org/simple','--dest',folder,upstream],timeout=1200,cwd=p,log_path=log)
            lock=lock_wheels(folder)
        except BaseException:
            shutil.rmtree(folder,ignore_errors=True); raise
        key=digest(lock); dest=p/'wheelhouses'/key; dest.parent.mkdir(exist_ok=True)
        if dest.exists():
            validate_lock(lock,dest); shutil.rmtree(folder)
        else: os.replace(folder,dest)
        f.atomic_json(lp,lock)
        return {'status':'DEPENDENCIES_CAPTURED_NOT_REVIEWED','lock_sha256':digest(lock),'wheel_count':len(lock['wheels'])}
# Personal Windows integration channel. Only these two complete wheel sets
# were compared together. Candidate failed image verification. The original distribution baseline stays immutable.
BASE_ID='f6185a473668a530dd4860f840fbeb11cebbd3dd17e9d41629cfab1ae63c3eb3'
UPDATE_ID='467c1d910a0b982f58c6c0b5b76bc030a93bcfec4003011b882a8c7535c12222'
UPDATE=dict(version='1.3.0.9',filename='wechatauto_replica-1.3.0.9-py3-none-any.whl',
            sha256='2fd91f65ed1b9dd2b32bbcc04a41914ca8f4ee9a50517a487d64d80e4a7ca3c1')

# Regression on two original-tier images and two ordinary images.
# Only a new, explicitly reviewed lock may be promoted through the update UI.
def review_catalog():
    """Only trust local project review records, never version information from PyPI."""
    entries={}
    for record in f.LOCK.get('reviewed_updates',[]):
        v=record['version']
        key=record['lock_sha256']
        if (not re.fullmatch(r'[0-9]{1,6}(?:[.][0-9]{1,6}){3}',v)
            or v in (UPDATE['version'],f.LOCK['candidate']['version'])
            or record.get('media_review')!='PASS' or key in (BASE_ID,UPDATE_ID)
            or any(not HEX.fullmatch(record[x]) for x in ('sha256','lock_sha256','db_sha256','media_sha256'))
            or key in entries or any(e['version']==v for e in entries.values())):
            raise f.Blocked('INVALID_UPDATE_REVIEW')
        entries[key]=dict(record,filename='wechatauto_replica-'+v+'-py3-none-any.whl')
    return entries

def release_for(key):
    if key==UPDATE_ID:return UPDATE
    return review_catalog().get(key)

def next_review(key):
    catalog=review_catalog()
    if key==BASE_ID:current=f.LOCK['candidate']['version']
    elif key in catalog:current=catalog[key]['version']
    else:return None
    def number(v):return tuple(map(int,v.split('.')))
    return max((k for k,r in catalog.items() if number(r['version'])>number(current)),
               key=lambda k:number(catalog[k]['version']),default=None)

def promote(root,p,expected=None):
    target=next_review(pointer(p)['active'])
    if not target or expected!=target:raise f.Blocked('UPDATE_MEDIA_REVIEW_FAILED')
    return select(p,prepare_update(root,p,target))

def reviewed_version(version):
    return (version==f.LOCK['candidate']['version'] or
            (release_for(pathlib.Path(sys.prefix).parent.name) or {}).get('version')==version)

def prepare_update(root,p,target_id):
    key=pointer(p)['active']
    if not target_id or next_review(key)!=target_id:raise f.Blocked('UNREVIEWED_DEPENDENCIES')
    ready(p,key)
    review=review_catalog()[target_id]
    entry={k:review[k] for k in ('version','sha256','filename')}
    lock=f.load(candidate_path(p,key)/'dependency-lock.json')
    lock['upstream']=entry['version']
    for wheel in lock['wheels']:
        if wheel['name']==f.PACKAGE:wheel.update(entry)
    if digest(lock)!=target_id:raise f.Blocked('UNREVIEWED_DEPENDENCIES')
    dest=p/'wheelhouses'/target_id
    if not dest.exists():
        import tempfile
        with tempfile.TemporaryDirectory(dir=dest.parent) as temp:
            staging=pathlib.Path(temp)/'wheels'
            staging.mkdir()
            for wheel in lock['wheels']:
                target=staging/wheel['filename']
                if wheel['name']==f.PACKAGE:f.download_locked(target,entry)
                else:shutil.copyfile(p/'wheelhouses'/key/wheel['filename'],target)
            validate_lock(lock,staging,entry)
            staging.rename(dest)
    validate_lock(lock,dest,entry)
    install_locked(root,p,lock,dest,target_id)
    ready(p,target_id)
    return target_id

def provider_api():
    """Only reviewed adapters are callable. Never import a module named by a user setting."""
    import importlib.metadata
    if f.PROVIDER['adapter']!='wechat-v1' or f.PACKAGE!='wechatauto-replica':
        raise f.Blocked('UNREVIEWED_ADAPTER')
    version=importlib.metadata.version(f.PACKAGE)
    if not reviewed_version(version):
        raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    from wechatauto import db,media
    from wechatauto.param import WxParam
    WxParam.ENABLE_FILE_LOGGER=False
    source=pathlib.Path(db.__file__)
    review=review_catalog().get(pathlib.Path(sys.prefix).parent.name)
    if review:
        if (version!=review['version'] or f.sha(source)!=review['db_sha256']
            or f.sha(pathlib.Path(media.__file__))!=review['media_sha256']):
            raise f.Blocked('UPSTREAM_SOURCE_MISMATCH')
    elif version==UPDATE['version']:
        if (f.sha(source)!='cb7a0ed80b4e6652fa2759a44b828aa2abfa4c7bcd4dbdfe011342425b281b8c'
            or f.sha(pathlib.Path(media.__file__))!='33b84836742f3b1d1fed84739ad103c4870626e551275ce839063baddf15cc31'):
            raise f.Blocked('UPSTREAM_SOURCE_MISMATCH')
    elif (f.sha(source)!='481b70e55eb0f0515a15e9cebd8a75a45087bce37685909f0a7a1e254fc6ed52'
        or f.sha(pathlib.Path(media.__file__))!='650fc09b38e89b187d87e9fb068a17e3ea6b27a2efbed2c3f9aae57e1d347862'):
        raise f.Blocked('UPSTREAM_SOURCE_MISMATCH')
    return db.WeChatDB,db.list_accounts,media.MediaDownloader,source


def installed_version(p,key):
    """Read metadata only. Do not run the selected interpreter or access WeChat."""
    if not key:return None
    import importlib.metadata
    folder=candidate_path(p,key)
    if not python_at(folder).is_file():return None
    site=folder/'venv'/'Lib'/'site-packages'
    versions=[d.version for d in importlib.metadata.distributions(path=[str(site)])
              if canon(d.metadata.get('Name',''))==f.PACKAGE]
    return versions[0] if len(versions)==1 and versions[0] and VER.fullmatch(versions[0]) else None

def python_at(folder): return folder/'venv'/('Scripts/python.exe' if os.name=='nt' else 'bin/python')
HEALTH = '''import importlib.metadata as m, inspect, json, sys
from wechatauto.db import WeChatDB
from wechatauto.media import MediaDownloader
req=json.loads(sys.argv[1]); cls={'WeChatDB':WeChatDB,'MediaDownloader':MediaDownloader}
checks={}
for name,params in req.items():
 c,a=name.split('.'); fn=getattr(cls[c],a,None)
 checks[name]=bool(fn and set(params)<=set(inspect.signature(fn).parameters))
print(json.dumps({'version':m.version('wechatauto-replica'),'checks':checks,'inventory':{d.metadata['Name']:d.version for d in m.distributions()}}))
'''
def health(folder,lock):
    py=python_at(folder)
    if not py.is_file(): raise f.Blocked('ENVIRONMENT_MISSING')
    run([py,'-I','-m','pip','--disable-pip-version-check','check'],cwd=folder)
    # No WeChatDB instance, account enumeration or media access.
    data=json.loads(run([py,'-I','-c',HEALTH,json.dumps(REQ)],cwd=folder))
    if data['version']!=lock['upstream'] or set(data['checks'])!=set(REQ) or not all(data['checks'].values()): raise f.Blocked('API_HEALTH_FAILED')
    inventory={canon(k):v for k,v in data['inventory'].items() if canon(k)!='pip'}
    if inventory!={i['name']:i['version'] for i in lock['wheels']}: raise f.Blocked('INSTALLED_INVENTORY_MISMATCH')
    return {'version':data['version'],'checks':data['checks'],'inventory_count':len(inventory)}
def candidate_path(p, key):
    if not isinstance(key,str) or not HEX.fullmatch(key): raise f.Blocked('INVALID_CANDIDATE_ID')
    folder=p/'environments'/key
    if folder.is_symlink(): raise f.Blocked('INVALID_CANDIDATE_PATH')
    return folder
def ready(p,key,check=health):
    folder=candidate_path(p,key); m=folder/'ready.json'; lp=folder/'dependency-lock.json'
    if not m.is_file() or not lp.is_file(): raise f.Blocked('CANDIDATE_NOT_READY')
    lock=f.load(lp)
    if digest(lock)!=key or f.load(m)!={'id':key,'gate':'INTEGRATION_ONLY'}: raise f.Blocked('CANDIDATE_METADATA_MISMATCH')
    validate_lock(lock,p/'wheelhouses'/key,release_for(key))
    review=review_catalog().get(key)
    if review:
        package=folder/'venv/Lib/site-packages/wechatauto'
        if any(f.sha(package/(name+'.py'))!=review[name+'_sha256'] for name in ('db','media')):
            raise f.Blocked('UPSTREAM_SOURCE_MISMATCH')
    return check(folder,lock)
def install(root, approved):
    require_windows(); root=f.check_root(root)
    with mutex(root) as p:
        lock=f.load(p/'dependency-lock.json'); folder=p/'wheelhouses'/digest(lock); key=validate_lock(lock,folder)
        if approved!=key: raise f.Blocked('EXPLICIT_LOCK_DIGEST_REQUIRED')
        return install_locked(root,p,lock,folder,key)

def install_locked(root,p,lock,folder,key):
    env=candidate_path(p,key)
    if env.exists(): return {'status':'EXISTING_CANDIDATE_CHECKED','id':key,'health':ready(p,key)}
    env.mkdir(parents=True)
    try:
        f.atomic_json(env/'dependency-lock.json',lock)
        venv.EnvBuilder(with_pip=True,system_site_packages=False).create(env/'venv')
        req=env/'requirements.lock.txt'; req.write_text(''.join(f"{i['name']}=={i['version']} --hash=sha256:{i['sha256']}\n" for i in lock['wheels']),encoding='utf-8')
        run([python_at(env),'-I','-m','pip','--disable-pip-version-check','--no-input','install','--no-index','--find-links',folder,'--only-binary=:all:','--require-hashes','-r',req],timeout=1200,cwd=env,log_path=root/'logs/WMF_dependency_install_local.log')
        h=health(env,lock); f.atomic_json(env/'health.json',h); f.atomic_json(env/'ready.json',{'id':key,'gate':'INTEGRATION_ONLY'})
        return {'status':'INTEGRATION_CANDIDATE_READY','id':key,'health':h}
    except BaseException:
        # Only delete a directory created by this invocation; never an earlier candidate.
        shutil.rmtree(env,ignore_errors=True); raise

def pointer(p):
    file=p/'selection.json'; val=f.load(file) if file.exists() else {'active':None,'previous':None}
    if set(val)!={'active','previous'} or any(v is not None and (not isinstance(v,str) or not HEX.fullmatch(v)) for v in val.values()): raise f.Blocked('INVALID_SELECTION')
    return val
def select(p,key=None,rollback=False,check=ready):
    old=pointer(p); new=old['previous'] if rollback else key
    if new is None: raise f.Blocked('NO_ROLLBACK_CANDIDATE')
    if new==UPDATE_ID:raise f.Blocked('UPDATE_MEDIA_REVIEW_FAILED')
    h=check(p,new) # must succeed before writing pointer
    if new!=old['active']: f.atomic_json(p/'selection.json',{'active':new,'previous':old['active']})
    return {'status':'INTEGRATION_ONLY','selection':pointer(p),'health':h,'collection_enabled':False}
def static_signatures(wheel):
    if f.sha(wheel)!=f.LOCK['candidate']['sha256']: raise f.Blocked('WHEEL_HASH_MISMATCH')
    with zipfile.ZipFile(wheel) as z:
        result={}
        for mod,cls in [('db','WeChatDB'),('media','MediaDownloader')]:
            tree=ast.parse(z.read('wechatauto/'+mod+'.py'))
            c=next(x for x in tree.body if isinstance(x,ast.ClassDef) and x.name==cls)
            for fn in c.body:
                name=cls+'.'+getattr(fn,'name','')
                if name in REQ and isinstance(fn,(ast.FunctionDef,ast.AsyncFunctionDef)):
                    args={a.arg for a in fn.args.args+fn.args.posonlyargs+fn.args.kwonlyargs};result[name]=set(REQ[name])<=args
    return {'checks':result,'complete':set(result)==set(REQ) and all(result.values()),'semantic_verified':False}
def main(argv=None):
    ap=argparse.ArgumentParser();ap.add_argument('--root',type=pathlib.Path,default=pathlib.Path(f.DEFAULT_ROOT));sub=ap.add_subparsers(dest='cmd',required=True)
    for cmd in ('status','rollback','static','evidence'): sub.add_parser(cmd)
    sub.add_parser('update-reviewed').add_argument('expected')
    s=sub.add_parser('resolve');s.add_argument('--refresh',action='store_true')
    s=sub.add_parser('install');s.add_argument('--approve-lock',required=True)
    s=sub.add_parser('select');s.add_argument('id')
    args=ap.parse_args(argv); result={'anchor':f.ANCHOR,'version':f.VERSION,'collection_enabled':False};rc=0
    try:
        if args.cmd=='resolve': result.update(resolve(args.root,args.refresh))
        elif args.cmd=='install': result.update(install(args.root,args.approve_lock))
        else:
            with mutex(args.root) as p:
                if args.cmd=='status':
                    lp=p/'dependency-lock.json';lock=f.load(lp) if lp.exists() else None
                    key=validate_lock(lock,p/'wheelhouses'/digest(lock)) if lock else None
                    selected=pointer(p)
                    target_id=next_review(selected['active'])
                    result.update(status='CHECKED',selection=selected,installed_version=installed_version(p,selected['active']),previous_version=installed_version(p,selected['previous']),reviewed_version=(release_for(target_id) or {}).get('version'),update_id=target_id,update_allowed=bool(target_id),active_reviewed=selected['active'] in review_catalog(),lock_sha256=key,wheel_count=len(lock['wheels']) if lock else 0)
                elif args.cmd=='update-reviewed':
                    result.update(promote(args.root,p,args.expected))
                elif args.cmd=='evidence':
                    lp=p/'dependency-lock.json'; lock=f.load(lp) if lp.exists() else None
                    if lock: validate_lock(lock,p/'wheelhouses'/digest(lock))
                    selected=pointer(p); wheel=args.root/'runtime/upstream'/f.LOCK['candidate']['filename']
                    result.update(status='EVIDENCE_COLLECTED',dependency_lock=lock,selection=selected,static=static_signatures(wheel) if wheel.exists() else None,media_gate='NOT_VERIFIED',production_gate='BLOCKED')
                    if selected['active']:
                        result['integration_health']=ready(p,selected['active'])
                    f.atomic_json(args.root/'logs/WMF_S1_R02_Report.json',result)
                elif args.cmd=='static': result.update(status='STATIC_SIGNATURES',**static_signatures(args.root/'runtime/upstream'/f.LOCK['candidate']['filename']))
                else: result.update(select(p,getattr(args,'id',None),args.cmd=='rollback'))
    except f.Blocked as e: result.update(status='BLOCKED',reason=str(e));rc=2
    except Exception as e: result.update(status='ERROR',error_type=type(e).__name__);rc=1
    print(json.dumps(result,ensure_ascii=True,indent=2));return rc
if __name__=='__main__': sys.exit(main())
