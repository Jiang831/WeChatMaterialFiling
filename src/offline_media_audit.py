"""A5 offline diagnosis of explicitly selected existing files. No WeChat import.
No output bytes, digests, names or paths in shareable report. Never repairs a file.
"""
import argparse, hashlib, json, os, shutil, struct, subprocess, sys
from pathlib import Path
import foundation as f

BATCH='A5_OFFLINE_MEDIA_DIAGNOSTICS'
SPECS=(('image_reference','发送前 JPG 原件',10963214,'test'),('image_extracted','A4 提取的 JPG',10963214,'work'),('video_reference','发送前 MP4 原件',72742286,'test'),('video_wechat','微信独立另存的 MP4',71248116,'test'),('video_extracted','A4 提取的 MP4',6134457,'work'))

def digest(path):
    with Path(path).open('rb') as stream: return hashlib.file_digest(stream,'sha256').hexdigest()

def image_info(path):
    p=Path(path); size=p.stat().st_size
    with p.open('rb') as stream:
        head=stream.read(3); stream.seek(max(0,size-64)); tail=stream.read(64)
    return {'size_bytes':size,'jpeg_header':head==b'\xff\xd8\xff','jpeg_end_marker_last64':b'\xff\xd9' in tail,'jpeg_end_marker_at_end':tail.endswith(b'\xff\xd9')}

def compare_image(a,b):
    a,b=Path(a),Path(b)
    sa,sb=a.stat().st_size,b.stat().st_size
    result={'reference':image_info(a),'extracted':image_info(b),'sha256_match':digest(a)==digest(b),'same_file':a.samefile(b),'same_length':sa==sb}
    # Positional differences only, no byte values or recovery of data.
    first=last=None; changed=offset=0; differing_blocks=0
    with a.open('rb') as x,b.open('rb') as y:
        while True:
            u=x.read(65536);v=y.read(65536); n=min(len(u),len(v))
            if not n: break
            if u[:n]!=v[:n]:
                differing_blocks+=1
                for i,(c,d) in enumerate(zip(u[:n],v[:n])):
                    if c!=d:
                        if first is None:first=offset+i
                        last=offset+i;changed+=1
            offset+=n
    result.update({'compared_bytes':offset,'different_bytes_in_overlap':changed,'first_difference_offset':first,'last_difference_offset':last,'equal_prefix_bytes':offset if first is None else first,'equal_suffix_bytes':None if sa!=sb else (offset if last is None else offset-last-1),'different_64k_blocks':differing_blocks,'unmatched_length_bytes':abs(sa-sb)})
    if result['sha256_match']: pattern='IDENTICAL'
    elif sa!=sb:pattern='LENGTH_DIFFERS'
    elif first is not None and first>=sa*.9:pattern='TAIL_LOCALIZED'
    elif last is not None and last<sa*.1:pattern='HEAD_LOCALIZED'
    else:pattern='WIDER_DIFFERENCES'
    result['difference_pattern']=pattern
    return result

def mp4_boxes(path):
    p=Path(path); size=p.stat().st_size; pos=0; counts={}; complete=True
    # Only top-level headers; bounds validated, no decoding or modification.
    with p.open('rb') as stream:
        for _ in range(10000):
            if pos==size:break
            if size-pos<8:complete=False;break
            stream.seek(pos); h=stream.read(8)
            if len(h)!=8:complete=False;break
            n,kind=struct.unpack('>I4s',h); header=8
            if n==1:
                ext=stream.read(8)
                if len(ext)!=8:complete=False;break
                n=struct.unpack('>Q',ext)[0];header=16
            elif n==0:n=size-pos
            if n<header or n>size-pos:complete=False;break
            label=kind.decode('ascii',errors='replace')
            if label in ('ftyp','moov','mdat','moof','free','skip','wide','sidx'):counts[label]=counts.get(label,0)+1
            pos+=n
        else:complete=False
    return {'top_level_bounds_complete':complete and pos==size,'box_counts':counts,'has_ftyp':'ftyp' in counts,'has_moov':'moov' in counts,'has_media_data':'mdat' in counts}

