"""Explicit opt-in filesystem capability probe using disposable synthetic files only."""
from pathlib import Path
import os,tempfile,hashlib

def probe(parent):
    parent=Path(parent)
    if not parent.is_absolute() or not parent.is_dir(): return {'status':'INVALID_DIRECTORY'}
    result={'status':'BLOCKED','write_flush':False,'hash_readback':False,'hardlink_no_clobber':False,'cleanup':False}
    try:
        with tempfile.TemporaryDirectory(prefix='WMF_TEST_',dir=parent) as d:
            folder=Path(d); a=folder/'sample.tmp'; b=folder/'publish.bin'; payload=b'WMF synthetic filesystem test v1\n'
            with a.open('xb') as stream: stream.write(payload);stream.flush();os.fsync(stream.fileno())
            result['write_flush']=True
            result['hash_readback']=hashlib.sha256(a.read_bytes()).digest()==hashlib.sha256(payload).digest()
            try:
                os.link(a,b)
                try: os.link(a,b)
                except FileExistsError: result['hardlink_no_clobber']=b.read_bytes()==payload
            except OSError: pass
        result['cleanup']=True
        result['status']='SUPPORTED_SAMPLE' if all(result[k] for k in ('write_flush','hash_readback','hardlink_no_clobber','cleanup')) else 'PUBLICATION_UNSUPPORTED'
    except OSError as e: result['error_type']=type(e).__name__
    return result
