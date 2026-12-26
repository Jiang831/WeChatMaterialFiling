"""Sample-only alternate video lookup for a selected, authorized message.
Never guesses by size, never searches other accounts, never commits or archives.
"""
import os,re,shutil
from pathlib import Path
import foundation as f
from adapter.core import call,AdapterError,Result

def find_verified_candidate(adapter,m,reference,stage,evidence):
    report={'status':'NOT_AVAILABLE','matched':False,'candidate_count':0};evidence['alternate_video_lookup']=report
    try:
        if m.kind!='video' or m.account!=adapter.account:return None
        raw=call(adapter.db.get_message_row,m.chat,m.local_id,local_type=43,shard=m.shard)
        if not isinstance(raw,dict) or any(raw.get(k)!=getattr(m,k) for k in ('shard','local_id','sort_seq')) or raw.get('local_type')!=43:report['status']='IDENTITY_MISMATCH';return None
        pi=raw.get('packed_info');account_dir=getattr(adapter.db,'account_dir',None)
        if not isinstance(pi,bytes) or len(pi)>1024*1024 or not account_dir:return None
        tokens={v.decode('ascii').lower() for v in re.findall(rb'[0-9a-fA-F]{32}',pi)}
        if not tokens or len(tokens)>64:report['status']='RESOURCE_ID_LIMIT_OR_MISSING';return None
        base=Path(account_dir)/'msg'/'video';root=Path(account_dir).resolve()
        if not base.is_dir() or not base.resolve().is_relative_to(root):return None
        stage=Path(stage).resolve();reference=Path(reference);size=reference.stat().st_size;expected=f.sha(reference)
        names={t+'.mp4' for t in tokens};hits=[]
        def fail(e):raise e
        for n,(directory,dirs,files) in enumerate(os.walk(base,followlinks=False,onerror=fail)):
            if n>=10000:report['status']='SEARCH_LIMIT';return None
            dirs[:]=[x for x in dirs if not (Path(directory)/x).is_symlink() and (Path(directory)/x).resolve().is_relative_to(base.resolve())]
            for name in files:
                if name.lower() not in names:continue
                p=Path(directory)/name
                if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(base.resolve()):continue
                hits.append(p)
                if len(hits)>128:report['status']='CANDIDATE_LIMIT';return None
        report['candidate_count']=len(hits);report['candidate_sizes_bytes']=sorted({p.stat().st_size for p in hits})
        for p in hits:
            if p.stat().st_size!=size or f.sha(p)!=expected:continue
            with p.open('rb') as stream:header=stream.read(12)
            if header[4:8]!=b'ftyp':continue
            dest=stage/'alternate-verified.mp4'
            with p.open('rb') as source,dest.open('xb') as output:shutil.copyfileobj(source,output)
            if f.sha(dest)!=expected:dest.unlink();report['status']='COPY_CHANGED';return None
            report.update(status='REFERENCE_MATCH',matched=True)
            return Result('wechat_copy_verified','wechat_copy_verified',str(dest),expected,size)
        report['status']='NO_EXACT_REFERENCE_MATCH'
    except (OSError,AdapterError,ValueError,TypeError):report['status']='LOOKUP_FAILED'
    return None
