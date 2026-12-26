"""Read-only A6 evidence. No WeChat imports, raw metadata, paths or content in report."""
import argparse, hashlib, json, math, shutil, subprocess, sys
from pathlib import Path
import foundation as f
import offline_media_audit as a5

BATCH='A6_MEDIA_CONTENT_EQUIVALENCE'
LIMIT=128*1024*1024

def jpeg_layout(data):
    if not data.startswith(b'\xff\xd8'): raise ValueError('NOT_JPEG')
    pos=2; segments=[]; scan=False; sos_count=0
    while pos<len(data):
        if len(segments)>10000: raise ValueError('MARKER_LIMIT')
        if scan:
            start=data.find(b'\xff',pos)
            if start<0: raise ValueError('NO_EOI')
        else:
            start=pos
            if data[start]!=255: raise ValueError('BAD_MARKER')
        p=start+1
        while p<len(data) and data[p]==255: p+=1
        if p==len(data): raise ValueError('TRUNCATED_MARKER')
        code=data[p]; pos=p+1
        if scan and (code==0 or 0xd0<=code<=0xd7): continue
        if code==0xd9:
            if not sos_count: raise ValueError('NO_SCAN')
            return segments,pos,sos_count
        if code in (0,0xd8) or 0xd0<=code<=0xd7: raise ValueError('UNEXPECTED_MARKER')
        if code==1: scan=False;continue
        if pos+2>len(data): raise ValueError('TRUNCATED_LENGTH')
        n=int.from_bytes(data[pos:pos+2],'big');end=pos+n
        if n<2 or end>len(data): raise ValueError('SEGMENT_BOUNDS')
        segments.append((code,start,pos+2,end));pos=end;scan=code==0xda
        if scan:sos_count+=1
    raise ValueError('NO_EOI')

def jpeg_compare(pa,pb):
    if max(Path(pa).stat().st_size,Path(pb).stat().st_size)>LIMIT:return {'status':'SIZE_LIMIT'}
    a,b=Path(pa).read_bytes(),Path(pb).read_bytes()
    try:la,ea,sa=jpeg_layout(a);lb,eb,sb=jpeg_layout(b)
    except ValueError as e:return {'status':'STRUCTURE_UNVERIFIED','reason':str(e)}
    # Compare only identical-layout APP/COM payloads; never classify coding data as metadata.
    result={'status':'PARSED','reference_eoi_offset':ea-2,'extracted_eoi_offset':eb-2,'reference_trailing_bytes':len(a)-ea,'extracted_trailing_bytes':len(b)-eb,'scan_counts':[sa,sb], 'trailing_bytes_equal':a[ea:]==b[eb:], 'same_layout':la==lb and ea==eb and len(a)==len(b),'metadata_only_difference':False,'changed_metadata_segments':[]}
    if not result['same_layout']:return result
    previous=0;outside_equal=True
    for code,start,begin,end in la:
        if 0xe0<=code<=0xef or code==0xfe:
            outside_equal &= a[previous:begin]==b[previous:begin]
            if a[begin:end]!=b[begin:end]:result['changed_metadata_segments'].append({'marker':f'APP{code-0xe0}' if code!=0xfe else 'COM','payload_offset':begin,'payload_bytes':end-begin})
            previous=end
    outside_equal &= a[previous:]==b[previous:]
    result['metadata_only_difference']=bool(outside_equal and result['changed_metadata_segments'])
    return result