def _children(stream,start,end,limit=10000):
    """Bounded ISO BMFF box traversal; yields positions only."""
    pos=start
    for _ in range(limit):
        if pos==end:return
        if end-pos<8:raise ValueError('BOX_BOUNDS')
        stream.seek(pos);h=stream.read(8)
        if len(h)!=8:raise ValueError('BOX_HEADER')
        n,typ=struct.unpack('>I4s',h);header=8
        if n==1:
            raw=stream.read(8)
            if len(raw)!=8:raise ValueError('BOX_HEADER')
            n=struct.unpack('>Q',raw)[0];header=16
        elif n==0:n=end-pos
        if n<header or n>end-pos:raise ValueError('BOX_BOUNDS')
        yield typ,pos+header,pos+n
        pos+=n
    raise ValueError('BOX_LIMIT')

def _movie_duration(stream,start,end):
    stream.seek(start);data=stream.read(min(end-start,32))
    if len(data)<20:return None
    if data[0]==0:scale,duration=struct.unpack_from('>II',data,12);unknown=0xffffffff
    elif data[0]==1 and len(data)>=32:scale,duration=struct.unpack_from('>IQ',data,20);unknown=0xffffffffffffffff
    else:return None
    return round(duration/scale,6) if scale and duration!=unknown else None

def movie_metadata(path):
    p=Path(path); result={'status':'NO_MOVIE_HEADER','duration_seconds':None,'tracks':[]}
    try:
        with p.open('rb') as stream:
            for typ,start,end in _children(stream,0,p.stat().st_size):
                if typ!=b'moov':continue
                result['status']='PARSED_HEADER_ONLY'
                for typ,a,b in _children(stream,start,end):
                    if typ==b'mvhd':result['duration_seconds']=_movie_duration(stream,a,b)
                    elif typ==b'trak' and len(result['tracks'])<32:
                        track={'type':'unknown','display_width':None,'display_height':None}
                        for typ,c,d in _children(stream,a,b):
                            if typ==b'tkhd' and d-c>=84:
                                stream.seek(c);version=stream.read(1)
                                offset=76 if version==b'\x00' else 88 if version==b'\x01' else None
                                if offset is not None and d-c>=offset+8:
                                    stream.seek(c+offset);w,h=struct.unpack('>II',stream.read(8));track['display_width']=w/65536;track['display_height']=h/65536
                            elif typ==b'mdia':
                                for typ,e,g in _children(stream,c,d):
                                    if typ==b'hdlr' and g-e>=12:
                                        stream.seek(e+8);kind=stream.read(4);track['type']={b'vide':'video',b'soun':'audio'}.get(kind,'other')
                        result['tracks'].append(track)
                break
    except (OSError,ValueError,struct.error):result['status']='INVALID_OR_UNREADABLE_HEADER'
    return result

