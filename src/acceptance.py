"""Single interactive preparation + sample validation entry. No production activation."""
import sys, subprocess
from pathlib import Path
import foundation as f
import runtime_manager as rm

def main():
    root=Path(f.DEFAULT_ROOT)
    try:
        rm.require_windows(); root=f.initialize(root)
        with rm.mutex(root) as p: key=rm.pointer(p)['active']
        if not key:
            print('An isolated candidate environment is required. Existing RC6 is not modified.')
            print('Some required packages (e.g. PyAutoGUI) are source-only on PyPI.')
            print('BUILD permits third-party source/build dependency code to execute in a separate test build environment.')
            print('Build inputs are not fully hash-locked; resulting wheels are locked before test installation. No production activation.')
            mode=input('Type BUILD for isolated source builds, PREPARE for wheel-only download, or Enter to cancel: ').strip()
            if mode not in ('BUILD','PREPARE'): raise f.Blocked('USER_CANCELLED')
            print('Preparing dependencies. Please keep this window open.',flush=True)
            result=rm.resolve(root,allow_source_build=(mode=='BUILD')); key=result['lock_sha256']
            print('Dependency lock:',root/'runtime/integration/dependency-lock.json')
            print('Wheel count:',result['wheel_count'],'; digest:',key)
            print('Review the lock file before approving. Installation executes third-party Python imports.')
            if input('Paste the lock digest to approve installation: ').strip()!=key: raise f.Blocked('USER_CANCELLED')
            rm.install(root,key)
            with rm.mutex(root) as p: rm.select(p,key)
        return subprocess.call([sys.executable,str(Path(__file__).with_name('live_validation.py')),'--root',str(root)],env=rm.safe_env())
    except f.Blocked as e: status={'status':'BLOCKED','reason':str(e)}
    except (Exception,KeyboardInterrupt) as e: status={'status':'ERROR','error_type':type(e).__name__}
    status.update(anchor=f.ANCHOR,version=f.VERSION,production_gate='BLOCKED')
    try: f.atomic_json(f.check_root(root)/'logs/WMF_S2R03_Media_Report.json',status)
    except Exception: pass
    print(status);return 2
if __name__=='__main__':sys.exit(main())
