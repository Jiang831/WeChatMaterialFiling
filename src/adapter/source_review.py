"""Export only hash-verified official distribution's Python source, never account data."""
import argparse, json, pathlib, zipfile, hashlib, sys, tempfile, os
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import foundation as f

def export(wheel,output,entry=None):
    entry=entry or f.LOCK['candidate']
    if f.sha(wheel)!=entry['sha256']: raise f.Blocked('WHEEL_HASH_MISMATCH')
    files={}; total=0
    with zipfile.ZipFile(wheel) as z:
        for info in z.infolist():
            n=info.filename
            if not (n.startswith('wechatauto/') and n.endswith('.py')): continue
            p=pathlib.PurePosixPath(n)
            if '..' in p.parts or '\\' in n or n in files or info.file_size>3_000_000: raise f.Blocked('UNSAFE_SOURCE_ENTRY')
            total+=info.file_size
            if total>12_000_000: raise f.Blocked('SOURCE_LIMIT_EXCEEDED')
            files[n]=z.read(info)
    if not {'wechatauto/db.py','wechatauto/media.py'}<=files.keys(): raise f.Blocked('SOURCE_MISSING')
    manifest={'anchor':f.ANCHOR,'upstream':entry['version'],'wheel_sha256':entry['sha256'],'files':{n:hashlib.sha256(b).hexdigest() for n,b in sorted(files.items())},'semantic_verified':False}
    output=pathlib.Path(output);output.parent.mkdir(parents=True,exist_ok=True)
    fd,tmp=tempfile.mkstemp(dir=output.parent,suffix='.tmp');os.close(fd)
    try:
        with zipfile.ZipFile(tmp,'w',zipfile.ZIP_DEFLATED) as z:
            z.writestr('manifest.json',json.dumps(manifest,indent=2));
            for n,b in sorted(files.items()): z.writestr(n,b)
        os.replace(tmp,output)
    finally: pathlib.Path(tmp).unlink(missing_ok=True)
    return {'status':'SOURCE_EXPORTED','python_files':len(files),'output_sha256':f.sha(output),'semantic_verified':False}

def main():
    a=argparse.ArgumentParser();a.add_argument('wheel',type=pathlib.Path);a.add_argument('--output',type=pathlib.Path,default=pathlib.Path('WMF_S2_Official_Source.zip'));p=a.parse_args()
    try: print(json.dumps(export(p.wheel,p.output),indent=2));return 0
    except f.Blocked as e: print(json.dumps({'status':'BLOCKED','reason':str(e)}));return 2
    except Exception as e: print(json.dumps({'status':'ERROR','error_type':type(e).__name__}));return 1
if __name__=='__main__': sys.exit(main())