def run_local(args,timeout=60):
    try:
        r=subprocess.run(args,stdin=subprocess.DEVNULL,capture_output=True,timeout=timeout,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        return r.stdout if r.returncode==0 and not r.stderr.strip() else None
    except (OSError,subprocess.TimeoutExpired):return None

def pixel_compare(pa,pb,ffmpeg=None):
    if not ffmpeg:return {'status':'FFMPEG_NOT_AVAILABLE'}
    # FFmpeg hash muxer hashes decoded RGB, not compressed file; no frame bytes persisted.
    def one(p):
        return run_local([ffmpeg,'-v','error','-xerror','-nostdin','-protocol_whitelist','file,crypto,data','-noautorotate','-i',str(Path(p).resolve()),'-map','0:v:0','-frames:v','1','-an','-pix_fmt','rgb24','-c:v','rawvideo','-threads','1','-f','hash','-hash','sha256','-'],60)
    x,y=one(pa),one(pb)
    if not x or not y or not x.startswith(b'SHA256=') or not y.startswith(b'SHA256='):return {'status':'DECODE_FAILED_OR_UNAVAILABLE'}
    return {'status':'DECODED_RGB_COMPARE','rgb_byte_hash_equal':x.strip()==y.strip(),'orientation_applied':False,'scope':'first_image_frame_only_not_file_equivalence'}

def rotation_probe(path,ffprobe):
    if not ffprobe:return {'status':'FFPROBE_NOT_AVAILABLE'}
    raw=run_local([ffprobe,'-v','error','-protocol_whitelist','file,crypto,data','-select_streams','v:0','-show_entries','stream=width,height:stream_tags=rotate:stream_side_data=rotation','-of','json',str(Path(path).resolve())])
    try:
        s=json.loads(raw)['streams'][0];w,h=int(s['width']),int(s['height']);side=s.get('side_data_list',[]);r=next((v['rotation'] for v in side if 'rotation' in v),s.get('tags',{}).get('rotate',0));r=float(r)
        if not math.isfinite(r) or abs(r)>3600 or min(w,h)<=0:raise ValueError()
        return {'status':'PARSED','coded_width':w,'coded_height':h,'rotation_degrees':r,'display_width':h if r%180==90 else w,'display_height':w if r%180==90 else h}
    except (TypeError,ValueError,KeyError,IndexError):return {'status':'UNAVAILABLE'}

def frame(path,t,ffmpeg):
    raw=run_local([ffmpeg,'-v','error','-xerror','-nostdin','-protocol_whitelist','file,crypto,data','-ss',str(t),'-i',str(Path(path).resolve()),'-map','0:v:0','-frames:v','1','-an','-vf','scale=32:32:flags=area,format=gray','-threads','1','-f','rawvideo','-'],30)
    return raw if raw and len(raw)==1024 else None

def rotate(buf,k):
    for _ in range(k):buf=bytes(buf[(31-x)*32+y] for y in range(32) for x in range(32))
    return buf

def frame_compare(a,b):
    if len(a)!=len(b) or not a or any(x is None or len(x)!=1024 for x in a+b):return {'status':'FRAME_SAMPLE_UNAVAILABLE'}
    # A single orientation across all timestamps. Metrics only, no image bytes or hashes.
    scores=[]
    for k in range(4):
        errs=[sum(abs(x-y) for x,y in zip(u,rotate(v,k)))/(1024*255) for u,v in zip(a,b)]
        scores.append((sum(errs)/len(errs),k,errs))
    mean,k,errs=min(scores,key=lambda s:s[0]);return {'status':'SAMPLED_SIMILARITY_ONLY','sample_count':len(errs),'best_extra_rotation_degrees':k*90,'mean_normalized_luma_error':round(mean,6),'max_normalized_luma_error':round(max(errs),6),'per_sample_error':[round(v,6) for v in errs]}

def decode_video(path,ffmpeg):
    if not ffmpeg:return 'FFMPEG_NOT_AVAILABLE'
    # Preserve variable-rate phone timestamps during strict decode to the null sink.
    out=run_local([ffmpeg,'-v','error','-xerror','-nostdin','-protocol_whitelist','file,crypto,data','-i',str(Path(path).resolve()),'-map','0:v:0','-map','0:a?','-fps_mode:v','passthrough','-enc_time_base:v','1:1000000','-f','null','-'],180)
    return 'DECODE_COMPLETED' if out is not None else 'FAILED_OR_TIMEOUT'

def analyze(paths,ffmpeg,ffprobe):
    # Reuse the A5 size/identity guard; don't silently substitute different files.
    report=a5.analyze(paths,ffprobe);p={k:Path(v) for k,v in paths.items()}
    report['jpeg_structure']=jpeg_compare(p['image_reference'],p['image_extracted']);report['jpeg_pixels']=pixel_compare(p['image_reference'],p['image_extracted'],ffmpeg)
    names=('video_reference','video_wechat','video_extracted');report['video_rotation']={k:rotation_probe(p[k],ffprobe) for k in names}
    report['video_full_decode']={k:decode_video(p[k],ffmpeg) for k in names}
    # A5 samples last about 28s. Avoid first and last frames, compare same absolute timestamps.
    times=[2,6,10,14,18,22,26];frames={k:[frame(p[k],t,ffmpeg) for t in times] if ffmpeg else [] for k in names}
    report['video_frame_comparison']={x+'_vs_'+y:frame_compare(frames[x],frames[y]) for x,y in ((names[0],names[1]),(names[1],names[2]))}
    report.update(scope='existing_files_only_content_diagnostics',production_gate='BLOCKED',tools={'ffmpeg_available':bool(ffmpeg),'ffprobe_available':bool(ffprobe)})
    return report

def main():
    parser=argparse.ArgumentParser();parser.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));args=parser.parse_args();r={'anchor':f.ANCHOR,'version':f.VERSION,'batch':BATCH,'production_gate':'BLOCKED'}
    try:
        root=f.check_root(args.root);p=a5.select_files(root);print('正在检查图片结构、像素和视频内容；只读，不访问微信。',flush=True)
        ffprobe=shutil.which('ffprobe');ffmpeg=shutil.which('ffmpeg')
        if not ffmpeg and ffprobe:
            sibling=Path(ffprobe).with_name('ffmpeg.exe' if sys.platform=='win32' else 'ffmpeg')
            if sibling.is_file():ffmpeg=str(sibling)
        r.update(analyze(p,ffmpeg,ffprobe));r['status']='DIAGNOSTIC_COLLECTED'
    except (Exception,KeyboardInterrupt) as e:r.update(status='BLOCKED',error_type=type(e).__name__)
    try:
        out=f.check_root(args.root)/'logs/WMF_A6_Content_Report.json';f.atomic_json(out,r);print('报告：',out,flush=True)
    except Exception:print('无法写入报告',flush=True);return 1
    return 0 if r['status']=='DIAGNOSTIC_COLLECTED' else 2
if __name__=='__main__':sys.exit(main())