def video_info(path, ffprobe=None):
    p=Path(path); result={'size_bytes':p.stat().st_size,'container':mp4_boxes(p),'movie_header':movie_metadata(p),'stream_probe':'NOT_AVAILABLE'}
    if not ffprobe:return result
    try:
        run=subprocess.run([str(ffprobe),'-v','error','-protocol_whitelist','file,crypto,data','-show_entries','format=duration:stream=codec_type,codec_name,width,height,duration,avg_frame_rate','-of','json',str(p.resolve())],capture_output=True,timeout=30,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        if run.returncode!=0:result['stream_probe']='FAILED';return result
        data=json.loads(run.stdout); result['stream_probe']='METADATA_ONLY'
        def numeric(v):
            try:
                value=float(v);return value if 0<=value<1e12 else None
            except (TypeError,ValueError,OverflowError):return None
        result['duration_seconds']=numeric(data.get('format',{}).get('duration'))
        result['streams']=[]
        for s in data.get('streams',[])[:32]:
            typ=s.get('codec_type');codec=s.get('codec_name')
            result['streams'].append({'type':typ if typ in ('video','audio','subtitle','data','attachment') else 'other','codec':codec if isinstance(codec,str) and codec.isascii() and codec.replace('_','').isalnum() and len(codec)<=32 else 'unknown','width':numeric(s.get('width')),'height':numeric(s.get('height')),'duration_seconds':numeric(s.get('duration'))})
    except (OSError,ValueError,subprocess.TimeoutExpired):result['stream_probe']='FAILED'
    return result

def analyze(paths,ffprobe=None):
    p={k:Path(v) for k,v in paths.items()}
    required={s[0] for s in SPECS}
    if set(p)!=required:raise ValueError('MISSING_SELECTION')
    for name,_,size,_ in SPECS:
        if not p[name].is_file() or p[name].stat().st_size!=size:raise ValueError('A4_SIZE_MISMATCH_'+name)
    values=list(p.values())
    if any(x.samefile(y) for i,x in enumerate(values) for y in values[i+1:]):raise ValueError('DUPLICATE_FILE_SELECTION')
    vidnames=('video_reference','video_wechat','video_extracted'); hashes={k:digest(p[k]) for k in vidnames}
    return {'image':compare_image(p['image_reference'],p['image_extracted']),'videos':{k:video_info(p[k],ffprobe) for k in vidnames},'video_sha256_matches':{'reference_vs_wechat':hashes['video_reference']==hashes['video_wechat'],'reference_vs_extracted':hashes['video_reference']==hashes['video_extracted'],'wechat_vs_extracted':hashes['video_wechat']==hashes['video_extracted']},'scope':'existing_file_comparison_only','production_gate':'BLOCKED'}

def candidates(base,size,kind):
    base=Path(base);exts=('.jpg','.jpeg') if kind.startswith('image') else ('.mp4',)
    if not base.is_dir():return []
    out=[]
    for p in base.rglob('*'):
        try:
            if p.suffix.lower() in exts and p.is_file() and not p.is_symlink() and p.stat().st_size==size and p.resolve().is_relative_to(base.resolve()):out.append(p)
        except OSError:continue
        if len(out)>=100:break
    return sorted(out,key=lambda p:p.stat().st_mtime,reverse=True)

def select_files(root):
    test=root.parent/'WMF-2.0-Test'; work=root/'work/validation-results'
    result={}
    try:
        import tkinter as tk
        from tkinter import filedialog,messagebox
        window=tk.Tk();window.withdraw()
    except Exception:window=None
    try:
        for key,label,size,where in SPECS:
            base=test if where=='test' else work
            hits=candidates(base,size,key)
            print(f'\n{label}（A4 记录 {size:,} 字节）',flush=True)
            for i,p in enumerate(hits,1):print(f'  {i}. {p}',flush=True)
            if window is not None and len(hits)==1 and messagebox.askyesno('WMF A5 文件确认',f'{label}\n\n{hits[0]}\n\n是否就是本次 A4 对应文件？',parent=window):path=hits[0]
            elif window is not None:
                raw=filedialog.askopenfilename(parent=window,title=f'选择：{label}（{size:,} 字节）',initialdir=str(base) if base.is_dir() else str(root.parent),filetypes=[('媒体文件','*.jpg *.jpeg *.mp4'),('所有文件','*.*')])
                if not raw:raise ValueError('USER_CANCELLED')
                path=Path(raw)
            else:
                raw=input('输入候选编号，或拖入准确文件路径（回车取消）：').strip().strip('"')
                if not raw:raise ValueError('USER_CANCELLED')
                path=hits[int(raw)-1] if raw.isdecimal() and 1<=int(raw)<=len(hits) else Path(raw)
            if not path.is_file() or path.stat().st_size!=size:raise ValueError('A4_SIZE_MISMATCH_'+key)
            result[key]=path
    finally:
        if window is not None:window.destroy()
    return result

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));args=parser.parse_args()
    report={'anchor':f.ANCHOR,'version':f.VERSION,'batch':BATCH,'production_gate':'BLOCKED'}
    try:
        root=f.check_root(args.root)
        paths=select_files(root)
        print('正在比较已选文件，只读、不改写，不访问微信。',flush=True)
        report.update(analyze(paths,shutil.which('ffprobe')));report['status']='DIAGNOSTIC_COLLECTED'
    except (ValueError,f.Blocked) as e:
        code=str(e);report.update(status='BLOCKED',reason=code if code.startswith(('A4_SIZE_MISMATCH_','USER_CANCELLED','DUPLICATE_FILE_SELECTION','MISSING_SELECTION','ROOT_','NONEMPTY_','NOT_INITIALIZED')) else 'INVALID_INPUT')
    except (Exception,KeyboardInterrupt) as e:report.update(status='ERROR',error_type=type(e).__name__)
    try:
        out=f.check_root(args.root)/'logs/WMF_A5_Offline_Media_Report.json';f.atomic_json(out,report)
        print('报告：',out,flush=True)
    except Exception:print('无法写入运行目录报告。',flush=True);return 1
    print('诊断状态：',report['status'],report.get('reason',''),flush=True)
    return 0 if report['status']=='DIAGNOSTIC_COLLECTED' else 2
if __name__=='__main__':sys.exit(main())
