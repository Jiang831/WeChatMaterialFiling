"""DEV4 preflight: private desktop/test dependency; never mutate upstream candidate."""
import argparse, os, platform, shutil, subprocess, sys, tempfile
from pathlib import Path

PROJECT=Path(__file__).resolve().parents[1]
PRIVATE=PROJECT/'.r4-product'/'python-deps'
LOCK=PROJECT/'config'/'desktop-dependencies-win312.txt'

def pillow_ok(private=PRIVATE):
    # Use the same private path as ProductUI, excluding user and global site-packages.
    expected=next(line.split()[0].split('==')[1] for line in LOCK.read_text(encoding='utf-8').splitlines()
                  if line.startswith('Pillow=='))
    env=os.environ.copy();env['PYTHONPATH']=str(private);env['PYTHONUTF8']='1'
    p=subprocess.run([sys.executable,'-P','-S','-B','-c',
                      'from PIL import Image; import PIL,sys; Image.new("RGB", (1,1)); '
                      'print("Pillow", PIL.__version__, "required", sys.argv[1]); '
                      'sys.exit(0 if PIL.__version__ == sys.argv[1] else 2)',expected],env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    return p.returncode==0

def install():
    if pillow_ok():return 0
    if os.name!='nt' or sys.version_info[:2]!=(3,12) or platform.machine().lower() not in ('amd64','x86_64'):
        print('Private install requires CPython 3.12 Windows x64.');return 1
    # Never overwrite an existing partial or user-modified private directory.
    if PRIVATE.exists():
        print('Private dependency directory is invalid; rename it and retry:',PRIVATE);return 1
    PRIVATE.parent.mkdir(parents=True,exist_ok=True)
    stage=Path(tempfile.mkdtemp(prefix='python-deps-',dir=PRIVATE.parent))
    try:
        env={k:v for k,v in os.environ.items() if not k.upper().startswith(('PIP_','PYTHON'))}
        env['PIP_CONFIG_FILE']=os.devnull
        p=subprocess.run([sys.executable,'-m','pip','--isolated','install','--index-url','https://pypi.org/simple','--only-binary=:all:','--no-deps','--require-hashes','--target',str(stage),'-r',str(LOCK)],env=env,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if p.returncode or not pillow_ok(stage):return 1
        stage.rename(PRIVATE);return 0
    finally:
        if stage.exists():shutil.rmtree(stage)

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['check','install','video']);a=parser.parse_args()
    if a.action=='video':
        for name in ('ffmpeg','ffprobe'): print(name,shutil.which(name) or 'NOT_FOUND')
        return 0 if all(shutil.which(n) for n in ('ffmpeg','ffprobe')) else 2
    return install() if a.action=='install' else (0 if pillow_ok() else 1)
if __name__=='__main__':sys.exit(main())
