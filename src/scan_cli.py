"""P4 persistent rule scan/recovery pilot; no production destination writes."""
import argparse, importlib.metadata, re, subprocess, sys, tempfile, uuid, shutil, sqlite3
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter
import foundation as f
import runtime_manager as rm
from adapter import Adapter, AdapterError
from adapter.core import call, diagnostic_scope
from collection_core import CoreError
from full_media import STRUCTURED_CARDS, local_image_reader, extract_media, VIDEO_EXPIRED, RAW_EXPIRED
from scan_recovery import RecoveryCollector, SourceFiles, verified_scan, execute_scan, ScanCancelled, ZONE
from collection_plan import plan
from configured_pilot import resolve_saved_rule
from rule_store import RuleStore
from live_validation import quiet_upstream, pick
from filesystem_probe import probe
from full_media_cli import safe_root

FILENAME='WMF_S3_P4_Scan_Recovery_Report.json'

class ForwardIndex(dict):
    """Prefer a unique local original. External reads require explicit pair consent."""
    def __init__(self,source=None):
        super().__init__()
        self.source=source
        self.remote=None
        self.local={}

    def peer(self,adapter,parent,ref):
        from full_media import exact_row,media_nodes,high_spec
        if not self.source:return None
        if self.remote is None:
            self.remote={}
            self.remote=self.source()
        hit=self.remote.get((ref.kind,str(ref.server_id)))
        if not hit:return None
        when,spec=hit
        if not ref.sent<=when<=min(ref.sent+5,parent.create_time) or not spec:return None
        if ref.kind not in self.local:
            by_spec={}
            # Stay inside this rule's planned page and bound extra metadata reads.
            rows=[m for group in self.values() for m in group if m.kind==ref.kind]
            for m in sorted(rows,key=lambda x:x.sort_seq,reverse=True)[:400]:
                if (m.account,m.chat)!=(parent.account,parent.chat):continue
                row,error=exact_row(adapter,m)
                if error or row.get('create_time')!=m.create_time or row.get('local_type')!={'image':3,'video':43}[m.kind]:continue
                sig=high_spec(media_nodes(adapter,row,m.kind),m.kind)
                if sig:by_spec.setdefault(sig,[]).append(m)
            self.local[ref.kind]=by_spec
        matches=[m for m in self.local[ref.kind].get(spec,[]) if m.sort_seq<parent.sort_seq and m.create_time<=parent.create_time]
        if not matches and getattr(self.source,'fetch',None):
            remote=self.source.messages.get((ref.kind,str(ref.server_id)))
            if remote:return remote,None,spec
        if len(matches)!=1:return None
        source=matches[0]
        row,error=exact_row(adapter,source)
        if error or high_spec(media_nodes(adapter,row,ref.kind),ref.kind)!=spec:return None
        return source,row,spec


def forward_peer(root,rule,accounts,dbclass,work,cancelled,*,reader=None,policy=None,metrics=None,ffmpeg=None,ffprobe=None):
    """Opt-in, one-way verification for a single pair of exact account/group IDs."""
    import json
    from adapter import Message
    from full_media import exact_row,media_nodes,high_spec
    from target_publish import checked
    try:
        path=checked(Path(root)/'forward-peer.json')
        if not path.is_file() or path.stat().st_size>4096:return None
        pair=json.loads(path.read_text(encoding='utf-8'))
        if pair['destination']!=[rule.account,rule.chat] or pair['source']==pair['destination']:return None
        if type(pair['source']) is not list:return None
        name,chat=pair['source']
        if not all(isinstance(value,str) and value for value in (name,chat)):return None
        account,=[x for x in accounts if x['account']==name]
    except (KeyError,TypeError,ValueError,OSError,CoreError):return None
    messages={}
    session={}
    if metrics is None:metrics=Counter()
    enabled=reader is not None and policy is not None and pair.get('read_originals') is True
    def lookup():
        try:
            if cancelled and cancelled():return {}
            # The enclosing scan owns work. A second account must never share
            # the receiver's reader session, including its image subprocess.
            from contextlib import nullcontext
            with (nullcontext(tempfile.mkdtemp(dir=work)) if enabled else tempfile.TemporaryDirectory(dir=work)) as folder:
                db=call(dbclass,account=name,workdir=folder)
                a=Adapter(name,db)
                a.verify_account(account['wxid'])
                groups=a.discover_groups()['groups']
                if sum(g['chat']==chat for g in groups)!=1:return {}
                if enabled:session.update(adapter=a,groups=groups,folder=folder)
                result={}
                for raw in call(db.get_messages,chat,limit=400):
                    if cancelled and cancelled():return {}
                    if raw.get('type') not in ('图片','视频'):continue
                    m=Message.parse(name,chat,raw)
                    if m.kind not in rule.kinds or not m.create_time:continue
                    row,error=exact_row(a,m)
                    if error or row.get('create_time')!=m.create_time or row.get('local_type')!={'image':3,'video':43}[m.kind]:continue
                    key=m.kind,str(row.get('server_id'))
                    spec=high_spec(media_nodes(a,row,m.kind),m.kind)
                    result[key]=(m.create_time,spec) if key not in result else None
                    if enabled:messages[key]=m
                return result
        except Exception:
            return {}
    def valid(m,ref):
        key=ref.kind,str(ref.server_id)
        if cancelled and cancelled() or messages.get(key)!=m:return None
        if (m.account,m.chat,m.kind,m.create_time)!=(name,chat,ref.kind,ref.sent):return None
        if checked(path).stat().st_size>4096 or json.loads(path.read_text(encoding='utf-8'))!=pair:return None
        a=session['adapter']
        row,error=exact_row(a,m)
        if (error or str(row.get('server_id'))!=key[1] or row.get('create_time')!=ref.sent or
            high_spec(media_nodes(a,row,m.kind),m.kind)!=(ref.size,ref.md5)):return None
        return row
    def fetch(m,ref):
        from types import SimpleNamespace
        row=valid(m,ref)
        if not row:return None
        a=session['adapter']
        if 'guard' not in session:
            folder=session['folder']
            a.media=ImageJobs(call(local_image_reader(reader),a.db,save_dir=folder,image_key_scan_timeout=5),
                              account,metrics,session=folder)
            scope=SimpleNamespace(account=name,chat=chat,kinds=rule.kinds,forward_peer=True)
            session['guard']=OriginalFetch(a,scope,account,accounts,session['groups'],metrics,cancelled)
        stage=Path(tempfile.mkdtemp(dir=session['folder']))
        guard=session['guard']
        with quiet_upstream():
            result=extract_media(a,m,stage,policy,metrics=metrics,ffmpeg=ffmpeg,ffprobe=ffprobe,
                                 fetch_original=guard,upgrade_only=True)
            if m.kind=='image' and not result.path and m.key not in guard.seen:
                from full_media import verified_viewer_image
                result=verified_viewer_image(a,m,row,stage,policy,guard,lambda k:metrics.update([k]))
                if not result:return None
        if result.path and Path(result.path).resolve().is_relative_to(stage.resolve()):return result
    if enabled:
        fetch.valid=valid
        lookup.messages=messages
        lookup.fetch=fetch
    return lookup


def forward_index(rule,page,source=None):
    # Never search all account folders or messages outside the selected page.
    sources=ForwardIndex(source)
    for m in plan(rule,page,zone=ZONE)[0]:
        if m.kind in ('file','file_candidate','image','video') and m.create_time:
            sources.setdefault(m.create_time,[]).append(m)
    return sources


class AttachmentCounts:
    """Record aggregate decisions from the exact row used for extraction."""
    def __init__(self):
        self.types=Counter()
        self.evidence=Counter()
        self.nonfiles=Counter()

    def observe(self,raw,ev):
        if type(raw) is not int or not 0<=raw<2**63:return
        kind=ev['classification']
        self.types[f'{raw}:{kind}']+=1
        xml=','.join(map(str,ev['xml_types'])) or 'none'
        self.evidence[f'{raw}:wrapped={ev["wrapped"]}:xml={xml}:{kind}']+=1
        if kind=='nonfile':
            category={**STRUCTURED_CARDS,57:'reply',33:'mini_program',19:'merged',5:'web_card'}.get(ev['xml_types'][0],'other')
            self.nonfiles[category]+=1


def review_alignment(screen,history,target):
    """Only navigate from a unique, contiguous sequence with independent text anchors."""
    if not 0<=target<len(history) or len(screen)<3:return None
    anchors={s for k,s in screen if k=='text' and len(s)>=4}
    if len(anchors)<2:return None
    hits=[i for i in range(len(history)-len(screen)+1) if history[i:i+len(screen)]==screen]
    if len(hits)!=1:return None
    index=target-hits[0]
    if 0<=index<len(screen):
        kind=screen[index][0]
        if kind=='text' or any(0<=j<len(history) and history[j][0]==kind for j in (target-1,target+1)):
            return None
    return index

def review_visible(lst):
    bounds=lst.BoundingRectangle
    found=[]
    for child in lst.GetChildren():
        rect=child.BoundingRectangle
        if not bounds.top<=(rect.top+rect.bottom)//2<bounds.bottom:continue
        cls=child.ClassName;name=(child.Name or '').strip()
        if cls=='mmui::ChatTextItemView':kind='text'
        elif name=='图片' and cls in ('mmui::ChatImageItemView','mmui::ChatBubbleReferItemView'):kind='image'
        elif cls in ('mmui::ChatVideoItemView','mmui::ChatBubbleItemView','mmui::ChatBubbleReferItemView') and re.fullmatch(r'视频\s*(?:下载|过期)?\s*\d+:\d+',name):kind='video'
        elif cls in ('mmui::ChatFileItemView','mmui::ChatBubbleItemView'):kind='card'
        else:continue
        found.append((rect.top,(kind,name if kind=='text' else ''),child))
    found.sort(key=lambda x:x[0])
    return [x[1] for x in found],[x[2] for x in found]

# Offline image comparison for the verified group. No screen images are stored.
def review_template(path,kind,scale):
    import cv2,numpy as np
    from PIL import Image,ImageOps,ImageDraw,ImageFont
    if kind=='card':
        text=path.name
        if len(text)>60:return None
        font=ImageFont.truetype('msyh.ttc',round(14*scale))
        im=Image.new('L',(round(600*scale),round(32*scale)))
        ImageDraw.Draw(im).text((0,0),text,font=font,fill=255)
        return np.asarray(im.crop(im.getbbox()))
    if kind=='image':
        with Image.open(path) as im:
            if im.width*im.height>60000000:return None
            pixels=np.asarray(ImageOps.exif_transpose(im).convert('RGB'))
    else:
        cap=cv2.VideoCapture(str(path),cv2.CAP_FFMPEG)
        try:ok,frame=cap.read()
        finally:cap.release()
        if not ok:return None
        pixels=cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
    h,w=pixels.shape[:2]
    factor=scale*(248/max(w,h) if kind=='video' else min(160/min(w,h),248/max(w,h)))
    return cv2.resize(pixels,(max(1,round(w*factor)),max(1,round(h*factor))),interpolation=cv2.INTER_AREA)

def review_score(frame,template,kind):
    import cv2,numpy as np
    if template is None:return 0,None
    gray=cv2.cvtColor(frame,cv2.COLOR_RGB2GRAY)
    if kind=='card':
        if any(i>j for i,j in zip(template.shape,gray.shape)):return 0,None
        score=cv2.matchTemplate(gray,template,cv2.TM_CCOEFF_NORMED)
        _,s,_,(x,y)=cv2.minMaxLoc(abs(score))
        height,width=template.shape
        if .70<s<.90 and width>110:
            # Font kerning can shift the second half of a long filename by a pixel.
            # Require all three sections, including the extension, on the same line.
            parts=[]
            for lo,hi in zip((0,width//3,width*2//3),(width//3,width*2//3,width)):
                band=gray[y:y+height,max(0,x+lo-2):x+hi+2]
                parts.append(float(abs(cv2.matchTemplate(band,template[:,lo:hi],cv2.TM_CCOEFF_NORMED)).max()))
            if min(parts)>.82:s=max(s,sum(parts)/3)
        return s,(x+width//2,y+height//2)
    h,w=template.shape[:2]
    if min(h,w)<55:return 0,None
    # Discard rounded corners and time badge; ignore the small central play button.
    a,b=h//5,w//10
    ref=template[a:h-a,b:w-b]
    target=cv2.cvtColor(ref,cv2.COLOR_RGB2GRAY)
    if target.std()<9 or any(i>j for i,j in zip(target.shape,gray.shape)):return 0,None
    score=cv2.matchTemplate(gray,target,cv2.TM_CCOEFF_NORMED)
    _,_,_,(x,y)=cv2.minMaxLoc(score)
    actual=frame[y:y+len(ref),x:x+ref.shape[1]]
    diff=np.abs(actual.astype(np.float32)-ref).mean(2)
    if kind=='video':
        cy,cx=np.array(diff.shape)//2
        yy,xx=np.ogrid[-cy:len(diff)-cy,-cx:diff.shape[1]-cx]
        diff=diff[xx*xx+yy*yy>(max(w,h)*.095)**2]
    return float((diff<22).mean()),(x+ref.shape[1]//2,y+ref.shape[0]//2)

def review_header(image,title,scale):
    """Match the full group label and member count. Do not inspect the conversation list."""
    import cv2,numpy as np
    from PIL import Image,ImageOps,ImageDraw,ImageFont
    from wechatauto.guia import ScreenOCR
    if not 2<=len(title)<=30:return None
    font=ImageFont.truetype('msyh.ttc',round(14*scale))
    pattern=Image.new('L',(round(600*scale),round(32*scale)))
    ImageDraw.Draw(pattern).text((0,0),title,255,font=font)
    ref=np.asarray(pattern.crop(pattern.getbbox()))
    top=round(30*scale);bottom=round(77*scale)
    zone=image.crop((0,top,image.width,bottom)).convert('L')
    if ref.shape[1]>=zone.width:return None
    m=cv2.matchTemplate(np.asarray(zone),ref,cv2.TM_CCOEFF_NORMED)
    _,score,_,(x,y)=cv2.minMaxLoc(abs(m))
    if score<.87 or x<100*scale or image.width-x<340*scale:return None
    left=x-round(15*scale)
    label=zone.crop((left,0,min(image.width,left+round(300*scale)),zone.height))
    if np.median(np.asarray(label))<128:label=ImageOps.invert(label)
    for threshold in (95,135,175):
        zoom=label.point(lambda v:255 if v>threshold else 0).resize((label.width*3,label.height*3)).convert('RGB')
        lines=ScreenOCR.recognize(zoom)
        if len(lines)==1 and re.fullmatch(re.escape(title.replace(' ',''))+r'[（(][0-9]+[）)]',lines[0][0]):
            return left
    return None

def context_offset(observations):
    """An identical bubble alone cannot distinguish repeat sends."""
    if 0 not in observations:return False
    adjacent=[i for i in (-1,1) if i in observations]
    if not adjacent:return False
    clocks={i for i,(_,clock) in observations.items() if clock}
    signatures={sig for sig,_ in observations.values()}
    # A clock at a specific position plus a sequence, or three distinct payloads.
    if len(signatures)>=3:return True
    if not clocks:return False
    if observations[0][0]=='forward':
        return len(observations)>=3 and (len(clocks)>=2 or len(signatures)>=2)
    return len(signatures)>=2 or any(i in clocks for i in adjacent) or (0 in clocks and -1 in adjacent)

def context_patterns(context,scale):
    from PIL import Image,ImageDraw,ImageFont
    import numpy as np
    def label(text,size):
        image=Image.new('L',(round(360*scale),round(36*scale)))
        ImageDraw.Draw(image).text((0,0),text,255,font=ImageFont.truetype('msyh.ttc',round(size*scale)))
        return np.asarray(image.crop(image.getbbox()))
    patterns={}
    for delta,(kind,path,stamp,digest) in context.items():
        text=datetime.fromtimestamp(stamp).strftime('%H:%M')
        template=label('群聊的聊天记录',14) if kind=='forward' else review_template(path,kind,scale)
        if template is not None:
            patterns[delta]=(kind,template,label(text,12),'forward' if kind=='forward' else digest)
    return patterns

def context_match(strip,patterns,scale):
    import cv2,numpy as np
    if 0 not in patterns:return None
    px=lambda n:round(n*scale)
    # Group avatars delimit rows. Ignore clipped avatars at either edge.
    band=strip[:,px(20):px(56)]
    bg=np.median(strip[:,px(3):px(8)],axis=(0,1))
    visible=(np.abs(band.astype(float)-bg).max(2)>10).sum(1)>px(20)
    edges=np.diff(np.r_[0,visible,0])
    tops=[int(a) for a,b in zip(np.where(edges==1)[0],np.where(edges==-1)[0])
          if a and b<len(strip) and px(33)<=b-a<=px(39)]
    matches=[]
    def avatar(t):return strip[t:t+px(36),px(20):px(56)].astype(float)
    for n,top in enumerate(tops):
        observed={}
        for k in (0,-1,1,-2,2,-3,3,-4,4):
            index=n+k
            if k not in patterns or not 0<=index<len(tops):continue
            if k and k-(1 if k>0 else -1) not in observed:continue
            t=tops[index]
            if t+px(36)>len(strip) or top+px(36)>len(strip):continue
            if np.abs(avatar(t)-avatar(top)).mean()>5:continue
            end=tops[index+1] if index+1<len(tops) else len(strip)
            area=strip[t:min(end,t+px(305)),px(58):px(365)]
            kind,template,clock,sig=patterns[k]
            score,pt=review_score(area,template,'card' if kind=='forward' else kind)
            if not pt or score<{'forward':.9,'card':.89,'image':.89,'video':.82}[kind]:continue
            if not k:point=(px(58)+pt[0],top+pt[1])
            mid=strip.shape[1]//2
            above=strip[max(0,t-px(48)):t,mid-px(85):mid+px(85)]
            timed=False
            if len(above)>=clock.shape[0]:
                gray=cv2.cvtColor(above,cv2.COLOR_RGB2GRAY)
                timed=float(abs(cv2.matchTemplate(gray,clock,cv2.TM_CCOEFF_NORMED)).max())>=.84
            observed[k]=(sig,timed)
        if context_offset(observed):matches.append(point)
    return matches[0] if len(matches)==1 else None

def context_scroll(grab,wheel,patterns,scale,newer,deadline):
    """Join only overlapping viewport fragments. Keep the strip in memory for this request."""
    import cv2,numpy as np,time
    # Collect the immediately preceding context before following a newer
    # target. The minute label may already be above the visible area.
    prefetch=2 if newer and -1 in patterns else 0
    direction=1 if prefetch or not newer else -1
    strip=grab()
    if strip is None:return None
    height=len(strip)
    offset=0
    turned=False
    goal=None
    for step in range(64):
        if time.monotonic()>deadline:return None
        if prefetch and step==prefetch and goal is None:direction=-1
        if goal is None:goal=context_match(strip,patterns,scale)
        if goal is not None:
            x,y=goal
            if 18*scale<=y-offset<height-18*scale:
                time.sleep(.15)
                check=grab()
                if check is None or not np.array_equal(strip[offset:offset+height,:],check):return None
                return x,y-offset
            direction=1 if y-offset<height/2 else -1
        prev=strip[offset:offset+height]
        if not wheel(direction):return None
        frame=grab()
        if frame is None:return None
        if np.array_equal(prev,frame):
            if step<prefetch and goal is None:
                direction=-1;prefetch=0
                continue
            if turned or goal is not None:return None
            turned=True;direction=-direction
            continue
        # Moving towards older messages shifts the previous top downwards.
        a,b=(prev,frame) if direction==1 else (frame,prev)
        span=round(height*.30)
        band=slice(round(12*scale),round(340*scale))
        similarity=cv2.matchTemplate(b[:,band],a[:span,band],cv2.TM_CCOEFF_NORMED)
        shift=int(similarity.argmax())
        if similarity.max()<.86 or shift<1:return None
        overlap=height-shift
        if np.abs(a[:overlap,band].astype(float)-b[shift:,band]).mean()>4:return None
        offset-=direction*shift
        if offset<0:
            if goal is not None:goal=(goal[0],goal[1]-offset)
            strip=np.concatenate((frame[:-offset],strip));offset=0
        elif offset+height>len(strip):
            strip=np.concatenate((strip,frame[len(strip)-offset:]))
        if not np.array_equal(frame,strip[offset:offset+height]):
            if np.abs(frame.astype(float)-strip[offset:offset+height]).mean()>4:return None
            strip[offset:offset+height]=frame
        if len(strip)>round(12000*scale):return None
    return None


def forward_plan(source):
    entries=source.get('forward_entries') or []
    siblings=source.get('review_siblings') or []
    if len(entries)!=1 or not 1<=len(siblings)<=5 or len(siblings)!=source.get('forward_count'):return None
    pos=entries[0]['position']
    if len(pos) not in (1,2) or not all(type(i) is int and 1<=i<=256 for i in pos):return None
    ordered=sorted(siblings,key=lambda e:e['position'])
    if [e['position'] for e in ordered]!=[pos[:-1]+[i+1] for i in range(len(ordered))]:return None
    names=[e['original_name'] for e in ordered]
    if entries[0] not in ordered or len(set(n.casefold() for n in names))!=len(names):return None
    if any(not 5<=len(n)<=40 or Path(n).name!=n or not Path(n).suffix for n in names):return None
    return pos,names

def follow(hwnd,pid,point,plan,active):
    import win32gui as g,win32api as a,win32process as proc,time,ctypes
    import cv2,numpy as np
    from PIL import ImageGrab
    from scan_cli import review_template
    pos,names=plan
    def windows():
        found=[]
        def add(h,_):
            if g.IsWindowVisible(h) and proc.GetWindowThreadProcessId(h)[1]==pid and g.GetWindowText(h)=='群聊的聊天记录':found.append(h)
            return True
        g.EnumWindows(add,None)
        return set(found)
    def matches(frame,label):
        ref=review_template(Path(label),'card',1)
        if ref is None or min(frame.shape[:2])<18 or ref.shape[1]>frame.shape[1]:return []
        m=abs(cv2.matchTemplate(cv2.cvtColor(frame,cv2.COLOR_RGB2GRAY),ref,cv2.TM_CCOEFF_NORMED))
        return [(int(x)+ref.shape[1]//2,int(y)+ref.shape[0]//2) for y,x in zip(*np.where((m>.89)&(m==cv2.dilate(m,np.ones((9,9),np.uint8)))))]
    title='群聊的聊天记录'
    if windows():return 'existing'
    for depth,index in enumerate(pos):
        if ctypes.windll.user32.GetDpiForWindow(hwnd)!=96:return 'scale'
        x,y=g.ClientToScreen(hwnd,(0,0))
        _,_,w,h=g.GetClientRect(hwnd)
        def safe():
            return (g.GetForegroundWindow()==hwnd and g.ClientToScreen(hwnd,(0,0))==(x,y)
                and g.GetClientRect(hwnd)==(0,0,w,h) and not a.GetAsyncKeyState(27)<0
                and g.GetAncestor(g.WindowFromPoint(point),2)==hwnd)
        if not safe() or (not depth and active() is None):return 'focus'
        cx,cy=point
        area=(cx-65,cy-16,cx+65,cy+16)
        frame=np.asarray(ImageGrab.grab(area,all_screens=True))
        if not any(abs(u-65)<3 and abs(v-16)<3 for u,v in matches(frame,title)):return 'label'
        before=windows()
        if not safe() or not np.array_equal(frame,np.asarray(ImageGrab.grab(area,all_screens=True))):return 'changed'
        child=g.WindowFromPoint(point)
        u,v=g.ScreenToClient(child,point)
        if not safe():return 'lost'
        for msg,flag in ((513,1),(514,0)):
            g.SendMessageTimeout(child,msg,flag,(v<<16)|u,2,500)
        time.sleep(.8)
        after=windows()-before
        if len(after)!=1:return 'no_new_window'
        hwnd=after.pop()
        if g.GetForegroundWindow()!=hwnd or ctypes.windll.user32.GetDpiForWindow(hwnd)!=96:return 'inactive'
        x,y=g.ClientToScreen(hwnd,(0,0))
        _,_,w,h=g.GetClientRect(hwnd)
        frame=np.asarray(ImageGrab.grab((x,y+85,x+w,y+h),all_screens=True))
        nested=depth+1<len(pos)
        if nested:
            hits=matches(frame,title)
            if len(hits)!=1:return 'nonunique'
            u,v=hits[0]
            # Only follow a full card title, never an inline reference in the preview.
            if not 125<=u<=140 or v<38 or v+90>=len(frame):return 'layout'
        else:
            groups=[matches(frame,n) for n in names]
            if any(len(group)!=1 for group in groups):return 'nonunique'
            points=[group[0] for group in groups]
            if any(not 80<=u<=190 or abs(v-(66+131*i))>6 for i,(u,v) in enumerate(points)):return 'layout'
            u,v=points[index-1]
        point=(x+u,y+85+v)
        if not safe():return 'covered'
        time.sleep(.15)
        if not safe() or not np.array_equal(frame,np.asarray(ImageGrab.grab((x,y+85,x+w,y+h),all_screens=True))):return 'changed'
    a.SetCursorPos(point)
    return 'point'


def latest_album(m,recent):
    """Use a right-edge anchor only for a complete, unambiguous latest batch."""
    from adapter import Message
    rows=sorted(recent,key=lambda r:r.get('sort_seq') or 0)
    # Text after the batch does not advance the media viewer.
    while rows and rows[-1].get('type')=='文本' and (rows[-1].get('create_time') or 0)>m.create_time:rows.pop()
    batch=[Message.parse(m.account,m.chat,r) for r in rows if r.get('create_time')==m.create_time]
    n=len(batch)
    if not m.sender or not 2<=n<=9 or m not in batch:return None
    if len(rows)<=n or any(r.get('create_time')!=m.create_time for r in rows[-n:]):return None
    if len({x.sort_seq for x in batch})!=n or len({x.key for x in batch})!=n:return None
    if batch[0].kind!='image' or any(x.sender!=m.sender or x.kind not in ('image','video') for x in batch):return None
    return batch[0],n,n-1-batch.index(m)


def album_offset(m,recent):
    """Account for later media in the same viewer, including later videos."""
    if not m.create_time:return None
    records=sorted(recent,key=lambda r:r.get('sort_seq') or 0)
    batch=[r for r in records if r.get('create_time')==m.create_time]
    if not 2<=len(batch)<=16:return None
    end=records.index(batch[-1])+1
    # Require an earlier row so a page cut through the batch cannot shift offsets.
    if records[end-len(batch):end]!=batch or end==len(batch):return None
    suffix=records[end:]
    if any((r.get('create_time') or 0)<=m.create_time or
           r.get('type') not in ('文本','图片','视频','系统消息','文件/链接/卡片') for r in suffix):return None
    after=sum(r['type'] in ('图片','视频') for r in suffix)
    if after>16 or len({r.get('sort_seq') for r in records})!=len(records):return None
    from adapter import Message
    entries=[Message.parse(m.account,m.chat,r) for r in batch]
    if (m not in entries or not m.sender or entries[0].kind!='image'
        or any(x.sender!=m.sender or x.kind not in ('image','video') for x in entries)
        or len({x.key for x in entries})!=len(entries)):return None
    return entries[0],len(entries)+after,len(entries)-1-entries.index(m)+after


def bubble_points(frame,size):
    """Candidates only. A bubble never establishes message identity."""
    import cv2,numpy as np
    bg=np.median(frame[:,:8],axis=(0,1))
    # Integer pixels must stay inside the inclusive per-channel median ±14.
    # Round inward for half-integer medians, avoiding full-frame float arrays.
    low=tuple(map(int,np.ceil(bg-14)))
    high=tuple(map(int,np.floor(bg+14)))
    mask=cv2.bitwise_not(cv2.inRange(frame,low,high))
    points=[]
    for x,y,w,h,n in cv2.connectedComponentsWithStats(mask)[2][1:]:
        if (abs(w-size[0])<=(6 if len(size)==3 else 3) and abs(h-size[1])<=3 and n>.72*w*h
            and 0<y and y+h<len(frame) and (66<=x<=72 or 53<=frame.shape[1]-x-w<=61)):
            points.append((int(x+size[0]//2),int(y+h//2)))
    return points


class ImagePositions:
    """Track one upward scan. Only overlapping frames can repeat a visible row."""
    def __init__(self):
        self.previous=[]
        self.count=0

    def update(self,rows,*,toward_newer=False):
        fresh=[]
        old=list(self.previous)
        for x,y,signature in sorted(rows,key=lambda r:-r[1]):
            # Scrolling towards history moves existing bubbles down the screen.
            same=[r for r in old if r[2]==signature and abs(r[0]-x)<=2 and 0<=(r[1]-y if toward_newer else y-r[1])<=150]
            if same:
                old.remove(max(same,key=lambda r:r[1]))
                continue
            fresh.append((x,y,self.count))
            self.count+=1
        self.previous=rows
        return fresh


def recent_image_rank(adapter,m,recent,bubble):
    """Count later matching thumbnails only inside a contiguous run."""
    from adapter import Message
    from full_media import exact_row,media_nodes
    ordered=sorted(recent,key=lambda r:r.get('sort_seq') or 0,reverse=True)
    rows=[r for r in ordered if r.get('type')=='图片']
    if not rows:return None
    start=ordered.index(rows[0])
    rank=0
    seen=set()
    for r in ordered[start:start+40]:
        if r.get('type')!='图片':return None
        other=Message.parse(m.account,m.chat,r)
        if other.sort_seq in seen or other.sender!=m.sender or not other.sender:return None
        seen.add(other.sort_seq)
        if other==m:return rank
        if other.sort_seq<=m.sort_seq:return None
        row,err=exact_row(adapter,other)
        if err:return None
        nodes=media_nodes(adapter,row,'image')
        if not nodes or len(nodes)!=1:return None
        w,h=(int(nodes[0].get('cdnthumb'+k) or 0) for k in ('width','height'))
        if min(w,h)<120 or max(w,h)>min(w,h)*1.5:return None
        if all(abs(round(z*160/min(w,h))-b)<=3 for z,b in zip((w,h),bubble)):rank+=1
    return None


def visible_image_first(kind,bubble,rank,stamp,peer):
    # Rank is relative to the newest edge, not the current viewport.
    return (kind=='image' and len(bubble)==2 and rank is None
            and (peer or bool(stamp and re.fullmatch(r'[0-9]{14}',stamp))))


def image_rejection_detail(nodes,candidate):
    # Only classify a candidate already rejected by original_evidence.
    from full_media import high_spec
    spec=high_spec(nodes,'image')
    if not spec:return 'metadata_conflict'
    return 'hd_size_mismatch' if candidate.stat().st_size!=spec[0] else 'hd_digest_mismatch'


def local_image_budget(remaining,steer,outcome):
    # A same-second save with conflicting content anchors only the vicinity.
    # Do not restart the search at the newest edge on a digest mismatch.
    if remaining is None and steer and outcome=='wrong_content':return 5
    return remaining


def image_scroll_hint(stamp,visible):
    # Never treat a timestamp as identity. Only steer within a short burst.
    if not visible or not all(visible):return None
    try:
        target=datetime.strptime(stamp,'%Y%m%d%H%M%S')
        delta=[(datetime.strptime(t,'%Y%m%d%H%M%S')-target).total_seconds() for t in visible]
    except (ValueError,TypeError):return None
    if all(0<d<=90 for d in delta):return 120
    if all(-90<=d<0 for d in delta):return -120
    return None


def preferred_images(points,rows,observed,stamp):
    # Hints only reorder visible candidates. Collisions never prove identity.
    import hashlib
    keys={(u,v):hashlib.sha256(data).digest() for u,v,data in rows}
    def priority(point):
        known=observed.get(keys[point[:2]])
        return 0 if known==stamp else 1 if not known else 2
    return sorted(points,key=priority),keys


def review_wheel(point,pid,valid,cursor,initial,emit,pause):
    # Only consecutive wheel bursts on the same stationary target are warm.
    warm=False
    def move(delta,times):
        nonlocal warm
        if not valid():return False
        if not warm or cursor()!=point:
            warm=bool(initial(*point,delta,times=times,expect_pid=pid))
            return warm
        for _ in range(times):
            if not valid() or cursor()!=point:return False
            emit(delta)
            pause(.05)
        return True
    return move


def rejected_image_key(frame,point):
    # Local to one message, including its one permitted focus retry.
    import hashlib
    return point,frame.shape,hashlib.sha256(frame.tobytes()).digest()


def visual_review(guard,ui,hwnd,pid,path,kind,newer=False,context=None,plan=None,export=None,bubble=None,rank=None,stamp=None,rejected=None):
    import time,ctypes,win32gui,win32api,numpy as np
    from PIL import ImageGrab
    from wechatauto.moment import _send_scroll
    if not path and not bubble and (not context or 0 not in context):return 'ambiguous'
    if not ui._force_foreground(hwnd):return 'not_ready'
    time.sleep(.2)
    x,y=win32gui.ClientToScreen(hwnd,(0,0))
    _,_,w,h=win32gui.GetClientRect(hwnd)
    scale=ctypes.windll.user32.GetDpiForWindow(hwnd)/96
    if not 1<=scale<=2 or h<500*scale:return 'not_ready'
    def owns(p):
        return win32gui.GetAncestor(win32gui.WindowFromPoint(p),2)==hwnd
    def active():
        return (win32gui.GetForegroundWindow()==hwnd and ui._pid_from_hwnd(hwnd)==pid
                and win32gui.ClientToScreen(hwnd,(0,0))==(x,y) and win32gui.GetClientRect(hwnd)==(0,0,w,h))
    if not active():return 'not_ready'
    header=ImageGrab.grab((x,y,x+w,y+round(80*scale)),all_screens=True)
    left=review_header(header,guard.title,scale)
    if left is None and getattr(ui,'wmf_verified',False) and ui.current_chat()==guard.title:
        listing=ui._message_list()
        if listing and listing.ProcessId==pid:
            edge=listing.BoundingRectangle.left-x
            if 100*scale<edge<w-340*scale:left=edge
    if left is None:
        guard.metrics['review_header_unconfirmed']+=1
        return 'not_ready'
    top=round(80*scale);bottom=h-round(146*scale)
    start=left+round(58*scale)
    title=header.crop((left,round(32*scale),left+round(230*scale),top)).tobytes()
    wheel=(x+w-round(54*scale),y+(top+bottom)//2)
    def grab(full=False):
        if not active() or not owns(wheel) or win32api.GetAsyncKeyState(27)<0:return None
        im=ImageGrab.grab((x+left,y,x+w,y+bottom),all_screens=True)
        if im.crop((0,round(32*scale),round(230*scale),top)).tobytes()!=title:return None
        return np.asarray(im)[top:,0 if full else start-left:-round(12*scale)]
    if context:
        def move(sign):
            if not active() or not owns(wheel):return False
            ok=_send_scroll(*wheel,sign*120,times=3 if bottom-top>=330*scale else 2,expect_pid=pid)
            time.sleep(.28)
            return ok
        pt=context_scroll(lambda:grab(True),move,context_patterns(context,scale),scale,newer,time.monotonic()+78)
        if not pt:return 'ambiguous'
        point=(x+left+pt[0],y+top+pt[1])
        if not active() or not owns(point):return 'not_ready'
        win32api.SetCursorPos(point)
        if plan and context[0][0]=='forward' and scale==1:
            try:
                state=follow(hwnd,pid,point,plan,lambda:grab(True))
            except Exception:
                return 'detail_unconfirmed'
            return 'detail' if state=='point' else 'detail_unconfirmed'
        return 'context' 
    def wheel_ready():
        return (not guard.cancelled() and win32api.GetAsyncKeyState(27)>=0 and active()
                and owns(wheel) and ui.current_chat()==guard.title)
    def burst(delta,times):
        return _send_scroll(*wheel,delta,times=times,expect_pid=pid)
    if kind=='image' and export and getattr(ui,'wmf_verified',False) and not getattr(ui,'wmf_rendered',False):
        burst=review_wheel(wheel,pid,wheel_ready,win32api.GetCursorPos,_send_scroll,
                           lambda d:win32api.mouse_event(0x0800,0,0,d,0),time.sleep)
    if bubble:
        if scale!=1 or not export:return 'uncertain'
        album=len(bubble)==3
        older_album=album and rank is not None
        peer_image=kind=='image' and not album and getattr(guard.rule,'forward_peer',False)
        limit=time.monotonic()+(12 if album and not older_album else 105 if kind=='video' or peer_image else 48)
        previous=None
        direction=-120
        guided=False
        nearby=None
        tracker=ImagePositions()
        attempts=0
        for _ in range(150 if kind=='video' else 90):
            frame=grab(True)
            if frame is None or guard.cancelled():return 'not_ready'
            if time.monotonic()>limit:break
            if previous is not None and np.array_equal(frame,previous):
                if direction>0 or (album and not older_album):break
                direction=120
            # An unranked image may already be fully visible. The save dialog
            # timestamp and message digest still decide whether it is usable.
            visible_first=previous is None and visible_image_first(kind,bubble,rank,stamp,peer_image)
            points=bubble_points(frame,bubble) if guided or visible_first or (album and not older_album) or direction>0 else []
            rows=[(u,v,frame[v-40:v+40,u-40:u+40].tobytes()) for u,v in points]
            candidates=tracker.update(rows,toward_newer=guided and direction<0)
            hints=stamp and kind=='image' and not album and not peer_image
            if hints:
                candidates,keys=preferred_images(candidates,rows,guard.image_times,stamp)
            if visible_first and candidates:guard.metrics['image_visible_candidates']+=len(candidates)
            steer=hints and rank is None and (previous is None or guided)
            if steer and previous is None and image_scroll_hint(stamp,[guard.image_times.get(k) for k in keys.values()]):
                # The prior confirmed save is still visible. Defer it only on
                # this first frame, and verify every new candidate normally.
                candidates=[]
                guard.metrics['image_prior_view_deferred']+=1
            for u,v,index in candidates:
                if rank is not None and index<rank:continue
                point=x+left+u,y+top+v
                if rejected is not None:
                    rejection=rejected_image_key(frame,point)
                    if rejection in rejected:
                        guard.metrics['image_repeat_position_skipped']+=1
                        continue
                def stable():
                    now=grab(True)
                    if now is None or not owns(point):return False
                    if album or kind=='video':return (u,v) in bubble_points(now,bubble)
                    return np.array_equal(frame[v-40:v+40,u-40:u+40],now[v-40:v+40,u-40:u+40])
                time.sleep(.15)
                if not stable():return 'not_ready'
                if hints:
                    # Never bypass the live filename, content or focus checks.
                    key=keys[u,v]
                    def observe(value):
                        if len(guard.image_times)>=128:guard.image_times.clear()
                        previous=guard.image_times.setdefault(key,value)
                        if previous!=value:guard.image_times[key]=None
                    result=export(point,stable,observe)
                else:
                    result=export(point,stable)
                if result in ('wrong_time','wrong_content') and kind=='image':
                    nearby=local_image_budget(nearby,hints and rank is None,result)
                    guard.metrics['image_candidate_'+result]+=1
                    if rejected is not None:rejected.add(rejection)
                attempts+=1
                retryable=result in ('wrong_time','wrong_content') or (kind=='video' and result=='no_button')
                if album or not retryable or attempts>=(12 if peer_image else 8 if kind=='video' else 4):return result
                if not active():return 'focus'
            previous=frame
            if not active() or not owns(wheel):return 'not_ready'
            if steer:
                hint=image_scroll_hint(stamp,[guard.image_times.get(k) for k in keys.values()])
                if hint and (not guided or hint==direction):
                    guided=True
                    direction=hint
            if nearby is not None:
                if nearby==0:
                    guard.metrics['image_nearby_exhausted']+=1
                    return 'uncertain'
                if not guided:
                    direction=-120 if newer else 120
                    guided=True
                nearby-=1
            if guided:guard.metrics['image_guided_scroll']+=1
            if not burst(direction,2 if guided or direction>0 else 5):return 'not_ready'
            time.sleep(.30)
        return 'uncertain'
    template=review_template(path,kind,scale)
    if template is None:return 'uncertain'
    threshold={'image':.89,'video':.82,'card':.90}[kind]
    deadline=time.monotonic()+(85 if export else 55)
    previous=None
    direction=-120 if newer else 120
    reversed_once=False
    skipped=None
    attempts=0
    for step in range(70 if export else 46):
        frame=grab()
        if frame is None:return 'not_ready'
        if time.monotonic()>deadline:break
        score,pt=review_score(frame,template,kind)
        if not pt or score<threshold:skipped=None
        overlap=skipped and pt and abs(pt[0]-skipped[0])<=2 and 0<=(pt[1]-skipped[1])*(1 if direction>0 else -1)<=180
        if overlap:skipped=pt
        if pt and score>=threshold and not overlap and rejected is not None:
            rejection=rejected_image_key(frame,(x+start+pt[0],y+top+pt[1]))
            if rejection in rejected:
                guard.metrics['image_repeat_position_skipped']+=1
                overlap=True
        if pt and score>=threshold and not overlap:
            time.sleep(.16)
            again=grab()
            if again is None:return 'not_ready'
            check,same=review_score(again,template,kind)
            if same!=pt or check<threshold:return 'uncertain'
            point=(x+start+pt[0],y+top+pt[1])
            if not active() or not owns(point):return 'not_ready'
            if export:
                def stable():
                    latest=grab()
                    if latest is None or not owns(point):return False
                    score,now=review_score(latest,template,kind)
                    return now==pt and score>=threshold
                state=export(point,stable)
                attempts+=1
                if state not in ('wrong_time','wrong_content') or attempts>=5:return state
                if rejected is not None:rejected.add(rejection)
                skipped=pt
            else:
                win32api.SetCursorPos(point)
                return 'visual'
        if step==(69 if export else 45):break
        if previous is not None and np.array_equal(frame,previous):
            if reversed_once:break
            direction=-direction
            reversed_once=True
        previous=frame
        if not active() or not owns(wheel):return 'not_ready'
        if not burst(direction,2 if step<6 else 3):return 'not_ready'
        time.sleep(.24)
    return 'uncertain'


def locate_review(guard,key,source,get_path,previous_seq=None,get_context=None,*,pending_review=False):
    """Existing verified group only. Open only verified history cards. Never click attachments."""
    import time,win32api,win32gui
    if not guard.title:return 'not_ready'
    ui=guard.current(visual=True)
    if not ui:return 'not_ready'
    hwnd=ui._wechat_hwnds()[0];pid=ui._pid_from_hwnd(hwnd)
    kinds={'图片':'image','文本':'text','视频':'video','文件':'card','文件/链接/卡片':'card'}
    history_rows=list(reversed(call(guard.a.db.get_messages,guard.rule.chat,limit=400)))
    rows=[r for r in history_rows if r.get('type') in kinds]
    hits=[i for i,r in enumerate(rows) if (r.get('shard'),r.get('local_id'),r.get('sort_seq'))==key]
    if len(hits)!=1:return 'outside'
    target=hits[0];row=rows[target]
    if (not source.get('create_time') or row.get('create_time')!=source['create_time']
        or (source.get('sender') and row.get('sender_username')!=source['sender'])
        or kinds[row['type']]!={'image':'image','video':'video','file':'card','file_candidate':'card'}.get(source.get('kind'))):
        return 'uncertain'
    if pending_review and source.get('kind')=='video':
        from adapter import Message
        if not getattr(ui,'wmf_verified',False):return 'not_ready'
        m=Message(guard.rule.account,guard.rule.chat,*key,'video',source.get('sender'),source['create_time'])
        if not ui._force_foreground(hwnd):return 'not_ready'
        state=guard.history_video(ui,m,list(reversed(history_rows)),None,None,None,lambda _:None,locate_only=True)
        return 'video_history' if state=='point' else 'not_ready' if state=='focus' else 'ambiguous'
    path=get_path()
    if ui._win is None or not path:
        newer=key[2]>int(previous_seq) if isinstance(previous_seq,str) and re.fullmatch('[0-9]{1,20}',previous_seq) else target>=len(rows)-6
        context=get_context(history_rows,history_rows.index(row)) if not path and get_context else None
        return visual_review(guard,ui,hwnd,pid,path,kinds[row['type']],newer,context,forward_plan(source))
    history=[(kinds[r['type']],(r.get('content') or '').strip() if r['type']=='文本' else '') for r in rows]
    def ready():
        return (win32gui.GetForegroundWindow()==hwnd and ui._wechat_hwnds()==[hwnd]
                and ui._pid_from_hwnd(hwnd)==pid and ui.current_chat()==guard.title)
    ui._force_foreground(hwnd)
    deadline=time.monotonic()+8
    previous=None
    for attempt in range(7):
        if not ready() or time.monotonic()>deadline:return 'not_ready'
        lst=ui._message_list()
        if not lst:return 'not_ready'
        screen,controls=review_visible(lst)
        index=review_alignment(screen,history,target)
        if index is None or index==previous:return 'uncertain'
        if 0<=index<len(screen):
            time.sleep(.15)
            if not ready():return 'not_ready'
            again,controls=review_visible(lst)
            if again!=screen:return 'uncertain'
            rect=controls[index].BoundingRectangle
            point=((rect.left+rect.right)//2,(rect.top+rect.bottom)//2)
            if not ready() or ui._pid_from_hwnd(win32gui.WindowFromPoint(point))!=pid:return 'not_ready'
            win32api.SetCursorPos(point)
            return 'found'
        if attempt==6 or not ready():break
        previous=index
        delta=index if index<0 else index-len(screen)+1
        direction,count=guard.a.media._plan_scroll(delta,max_notches=3)
        if not guard.a.media._scroll_list(lst,direction,count,ui,hwnd,pid):break
        time.sleep(.35)
    return 'uncertain'

def video_label_matches(text,size):
    import unicodedata
    label=unicodedata.normalize('NFKC',text).replace(' ','').replace(',','.')
    # OCR sometimes renders the single decimal zero as an uppercase O.
    match=re.search(r'原.*?[(](\d+\.[0-9O])MB?[)]',label,re.I)
    return bool(match and abs(float(match[1].upper().replace('O','0'))-size/1048576)<.051)


def original_video_button(viewer,size):
    import cv2,numpy as np,win32gui as g
    from PIL import Image,ImageGrab,ImageDraw,ImageFont
    from wechatauto.guia import ScreenOCR
    x,y,right,bottom=g.GetWindowRect(viewer)
    if right-x<540 or bottom-y<200:return None
    left=x+(right-x)//2
    strip=ImageGrab.grab((left,y,right,y+42),all_screens=True)
    ref=Image.new('L',(100,24))
    ImageDraw.Draw(ref).text((0,0),'原视频',fill=255,font=ImageFont.truetype('msyh.ttc',12))
    ref=np.asarray(ref.crop(ref.getbbox()))
    scores=abs(cv2.matchTemplate(np.asarray(strip.convert('L')),ref,cv2.TM_CCOEFF_NORMED))
    _,q,_,(u,v)=cv2.minMaxLoc(scores)
    if q<.85 or not 10<=v<=18 or np.count_nonzero(scores>.85)!=1:return None
    # Keep size OCR local to the unique label, including wide landscape viewers.
    strip=strip.crop((max(0,u-45),0,min(strip.width,u+145),42))
    from PIL import ImageOps
    mono=ImageOps.autocontrast(strip.convert('L'))
    if np.median(np.asarray(mono))<128:mono=ImageOps.invert(mono)
    for source,zoom in ((strip,2),(strip,3),(mono,4),(mono,6),(mono,3)):
        frame=source.resize((source.width*zoom,42*zoom),Image.Resampling.LANCZOS) if source is mono else source.resize((source.width*zoom,42*zoom))
        for line in ScreenOCR.recognize(frame.convert('RGB')):
            if video_label_matches(line[0],size):
                return left+u+12,y+v+5
    return None


def video_wait_seconds(size):
    # Bound a single download even when WeChat keeps the viewer open offline.
    return min(90,18+size//(2*1024**2))


def history_step(height,edge,labels,target,previous,limit):
    if edge:return (120 if edge>0 else -120),1,previous,limit
    stamps=[]
    for label in labels:
        match=re.search(r'(\d{4})年(\d{1,2})月(\d{1,2})日\s+(\d{1,2}):(\d\d)\s*$',label)
        if match:stamps.append(tuple(map(int,match.groups())))
    direction=-1
    if stamps and max(stamps)<target:direction=1
    if previous and previous!=direction:limit=max(2,limit//2)
    near=not stamps or min(stamps)<=target<=max(stamps)
    count=min(limit,max(1,height//130)) if near else limit
    return 120*direction,count,direction,limit


def video_row_state(label,seconds,created=None):
    """Read only WeChat's video list-item label, never free text in a chat."""
    match=re.fullmatch(r'视频\s*(下载|过期)?\s*(\d+):([0-5]\d)(?:\s+(\d{4})年(\d{1,2})月(\d{1,2})日\s+(\d{1,2}):(\d\d))?',label.strip())
    if not match or seconds<=0 or int(match[2])*60+int(match[3])!=seconds:return None
    if created is not None:
        t=datetime.fromtimestamp(created,ZONE)
        if not match[4] or tuple(map(int,match.groups()[3:]))!=(t.year,t.month,t.day,t.hour,t.minute):return None
    elif match[4]:return None
    return {'过期':'expired','下载':'download',None:'ready'}[match[1]]


def unique_video_time(adapter,m,recent):
    from full_media import media_nodes
    matching=[r for r in recent if r.get('type')=='视频' and r.get('create_time',0)//60==m.create_time//60]
    if not matching or (len(recent)>=400 and recent[-1].get('create_time',0)//60>=m.create_time//60):return None
    durations={}
    for row in matching:
        nodes=media_nodes(adapter,row,'video')
        if not nodes or len(nodes)!=1 or not str(nodes[0].get('playlength','')).isdigit():return None
        durations.setdefault(int(nodes[0].get('playlength')),[]).append((row.get('shard'),row.get('local_id'),row.get('sort_seq')))
    return next((n for n,keys in durations.items() if n>0 and keys==[(m.shard,m.local_id,m.sort_seq)]),None)


def video_landed(path,size,expected):
    """A full-size placeholder is not a completed transfer."""
    import hashlib
    from target_publish import checked
    try:
        if not checked(path).is_file() or path.stat().st_size!=size:return False
        with path.open('rb') as f:
            if not expected:return False
            return hashlib.file_digest(f,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()==expected
    except OSError:return False


def preview_raw_expired(viewer,pid,front):
    # The toast lives inside the video player, not the separate expired-message dialog.
    try:
        import uiautomation as auto
        if not front(viewer):return False
        ctrl=auto.ControlFromHandle(viewer)
        if ctrl.ProcessId!=pid or ctrl.ClassName!='mmui::PreviewWindow':return False
        for n,_ in auto.WalkControl(ctrl,maxDepth=8):
            if n.ProcessId==pid and n.Name.strip()=='原视频已过期':
                return bool(front(viewer))
    except Exception:
        # UIA can vanish while WeChat replaces the viewer. Never infer expiry.
        return False
    return False


def expiry_notice(lines):
    # Never infer expiry from a failed open, a thumbnail icon or chat text.
    text=[''.join(line.split()) for line in lines if line.strip()]
    return text==['视频过期或已被删除','我知道了']


def video_dialog(hwnd,pid,cancelled):
    """Only the new, owned, foreground WeChat notice. Leave all other dialogs alone."""
    import win32gui as g,win32process,time,win32api
    from PIL import ImageGrab
    from wechatauto.guia import ScreenOCR
    dialog=g.GetForegroundWindow()
    def valid():
        return (dialog and dialog!=hwnd and not cancelled() and win32api.GetAsyncKeyState(27)>=0
                and g.GetForegroundWindow()==dialog and g.GetWindow(dialog,4)==hwnd
                and g.IsWindowVisible(dialog) and win32process.GetWindowThreadProcessId(dialog)[1]==pid
                and win32process.GetWindowThreadProcessId(hwnd)[1]==pid
                and g.GetWindowText(dialog) not in ('图片和视频','加载聊天记录','导入聊天记录'))
    if not valid():return False
    import uiautomation as auto
    # Prefer the exact native control pair. No interaction with import or login prompts.
    if g.GetWindowText(dialog) not in ('Weixin','微信','WeChat',''):return False
    ctrl=auto.ControlFromHandle(dialog)
    controls=[n for n,_ in auto.WalkControl(ctrl,maxDepth=6) if n.ProcessId==pid]
    buttons=[n for n in controls if n.ControlTypeName=='ButtonControl']
    labels=[n.Name for n in controls if n.ControlTypeName=='TextControl' and n.Name and n.Name!='我知道了']
    if len(buttons)==1 and expiry_notice(labels+[buttons[0].Name]) and valid():
        g.PostMessage(dialog,16,0,0)
        return True
    if buttons or labels:return False
    bounds=g.GetWindowRect(dialog)
    x,y,x2,y2=bounds
    if not (240<=x2-x<=760 and 110<=y2-y<=480):return False
    for zoom in (2,3):
        if not valid() or g.GetWindowRect(dialog)!=bounds:return False
        frame=ImageGrab.grab(bounds,all_screens=True)
        lines=ScreenOCR.recognize(frame.resize((frame.width*zoom,frame.height*zoom)))
        if not expiry_notice([line[0] for line in lines]):return False
        time.sleep(.12)
    if not valid():return False
    g.PostMessage(dialog,16,0,0)
    return True


def video_open_once(target,size,open_viewer,active,cancelled,mark,expected=None):
    """Allow one verified reopen within a single collection, including albums."""
    import time
    from target_publish import checked
    ordinary=checked(target.with_name(target.name.removesuffix('_raw.mp4')+'.mp4'))
    cold=not ordinary.exists()
    if cancelled():return 'cancelled'
    result=open_viewer()
    if not cold or result not in ('no_viewer','no_button'):return result
    deadline=time.monotonic()+min(30,video_wait_seconds(size))
    previous=None
    while time.monotonic()<deadline:
        if cancelled():return 'cancelled'
        if video_landed(target,size,expected):return 'landed'
        try:
            stat=checked(ordinary).stat()
        except FileNotFoundError:
            previous=None
        else:
            signature=(stat.st_size,stat.st_mtime_ns)
            if stat.st_size and signature==previous and ordinary.is_file():
                if not active() or cancelled():return 'focus'
                mark('retry')
                return open_viewer()
            previous=signature
        time.sleep(.6)
    return result


def native_save(hwnd,pid,point,active,dest,cancelled,stamp,step,*,album=None,video=None,observe=None):
    """Address only a newly opened WeChat viewer and its own Save dialog."""
    import win32gui as g,win32api as a,win32process as proc,time
    def owned(h):
        return h and g.IsWindow(h) and proc.GetWindowThreadProcessId(h)[1]==pid
    def windows():
        found=set()
        def add(h,_):
            if owned(h) and g.IsWindowVisible(h):found.add(h)
            return True
        g.EnumWindows(add,None)
        return found
    def wait(test,seconds=4):
        end=time.monotonic()+seconds
        while time.monotonic()<end:
            if cancelled() or a.GetAsyncKeyState(27)<0:return None
            result=test()
            if result:return result
            time.sleep(.1)
    def front(h):
        return owned(h) and g.GetForegroundWindow()==h and not cancelled()
    before=windows()
    if any(g.GetWindowText(h)=='图片和视频' for h in before):return 'busy'
    child=g.WindowFromPoint(point)
    if not owned(child) or not active() or not front(hwnd) or g.WindowFromPoint(point)!=child:return 'focus'
    u,v=g.ScreenToClient(child,point)
    for msg,flag in ((513,1),(514,0)):
        g.SendMessageTimeout(child,msg,flag,(v<<16)|u,2,500)
    def new(title):
        h=g.GetForegroundWindow()
        return h if h not in before and owned(h) and g.GetWindowText(h)==title else None
    viewer=wait(lambda:new('图片和视频'))
    if not viewer:return 'no_viewer'
    dialog=None
    try:
        time.sleep(.65)
        if not front(viewer) or any(a.GetAsyncKeyState(k)<0 for k in (16,17,18,91,92)):return 'focus'
        if album:
            count,back=album
            for key in [39]*(count-1)+[37]*back:
                if not front(viewer) or a.GetAsyncKeyState(27)<0:return 'focus'
                a.keybd_event(key,0,1,0)
                a.keybd_event(key,0,3,0)
                time.sleep(.55)
            time.sleep(.75)
            if not front(viewer):return 'focus'
        if video:
            target,size,expected=video
            def landed():return video_landed(target,size,expected)
            if landed():return 'landed'
            if target.name.endswith(".mp4") and not target.name.endswith("_raw.mp4"):
                return "landed" if wait(landed,video_wait_seconds(size)) else "timeout"
            # The button can appear after the ordinary stream finishes loading.
            button=wait(lambda:front(viewer) and not landed() and original_video_button(viewer,size),4)
            if landed():return 'landed'
            if not button or not front(viewer) or original_video_button(viewer,size)!=button:return 'no_button'
            child=g.WindowFromPoint(button)
            if not front(viewer) or g.GetAncestor(child,2)!=viewer or not owned(child):return 'focus'
            u,v=g.ScreenToClient(child,button)
            for msg,flag in ((513,1),(514,0)):
                g.SendMessageTimeout(child,msg,flag,(v<<16)|u,2,500)
            started=time.monotonic()
            def outcome():
                if landed():return 'landed'
                if time.monotonic()-started<4 and preview_raw_expired(viewer,pid,front):
                    return 'landed' if landed() else 'raw_expired'
            return wait(outcome,video_wait_seconds(size)) or 'timeout'
        if step:
            key=39 if step==1 else 37
            a.keybd_event(key,0,1,0)
            a.keybd_event(key,0,3,0)
            time.sleep(.8)
            if not front(viewer):return 'focus'
        a.keybd_event(17,0,0,0)
        try:
            if front(viewer):
                a.keybd_event(83,0,0,0)
                a.keybd_event(83,0,2,0)
        finally:a.keybd_event(17,0,2,0)
        dialog=wait(lambda:new('保存'))
        if not dialog:return 'no_dialog'
        if g.GetClassName(dialog)!='#32770' or g.GetAncestor(dialog,3)!=g.GetAncestor(viewer,3):return 'owner'
        edits=[]
        def edit(h,_):
            if g.GetDlgCtrlID(h)==1001 and g.GetClassName(h)=='Edit' and g.IsWindowVisible(h):edits.append(h)
            return True
        time.sleep(.35)
        g.EnumChildWindows(dialog,edit,None)
        if len(edits)!=1 or not front(dialog):return 'no_edit'
        field=edits[0]
        if dest.exists() or not dest.is_absolute():return 'collision'
        import ctypes
        buf=ctypes.create_unicode_buffer(32768)
        send=ctypes.windll.user32.SendMessageTimeoutW
        if not send(field,13,len(buf),buf,2,1000,None):return 'filename'
        if observe:
            match=re.match(r'^微信图片_([0-9]{14})(?:_|\.)',buf.value)
            if match:observe(match[1])
        if not re.match(r'^微信图片_'+stamp+r'(?:_|\.)',buf.value):return 'wrong_time'
        if not send(field,12,0,ctypes.c_wchar_p(str(dest)),2,1000,None):return 'filename'
        if not send(field,13,len(buf),buf,2,1000,None):return 'filename'
        if not front(dialog) or buf.value!=str(dest):return 'filename'
        g.PostMessage(dialog,273,1,g.GetDlgItem(dialog,1))
        if not wait(lambda:dest.is_file() and not g.IsWindowVisible(dialog),10):return 'timeout'
        return 'saved'
    finally:
        if dialog and front(dialog) and g.GetWindow(dialog,4)==viewer:
            g.PostMessage(dialog,273,2,0)
        if dialog and owned(viewer):
            wait(lambda:not g.IsWindowVisible(dialog) and front(viewer),3)
        if front(viewer) and g.GetWindowText(viewer)=='图片和视频':
            g.PostMessage(viewer,16,0,0)
            wait(lambda:not g.IsWindowVisible(viewer) and front(hwnd),3)


_IMAGE_STAGES={31:'provider',32:'database',33:'account',34:'reader',35:'download',36:'artifact',37:'warning',38:'io',39:'type',40:'runtime',41:'lookup',42:'image_key'}

def image_job():
    # Only fixed exit codes cross the worker boundary. Do not log provider errors.
    phase=31
    try:
        import json
        request=json.load(sys.stdin)
        account,wxid,chat,local_id,folder,tier,shard,native,work,session=request
        dbtype,_,reader,source=rm.provider_api()
        with diagnostic_scope([],source),quiet_upstream():
            phase=32
            db=call(dbtype,account=account,workdir=session or work)
            phase=33
            Adapter(account,db).verify_account(wxid)
            phase=34
            media=call(local_image_reader(reader),db,save_dir=folder,image_key_scan_timeout=5)
            phase=35
            read=media.download_native_mid if native else media.download_image
            def read_local(*args,**kwargs):
                nonlocal phase
                try:return read(*args,**kwargs)
                except OSError:
                    phase=38
                    raise
                except TypeError:
                    phase=39
                    raise
                except RuntimeError as exc:
                    # Only the fixed provider category crosses the worker boundary.
                    phase=42 if str(exc).startswith('无法获取图片 AES 密钥：') else 40
                    raise
                except LookupError:
                    phase=41
                    raise
            read_local.__name__=getattr(read,'__name__','other')
            try:result=call(read_local,chat,local_id,save_dir=folder,tier=tier,shard=shard)
            except AdapterError as exc:
                if str(exc)=='UPSTREAM_WARNING':return 37
                raise
            if not result:return 2
            phase=36
            from full_media import safe_artifact
            path=safe_artifact(result,Path(folder))
            if not path or path.stat().st_nlink!=1:raise AdapterError('UNSAFE_ARTIFACT_PATH')
            Path(work,'result.json').write_text(json.dumps(str(path)),encoding='utf8')
        return 0
    except Exception:
        return phase


class ImageJobs:
    """Isolate blocking local reads. Never pass account identifiers on the command line."""
    def __init__(self,media,account,metrics,timeout=14,*,session=None):
        self.session=session
        self.media,self.account,self.metrics,self.timeout=media,account,metrics,timeout

    def __getattr__(self,name):
        return getattr(self.media,name)

    def download_native_mid(self,*args,**kwargs):
        return self.download_image(*args,native=True,**kwargs)

    def download_image(self,chat,local_id,*,save_dir,tier,shard,native=False):
        import json
        folder=str(Path(save_dir).resolve())
        with tempfile.TemporaryDirectory(prefix='wmf-image-') as work:
            data=[self.account['account'],self.account['wxid'],chat,local_id,folder,tier,shard,native,work,self.session]
            cmd=[sys.executable,'-I','-B','-c',
                 'import sys;sys.path.insert(0,sys.argv[1]);import scan_cli;sys.exit(scan_cli.image_job())',
                 str(Path(__file__).resolve().parent)]
            import time
            started=time.monotonic()
            try:
                proc=subprocess.run(cmd,input=json.dumps(data).encode('ascii'),timeout=self.timeout,
                    env=rm.safe_env(),stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            except subprocess.TimeoutExpired:
                self.metrics['image_read_timeout']+=1
                raise AdapterError('IMAGE_READ_TIMEOUT') from None
            finally:
                self.metrics['image_worker_ms']+=round(1000*(time.monotonic()-started))
            if proc.returncode==2:return None
            if proc.returncode:
                self.metrics['image_worker_'+_IMAGE_STAGES.get(proc.returncode,'unexpected')+'_failed']+=1
                raise AdapterError('IMAGE_KEY_UNAVAILABLE' if proc.returncode==42 else 'UPSTREAM_CALL_FAILED')
            return json.loads(Path(work,'result.json').read_text(encoding='utf8'))


def group_result(rows,title):
    section=False
    matches=[]
    for cell in rows:
        if cell.ClassName=='mmui::XTableCell':
            section=cell.Name in ('群聊','最常使用')
        elif section and cell.ClassName=='mmui::SearchContentCellView' and cell.Name==title:
            matches.append(cell)
    return matches[0] if len(matches)==1 else None


def group_query(title):
    parts=re.findall(r'[\u4e00-\u9fffA-Za-z0-9]{3,}',title)
    return max(parts,key=len,default='')[:24]


def visible_group_row(image,title):
    """WeChat 4.2, 96 DPI only. Never type into an unidentified window."""
    import cv2,numpy as np
    from PIL import Image,ImageDraw,ImageFont,ImageOps
    from wechatauto.guia import ScreenOCR
    if not re.fullmatch(r'[\u4e00-\u9fffA-Za-z0-9]{3,8}',title):return None
    if image.width<740 or image.height<500:return None
    strip=image.crop((108,80,245,image.height-10)).convert('L')
    ref=Image.new('L',(135,28))
    ImageDraw.Draw(ref).text((0,0),title,fill=255,font=ImageFont.truetype('msyh.ttc',14))
    ref=np.asarray(ref.crop(ref.getbbox()))
    scores=abs(cv2.matchTemplate(np.asarray(strip),ref,cv2.TM_CCOEFF_NORMED))
    _,score,_,(x,y)=cv2.minMaxLoc(scores)
    if score<.92 or np.count_nonzero(scores>.86)!=1 or not 8<=x<=12 or y<7 or y+20>strip.height:return None
    box=strip.crop((x-8,y-7,x+117,y+20))
    if np.median(np.asarray(box))<128:box=ImageOps.invert(box)
    for threshold in (65,85,95,115,155):
        mask=box.point(lambda v:255 if v>threshold else 0)
        padded=ImageOps.expand(mask,10,255).resize((435,141)).convert('RGB')
        words=ScreenOCR.recognize(padded)
        if len(words)==1 and words[0][0]==title:return (108+x+8,80+y+6)
    return None


def rendered_route(ui,title,active,owns,*,select=False):
    import ctypes,time,win32gui as g
    from PIL import ImageGrab
    h=ui.wmf_handle
    if ctypes.windll.user32.GetDpiForWindow(h)!=96:return False
    x,y=g.ClientToScreen(h,(0,0))
    _,_,w,k=g.GetClientRect(h)
    def snap():
        if (not active() or ui._candidate_hwnds()!=[h] or g.ClientToScreen(h,(0,0))!=(x,y)
                or g.GetClientRect(h)!=(0,0,w,k)):return None
        return ImageGrab.grab((x,y,x+w,y+k),all_screens=True)
    image=snap()
    if image is None:return False
    if review_header(image,title,1) is None:
        if not select:return False
        point=visible_group_row(image,title)
        if not point:return False
        time.sleep(.22)
        again=snap()
        if again is None or visible_group_row(again,title)!=point:return False
        u,v=point
        if not owns() or not active() or g.WindowFromPoint((x+u,y+v))!=h:return False
        for msg,flag in ((513,1),(514,0)):
            g.SendMessageTimeout(h,msg,flag,(v<<16)|u,2,500)
        time.sleep(.65)
    final=snap()
    return final is not None and review_header(final,title,1) is not None and active() and owns()


def session_target(listing,title,pid):
    if (listing.ProcessId!=pid or listing.AutomationId!='session_list' or
        listing.ControlTypeName!='ListControl' or listing.ClassName!='mmui::XTableView'):return None
    hits=[n for n in listing.GetChildren() if n.ProcessId==pid and
          n.ControlTypeName=='ListItemControl' and n.ClassName=='mmui::ChatSessionCell' and
          n.AutomationId=='session_item_'+title and n.Name.split('\n',1)[0].rstrip('\r')==title]
    return hits[0] if len(hits)==1 else None


def leave_article(ui,c,pid,title,active,owns,metrics):
    import time,win32gui as g,uiautomation as auto
    h=ui.wmf_handle
    def controls():
        nav=[];lists=[];public=False
        for n,_ in auto.WalkControl(c,maxDepth=22):
            if n.ProcessId!=pid:continue
            if n.ClassName=='mmui::XTabBarItem' and n.ControlTypeName=='ButtonControl' and n.Name=='微信':nav.append(n)
            elif n.AutomationId=='session_list':lists.append(n)
            elif n.ClassName=='mmui::XTextView' and n.Name=='公众号' and n.AutomationId.endswith('.big_title_line_h_view.current_chat_name_label'):public=True
        return nav,lists,public
    def point(node,area):
        r=node.BoundingRectangle
        x,y=(r.left+r.right)//2,(r.top+r.bottom)//2
        if (r.right>r.left and r.bottom>r.top and area.left<=x<area.right and area.top<=y<area.bottom and
            g.GetAncestor(g.WindowFromPoint((x,y)),2)==h):return x,y
    nav,lists,public=controls()
    if public:
        if len(nav)!=1 or not active() or not owns():return False
        if not point(nav[0],c.BoundingRectangle) or not active():return False
        nav[0].Click()
        metrics['article_return']+=1
        time.sleep(.55)
        if not active():return False
        _,lists,still_public=controls()
        if not still_public:return False
    if len(lists)!=1:return None
    listing=lists[0]
    from wechatauto.moment import _send_scroll
    import win32api
    end=time.monotonic()+15
    previous=None
    direction=1
    for turn in range(25):
        if not active() or win32api.GetAsyncKeyState(27)<0:return False
        area=listing.BoundingRectangle
        hit=session_target(listing,title,pid)
        pt=point(hit,area) if hit else None
        if pt:break
        if turn==0:metrics['session_offscreen']+=1
        if time.monotonic()>end:return None
        rows=listing.GetChildren()
        marker=tuple((n.AutomationId,n.BoundingRectangle.top) for n in rows if n.ClassName=='mmui::ChatSessionCell')
        if not marker:return None
        if previous==marker or (direction==1 and turn>=8):
            if direction<0:return None
            direction=-1
        previous=marker
        wheel=point(listing,c.BoundingRectangle)
        if not wheel or not active() or not owns():return False
        if not _send_scroll(*wheel,direction*120,times=3,expect_pid=pid):return False
        metrics['session_scroll']+=1
        time.sleep(.3)
    else:return None
    time.sleep(.2)
    hit=session_target(listing,title,pid)
    if not hit or not owns() or not active() or point(hit,listing.BoundingRectangle)!=pt:return False
    hit.Click()
    metrics['article_session_selected' if public else 'session_selected']+=1
    for _ in range(12):
        time.sleep(.15)
        if not active():return False
        if ui.current_chat()==title:return True
    return False


class OriginalFetch:
    """Route only to a verified account and an unambiguous saved group."""
    def __init__(self,adapter,rule,account,accounts,groups,metrics,cancelled,pilot=None):
        self.pilot=pilot
        self.a,self.rule,self.account=adapter,rule,account
        self.metrics,self.cancelled=metrics,cancelled or (lambda:False)
        self.seen=set()
        self.image_times={}
        self.reference_image=None
        self.native_burst=None
        self.routed=None
        names=[g['display_name'] for g in groups if g['chat']==rule.chat]
        self.title=names[0] if accounts.count(account)==1 and len(names)==1 else ''
        if not self.title or self.title==rule.chat or sum(g['display_name'].strip().casefold()==self.title.strip().casefold() for g in groups)!=1:
            self.title=''

    @staticmethod
    def bound_account(base,opened):
        # Inventory includes signed-out accounts. Only the window owner matters.
        roots={p.parent for path in opened for p in Path(path).parents if p.name=='db_storage'}
        return base.is_absolute() and roots=={base}

    def previews(self):
        """Never walk the desktop UIA tree: an unrelated window can block cancellation."""
        import os
        media=self.a.media
        original=media._preview_windows
        if os.name!='nt' or getattr(original,'__module__','')!='wechatauto.media':
            return original(recheck=False)
        import win32gui as g,win32process,uiautomation as auto
        found=[]
        def check(h,_):
            if self.cancelled():return True
            if not g.IsWindowVisible(h):return True
            cls=g.GetClassName(h)
            if 'PreviewWindow' not in cls and not (cls.startswith('Qt') and g.GetWindowText(h).strip() in media._PREVIEW_TITLES):
                return True
            if not media._window_available(h):return True
            pid=win32process.GetWindowThreadProcessId(h)[1]
            ctrl=auto.ControlFromHandle(h)
            if not pid or not ctrl or ctrl.ProcessId!=pid:raise CoreError('PREVIEW_IDENTITY_UNCERTAIN')
            found.append((h,ctrl))
            return True
        g.EnumWindows(check,None)
        if self.cancelled():raise ScanCancelled()
        return found

    def route(self):
        import time,psutil,win32gui as g,win32process,ctypes,uiautomation as auto
        from wechatauto.uia_driver import WeChatUIA
        if not self.title or self.cancelled() or self.rule.account!=self.account['account']:return None
        base=Path(self.a.db.account_dir)
        if not base.is_absolute() or base.name!=self.rule.account:return None
        self.a.verify_account(self.account['wxid'])
        if self.previews():return None
        matches=[]
        def owns(pid):
            return self.bound_account(base,(f.path for f in psutil.Process(pid).open_files()))
        def find(h,_):
            if g.GetClassName(h)=='Qt51514QWindowIcon' and g.GetWindowText(h) in ('微信','Weixin','WeChat'):
                pid=win32process.GetWindowThreadProcessId(h)[1]
                if pid and owns(pid):matches.append((h,pid))
            return True
        g.EnumWindows(find,None)
        if len(matches)!=1:return None
        h,pid=matches[0]
        # Upstream PR 37 binds UIA to the explicit handle and its original PID.
        ui=WeChatUIA(hwnd=h)
        if ui._candidate_hwnds()!=[h]:return None
        c=auto.ControlFromHandle(h)
        if c.ProcessId!=pid or c.ClassName not in ('mmui::MainWindow','Qt51514QWindowIcon') or not g.IsWindowEnabled(h):return None
        if not g.IsWindowVisible(h) or g.IsIconic(h):
            g.ShowWindow(h,9)
            time.sleep(.5)
        if not ui._force_foreground(h):return None
        time.sleep(.2)
        ui._win=c
        ui.wmf_handle=h
        def active():
            return not self.cancelled() and g.GetForegroundWindow()==h and ui._candidate_hwnds()==[h] and ui._pid_from_hwnd(h)==pid
        if c.ClassName=='Qt51514QWindowIcon':
            if not rendered_route(ui,self.title,active,lambda:owns(pid),select=True):return None
            ui.wmf_rendered=True
            self.routed=ui
            return ui
        def panel():
            return next((v for v in c.GetChildren() if v.ClassName=='mmui::SearchContentPopover'),None)
        if not active() or panel():return None
        if ui.current_chat()!=self.title:
            if leave_article(ui,c,pid,self.title,active,lambda:owns(pid),self.metrics) is False:return None
        if ui.current_chat()!=self.title:
            query=group_query(self.title)
            if not query or ctypes.windll.user32.GetDpiForWindow(h)!=96:return None
            from PIL import ImageGrab,Image,ImageDraw,ImageFont
            import cv2,numpy as np
            x,y=g.ClientToScreen(h,(0,0))
            zone=ImageGrab.grab((x+80,y+35,x+180,y+70),all_screens=True).convert('L')
            ref=Image.new('L',(60,24))
            ImageDraw.Draw(ref).text((0,0),'搜索',fill=255,font=ImageFont.truetype('msyh.ttc',12))
            scores=cv2.matchTemplate(np.asarray(zone),np.asarray(ref.crop(ref.getbbox())),cv2.TM_CCOEFF_NORMED)
            _,q,_,(u,v)=cv2.minMaxLoc(abs(scores))
            if q<.90 or not 15<=u<=25 or not 10<=v<=21:return None
            if not active() or not owns(pid) or g.WindowFromPoint((x+156,y+54))!=h:return None
            for msg,flag in ((513,1),(514,0)):
                g.SendMessageTimeout(h,msg,flag,(54<<16)|156,2,500)
            time.sleep(.4)
            pop=panel()
            if not pop or pop.ProcessId!=pid:return None
            def focused():
                f=auto.GetFocusedControl()
                return (active() and f.ProcessId==pid and f.ClassName=='mmui::XValidatorTextEdit'
                        and f.Name=='搜索' and f.ControlTypeName=='EditControl')
            if not focused():return None
            for char in query:
                if not focused():return None
                g.SendMessageTimeout(h,258,ord(char),1,2,500)
            def result():
                return group_result([n for n,_ in auto.WalkControl(pop,maxDepth=7)
                                    if n.ControlTypeName=='ListItemControl'],self.title)
            for _ in range(12):
                time.sleep(.2)
                if not active():return None
                hit=result()
                if hit:break
            if not hit or hit.ProcessId!=pid or not owns(pid) or hit.AutomationId!='search_item_'+self.title:return None
            time.sleep(.2)
            hit=result()
            if not hit or not active() or hit.ProcessId!=pid:return None
            rect=hit.BoundingRectangle
            pt=((rect.left+rect.right)//2,(rect.top+rect.bottom)//2)
            child=g.WindowFromPoint(pt)
            if not child or win32process.GetWindowThreadProcessId(child)[1]!=pid:return None
            if g.GetAncestor(child,2)!=h and child!=pop.NativeWindowHandle:return None
            hit.Click()
            time.sleep(.65)
        if not active() or panel() or ui.current_chat()!=self.title or not owns(pid):return None
        ui.wmf_verified=True
        self.routed=ui
        return ui

    def current(self,visual=False,*,export=False):
        if self.routed and export:
            import win32gui as g
            ui=self.routed
            if getattr(ui,'wmf_rendered',False):
                import psutil
                pid=ui._win.ProcessId
                def active():
                    return not self.cancelled() and g.GetForegroundWindow()==ui.wmf_handle
                def owns():
                    return self.bound_account(Path(self.a.db.account_dir),(f.path for f in psutil.Process(pid).open_files()))
                if not self.previews() and rendered_route(ui,self.title,active,owns):return ui
                return None
            if (g.GetForegroundWindow()==ui.wmf_handle and ui._pid_from_hwnd(ui.wmf_handle)==ui._win.ProcessId
                and ui.current_chat()==self.title and not self.previews()):return ui
            return None
        from wechatauto.uia_driver import WeChatUIA
        ui=WeChatUIA()
        handles=ui._wechat_hwnds()
        import psutil
        base=Path(self.a.db.account_dir)
        if len(handles)!=1:
            if not visual or not export or not handles or base.name!=self.account['account']:return None
            import win32process
            matches=[]
            for h in handles:
                owner=win32process.GetWindowThreadProcessId(h)[1]
                if owner and self.bound_account(base,(f.path for f in psutil.Process(owner).open_files())):
                    matches.append((h,owner))
            if len(matches)!=1 or self.previews():return None
            h,pid=matches[0]
            if ui._pid_from_hwnd(h)!=pid:return None
            ui.wmf_handle=h
            ui._win=None
            return ui
        pid=ui._pid_from_hwnd(handles[0])
        if not pid or base.name!=self.account['account']:return None
        if not self.bound_account(base,(f.path for f in psutil.Process(pid).open_files())):return None
        if visual and export:
            if self.previews():return None
            ui.wmf_handle=handles[0]
            return ui
        if not ui.ensure_window(wake=False,timeout=3):
            if visual and not self.previews():return ui
            return None
        if ui._win.ProcessId!=pid:return None
        if ui.current_chat()!=self.title or ui._wechat_hwnds()!=handles:return None
        if self.previews():return None
        ui.wmf_handle=handles[0]
        ui.wmf_verified=True
        return ui

    def remember_native_success(self,m):
        import time
        self.native_burst=(m,time.monotonic()+60)

    def prefer_native(self,m):
        import time
        if not self.native_burst:return False
        last,until=self.native_burst
        if time.monotonic()>=until:
            self.native_burst=None
            return False
        return bool(last.create_time and m.create_time and m.sender and m.sender==last.sender
                    and (m.account,m.chat)==(last.account,last.chat)==(self.rule.account,self.rule.chat)
                    and m.kind==last.kind=='image' and m.key!=last.key and m.key not in self.seen
                    and abs(m.create_time-last.create_time)<=90 and not self.cancelled())

    def after_image_key_failure(self,m,row,stage):
        from full_media import high_spec,media_nodes
        if m.kind=='image' and high_spec(media_nodes(self.a,row,'image'),'image'):
            self(m,row,stage,native_only=True)

    def __call__(self,m,row,stage,*,native_only=False):
        import time
        def mark(result):
            self.metrics[m.kind+'_fetch_'+result]+=1
        if (m.kind not in ('image','video') or m.kind not in self.rule.kinds
            or m.chat!=self.rule.chat or m.account!=self.account['account']
            or m.key in self.seen or not m.create_time or self.cancelled()):return
        if m.create_time>time.time():return
        self.seen.add(m.key)
        if not self.title:mark('ambiguous');return
        started=time.monotonic()
        try:
            self.a.verify_account(self.account['wxid'])
            from adapter import Message
            recent=call(self.a.db.get_messages,m.chat,limit=400)
            same=[r for r in recent if r.get('local_id')==m.local_id]
            if len(same)!=1 or Message.parse(m.account,m.chat,same[0])!=m:
                mark('identity_uncertain');return
            if self.cancelled():return
            ui=self.current() if not self.routed else None
            visual=False
            if not ui:
                ui=self.current(visual=True,export=True) if self.routed else None
                if not ui:
                    # A minimized viewer is still a live export target. Never
                    # close it or navigate past it on the user's behalf.
                    previews=getattr(self.a.media,'_preview_windows',None)
                    if previews and self.previews():
                        mark('preview_open');return
                    ui=self.route()
                visual=m.kind=='image'
                if not ui and m.kind=='video':
                    from full_media import raw_video_spec,ordinary_video_spec
                    if raw_video_spec(self.a,row) or ordinary_video_spec(self.a,row):
                        ui=self.current(visual=True,export=True)
                        if ui:
                            self.video(ui,m,recent,mark,header_only=True)
                            return
                if not ui and visual:
                    from full_media import high_spec,media_nodes
                    if high_spec(media_nodes(self.a,row,'image'),'image'):
                        ui=self.current(visual=True,export=True)
            batch=latest_album(m,recent)
            earlier=album_offset(m,recent) if not batch and m.kind=='image' else None
            if earlier:batch=earlier
            if batch and {'image','video'}<=set(self.rule.kinds):
                ui=self.current(visual=True,export=True)
                if not ui:mark('chat_not_ready');return
                self.album_item(ui,m,row,stage,mark,batch,older=bool(earlier))
                return
            if not ui:mark('chat_not_ready');return
            if visual or native_only:
                previous=self.routed
                if native_only:
                    if not visual:
                        if ui.current_chat()!=self.title or not getattr(ui,'wmf_verified',False):return
                        self.routed=ui
                    mark('native_after_key_failure')
                try:self.visual_image(m,stage,mark,recent,row)
                finally:self.routed=previous
                return
            if m.kind=='video' and getattr(ui,'wmf_rendered',False):
                self.video(ui,m,recent,mark,header_only=True)
                return
            if ui.current_chat()!=self.title:return
            if m.kind=='image':
                mark('attempt')
                with tempfile.TemporaryDirectory(dir=stage) as scratch:
                    self.a.media.download_image_original(m.chat,m.local_id,save_dir=scratch,
                        chat_name=self.title,shard=m.shard,timeout=20,max_scrolls=4)
                    # Ignore the returned path. Only a new regular file in our own
                    # scratch directory may proceed to message-level verification.
                    files=list(Path(scratch).iterdir())
                    if not self.cancelled() and len(files)==1 and self.current():
                        from full_media import safe_artifact,high_spec,media_nodes,image_check
                        candidate=safe_artifact(files[0],Path(scratch))
                        if candidate and candidate.stat().st_nlink==1 and candidate.stat().st_size<=128*1024**2:
                            spec=high_spec(media_nodes(self.a,row,'image'),'image')
                            if not spec or candidate.stat().st_size!=spec[0]:return
                            ext,reason=image_check(candidate)
                            if reason:return
                            with candidate.open('rb') as src,(stage/('export'+ext)).open('xb') as dst:
                                shutil.copyfileobj(src,dst)
                mark('returned')
            else:
                return self.video(ui,m,recent,mark)
        except Exception:
            # UI providers can disappear mid-call. Keep local collection independent.
            mark('unavailable')
        finally:
            self.metrics[m.kind+'_fetch_ms']+=round(1000*(time.monotonic()-started))

    def album_item(self,ui,m,row,stage,mark,batch,older=False):
        from full_media import raw_video_spec,exact_row,media_nodes,high_spec
        from target_publish import checked
        from datetime import timedelta
        first,count,back=batch
        cover,error=exact_row(self.a,first)
        if error:return
        nodes=media_nodes(self.a,cover,'image')
        if not nodes or len(nodes)!=1:return
        w,h=(int(nodes[0].get('cdnthumb'+k) or 0) for k in ('width','height'))
        if min(w,h)<120 or max(w,h)>1.5*min(w,h):return
        bubble=(20+round(w*160/min(w,h)),round(h*160/min(w,h)),True)
        video=None
        if m.kind=='video':
            spec=raw_video_spec(self.a,row)
            if not spec:return
            vid,size,checksum=spec
            month=datetime.fromtimestamp(m.create_time,timezone(timedelta(hours=8))).strftime('%Y-%m')
            video=checked(Path(self.a.db.account_dir)/'msg'/'video'/month/(vid+'_raw.mp4')),size,checksum
        elif not high_spec(media_nodes(self.a,row,'image'),'image'):return
        hwnd=getattr(ui,'wmf_handle',None) or ui._wechat_hwnds()[0]
        pid=ui._pid_from_hwnd(hwnd)
        def export(point,active):
            if self.cancelled():return 'cancelled'
            stamp=datetime.fromtimestamp(m.create_time).strftime('%Y%m%d%H%M%S')
            def open_item():
                return native_save(hwnd,pid,point,active,stage/'export.jpg',self.cancelled,stamp,0,
                                   album=(count,back),video=video)
            if video:return video_open_once(*video[:2],open_item,active,self.cancelled,mark,video[2])
            return open_item()
        mark('album')
        mark(visual_review(self,ui,hwnd,pid,None,m.kind,True,export=export,bubble=bubble,rank=0 if older else None))

    def reference_template(self,m,row):
        # A manual reference may guide the click, never supply the export.
        if not self.reference_image or not row:return None
        target,path=self.reference_image
        if target!=m or m.kind!='image' or m.chat!=self.rule.chat or m.account!=self.rule.account:return None
        from full_media import media_nodes,high_spec,original_evidence,image_check
        from target_publish import checked
        try:
            nodes=media_nodes(self.a,row,'image')
            spec=high_spec(nodes,'image')
            if not spec or spec[0]>128*1024**2:return None
            if not checked(path).is_file() or path.stat().st_nlink!=1:return None
            if original_evidence(nodes,path)=='mismatch' or image_check(path)[1]:return None
            return path
        except (ValueError,OSError,CoreError,AdapterError):return None

    def archived_template(self,m):
        if not self.pilot:return None
        from contextlib import closing
        from product_bridge import review_file
        from target_publish import checked
        db=checked(self.pilot/'configured.db')
        with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
            hit=c.execute("""SELECT digest FROM items WHERE rule_id=? AND account=? AND chat=?
                AND shard=? AND local_id=? AND seq=? AND state='archived'""",
                (self.rule.rule_id,m.account,m.chat,m.shard,m.local_id,m.sort_seq)).fetchall()
        if len(hit)!=1 or not hit[0][0]:return None
        return review_file(self.pilot,self.rule,dict(digest=hit[0][0],shard=m.shard,
            local_id=m.local_id),dict(kind='image'))

    def adjacent_template(self,m,recent):
        from adapter import Message
        if not self.pilot:return None,0
        ordered=sorted(recent,key=lambda r:r.get('sort_seq') or 0)
        indices=[i for i,r in enumerate(ordered) if r.get('sort_seq')==m.sort_seq]
        if len(indices)!=1:return None,0
        for step in (1,-1):
            idx=indices[0]-step
            if not 0<=idx<len(ordered) or ordered[idx].get('type')!='图片':continue
            other=Message.parse(m.account,m.chat,ordered[idx])
            if (other.kind!='image' or not other.create_time or not m.sender or other.sender!=m.sender
                or not 0<(m.create_time-other.create_time)*step<=60):continue
            path=self.archived_template(other)
            if path:return path,step
        return None,0

    def visual_image(self,m,stage,mark,recent,row=None):
        from full_media import safe_artifact,save_wxgf_still,image_check
        with tempfile.TemporaryDirectory(dir=stage) as scratch:
            p=self.reference_template(m,row)
            if p:mark('reference_template')
            else:p=self.archived_template(m)
            step=0
            if not p:p,step=self.adjacent_template(m,recent)
            if not p and self.pilot and row:
                # A repeated digest can guide an export only. The save dialog time
                # and the original message checksum still have to match.
                from product_bridge import review_context
                from full_media import high_spec,media_nodes
                if high_spec(media_nodes(self.a,row,'image'),'image'):
                    target=next((r for r in recent if (r.get('shard'),r.get('local_id'),r.get('sort_seq'))
                                 ==(m.shard,m.local_id,m.sort_seq)),None)
                    if target:
                        entry=review_context(self.pilot,self.rule,[target],0).get(0)
                        if entry and entry[0]=='image':
                            p=entry[1]
                            mark('shared_template')
            if step:mark('adjacent')
            elif p and not (self.reference_image and p==self.reference_image[1]):mark('archive_template')
            bubble=None
            from full_media import media_nodes
            nodes=media_nodes(self.a,row,'image') if row else None
            if not p and row:
                if nodes and len(nodes)==1:
                    w,h=(int(nodes[0].get('cdnthumb'+k) or 0) for k in ('width','height'))
                    if min(w,h)>=120 and max(w,h)<=1.5*min(w,h):
                        bubble=tuple(round(z*160/min(w,h)) for z in (w,h))
                        mark('geometry')
            if not p and not bubble:
                mark('template')
                p=safe_artifact(call(self.a.media.download_native_mid,m.chat,m.local_id,
                    save_dir=scratch,tier='mid',shard=m.shard),Path(scratch))
                if p and p.suffix.lower()=='.wxgf':
                    p,reason=save_wxgf_still(p,self.a.media,shutil.which('ffmpeg'))
                    if reason:return
            if (not bubble and (not p or image_check(p)[1])) or self.cancelled():return
            ui=self.current(visual=True,export=True)
            if not ui:return
            hwnd=getattr(ui,'wmf_handle',None) or ui._wechat_hwnds()[0]
            pid=ui._pid_from_hwnd(hwnd)
            rank=recent_image_rank(self.a,m,recent,bubble) if bubble else None
            if rank is not None:mark('ranked')
            dest=Path(scratch)/'matched.jpg'
            stamp=datetime.fromtimestamp(m.create_time).strftime('%Y%m%d%H%M%S')
            def export(point,active,observe=None):
                from full_media import original_evidence
                mark('matched')
                with tempfile.TemporaryDirectory(dir=scratch) as folder:
                    candidate=Path(folder)/'export.jpg'
                    state=native_save(hwnd,pid,point,active,candidate,self.cancelled,stamp,step,observe=observe)
                    if state!='saved':return state
                    if (self.cancelled() or list(Path(folder).iterdir())!=[candidate]
                        or not safe_artifact(candidate,Path(folder)) or candidate.stat().st_nlink!=1
                        or candidate.stat().st_size>128*1024**2):return 'unsafe'
                    if nodes and original_evidence(nodes,candidate)=='mismatch':
                        mark('rejected_candidate')
                        mark(image_rejection_detail(nodes,candidate))
                        return 'wrong_content'
                    candidate.rename(dest)
                    return 'saved'
            last=getattr(self,'_last_saved_image',None)
            newer=not (last and last[:3]==(hwnd,m.account,m.chat) and m.sort_seq<last[3])
            self._last_saved_image=None
            rejected=set()
            for attempt in range(2):
                state=visual_review(self,ui,hwnd,pid,p,'image',newer,export=export,bubble=bubble,rank=rank,stamp=stamp,rejected=rejected)
                if state!='not_ready' or attempt or self.cancelled() or dest.exists():break
                import time,win32api,win32gui
                time.sleep(.5)
                if (win32api.GetAsyncKeyState(27)<0 or win32gui.GetForegroundWindow()!=hwnd
                    or ui._pid_from_hwnd(hwnd)!=pid or self.previews()):break
                mark('retry')
            if state!='saved' or self.cancelled():
                mark(state)
                return
            if not safe_artifact(dest,Path(scratch)) or dest.stat().st_nlink!=1:return
            dest.rename(stage/'export.jpg')
            self._last_saved_image=(hwnd,m.account,m.chat,m.sort_seq)
            mark('saved')

    def history_video(self,ui,m,recent,target,size,checksum,mark,*,locate_only=False):
        """Scroll only a newly opened, account-bound chat history, newest first."""
        import time,win32api,win32gui as g,uiautomation as auto
        from wechatauto.moment import _send_scroll
        # Prefer the existing inline route near the newest messages.
        if not locate_only and sum((r.get('sort_seq') or 0)>m.sort_seq for r in recent)<8:return None
        seconds=unique_video_time(self.a,m,recent)
        if not seconds:return None
        hwnd=ui.wmf_handle
        pid=ui._pid_from_hwnd(hwnd)
        def stop():return self.cancelled() or win32api.GetAsyncKeyState(27)<0
        def active(h):
            return not stop() and g.GetForegroundWindow()==h and ui._pid_from_hwnd(h)==pid
        if not active(hwnd) or ui.current_chat()!=self.title or self.previews():return 'focus'
        buttons=[n for n,_ in auto.WalkControl(ui._win,maxDepth=28) if n.ProcessId==pid and
                 n.ClassName=='mmui::XButton' and n.ControlTypeName=='ButtonControl' and n.Name=='聊天记录']
        if len(buttons)!=1:return None
        before=set()
        def remember(h,_):
            before.add(h)
            return True
        g.EnumWindows(remember,None)
        if not active(hwnd) or ui.current_chat()!=self.title:return 'focus'
        button=buttons[0]
        r=button.BoundingRectangle
        pos=(r.left+r.right)//2,(r.top+r.bottom)//2
        if (r.right<=r.left or r.bottom<=r.top or g.GetAncestor(g.WindowFromPoint(pos),2)!=hwnd
            or button.Name!='聊天记录' or not active(hwnd)):return 'focus'
        button.Click()
        mark('history_open')
        time.sleep(.6)
        h=g.GetForegroundWindow()
        if h==hwnd:return None
        if not active(h) or h in before:return 'focus'
        history=auto.ControlFromHandle(h)
        if history.AutomationId!=m.chat or history.ProcessId!=pid:return 'focus'
        keep_open=False
        try:
            lists=[n for n,_ in auto.WalkControl(history,maxDepth=18) if n.ProcessId==pid and
                   n.ControlTypeName=='ListControl' and n.AutomationId=='chat_log_message_list']
            if len(lists)!=1:return 'uncertain'
            listing=lists[0]
            edge=0
            labels=[]
            stamp=datetime.fromtimestamp(m.create_time,ZONE)
            target_time=(stamp.year,stamp.month,stamp.day,stamp.hour,stamp.minute)
            direction,limit=0,16
            def locate():
                nonlocal edge
                labels.clear()
                edge=0
                if not active(h) or history.AutomationId!=m.chat:return None
                area=listing.BoundingRectangle
                matches=[]
                for node in listing.GetChildren():
                    if node.ProcessId!=pid or node.ControlTypeName!='ListItemControl' or node.AutomationId!='chat_log_message_list.qt_scrollarea_viewport.chat_bubble_item_view':continue
                    labels.append(node.Name)
                    state=video_row_state(labels[-1],seconds,m.create_time)
                    if not state:continue
                    rect=node.BoundingRectangle
                    if rect.top<area.top or rect.bottom>area.bottom:
                        edge=1 if rect.top<area.top else -1
                        continue
                    matches.append((state,rect.left,rect.top,rect.right,rect.bottom))
                return matches[0] if len(matches)==1 else None
            end=time.monotonic()+120
            adjustments=0
            for _ in range(115):
                if not active(h) or time.monotonic()>end:return 'uncertain'
                found=locate()
                if found:
                    time.sleep(.12)
                    if locate()!=found:return 'uncertain'
                    if locate_only:
                        point=(found[1]+(found[3]-found[1])//4,(found[2]+found[4])//2)
                        if not active(h) or g.GetAncestor(g.WindowFromPoint(point),2)!=h:return 'focus'
                        win32api.SetCursorPos(point)
                        if locate()!=found:return 'uncertain'
                        keep_open=True
                        return 'point'
                    if found[0]=='expired':return 'expired'
                    # Center of the thumbnail from the verified row, independent
                    # of window position. Decline unknown display layouts.
                    import ctypes
                    from full_media import exact_row,media_nodes
                    row,error=exact_row(self.a,m)
                    if error:return 'uncertain'
                    node,=media_nodes(self.a,row,'video')
                    w,hgt=[int(node.get('cdnthumb'+k) or 0) for k in ('width','height')]
                    if min(w,hgt)<=0:return 'uncertain'
                    scale=ctypes.windll.user32.GetDpiForWindow(h)/96
                    left,top=g.ClientToScreen(h,(0,0))
                    width=round(248*scale*w/max(w,hgt))
                    height=round(248*scale*hgt/max(w,hgt))
                    point=left+round(71*scale)+width//2,found[2]+round(32*scale)+height//2
                    if not (found[1]<point[0]<found[3] and found[2]<point[1]<found[4]):return 'uncertain'
                    def stable():
                        return locate()==found and g.GetAncestor(g.WindowFromPoint(point),2)==h
                    def request():
                        return native_save(h,pid,point,stable,None,stop,None,0,video=(target,size,checksum))
                    if not stable():return 'focus'
                    mark('history_attempt')
                    outcome=request()
                    if outcome=='no_viewer' and video_dialog(h,pid,stop):return 'expired'
                    # A download arrow changes in place before a viewer can open.
                    if outcome=='no_viewer':
                        for _ in range(25):
                            current=locate()
                            if not current or current[1:]!=found[1:]:return 'uncertain'
                            if current[0]=='expired':return 'expired'
                            if current[0]=='ready' and found[0]=='download':
                                found=current
                                if video_landed(target,size,checksum):return 'landed'
                                return request()
                            if current[0]!='download':break
                            time.sleep(.4)
                    return outcome
                area=listing.BoundingRectangle
                point=(area.left+area.right)//2,(area.top+area.bottom)//2
                if not active(h) or g.GetAncestor(g.WindowFromPoint(point),2)!=h:return 'focus'
                adjustments=adjustments+1 if edge else 0
                if adjustments>7:return 'uncertain'
                delta,count,direction,limit=history_step(area.bottom-area.top,edge,labels,target_time,direction,limit)
                if not _send_scroll(*point,delta,times=count,expect_pid=pid):return 'focus'
                mark('history_scroll')
                time.sleep(.24)
            return 'unmatched'
        finally:
            if not keep_open and active(h) and history.AutomationId==m.chat:
                g.PostMessage(h,16,0,0)
                time.sleep(.25)

    def video(self,ui,m,recent,mark,header_only=False):
        import time
        from full_media import raw_video_spec,exact_row,ordinary_video_spec
        from target_publish import checked
        from datetime import timedelta
        row,reason=exact_row(self.a,m)
        if reason:return
        spec=raw_video_spec(self.a,row)
        playback=not spec
        if playback:spec=ordinary_video_spec(self.a,row)
        if not spec:mark('no_raw_metadata');return
        vid,size,checksum=spec
        base=Path(self.a.db.account_dir)
        if not base.is_absolute() or base.name!=m.account:return
        month=datetime.fromtimestamp(m.create_time,timezone(timedelta(hours=8))).strftime('%Y-%m')
        target=checked(base/'msg'/'video'/month/(vid+('.mp4' if playback else '_raw.mp4')))
        # Match a video by position inside a unique sequence of text and video rows.
        messages=None if header_only else ui._message_list()
        visible=[]
        if messages:bounds=messages.BoundingRectangle
        for child in messages.GetChildren() if messages else ():
            rect=child.BoundingRectangle
            if not bounds.top<=(rect.top+rect.bottom)//2<bounds.bottom:continue
            if child.ClassName=='mmui::ChatTextItemView':visible.append(('文本',child.Name.strip(),child))
            elif child.ClassName in ('mmui::ChatVideoItemView','mmui::ChatBubbleItemView','mmui::ChatBubbleReferItemView') and re.fullmatch(r'视频\s*(?:下载|过期)?\s*\d+:\d+',child.Name.strip()):
                visible.append(('视频','',child))
        control=self.video_match(visible,recent,m)
        if not control and not header_only and getattr(ui,'wmf_verified',False):
            status=self.history_video(ui,m,recent,target,size,checksum,mark)
            if status:
                mark(status)
                return {'expired':VIDEO_EXPIRED,'raw_expired':RAW_EXPIRED}.get(status)
        if not control:
            if not header_only and not getattr(ui,'wmf_verified',False):mark('unmatched');return
            from full_media import media_nodes
            nodes=media_nodes(self.a,row,'video')
            if not nodes or len(nodes)!=1:return
            w,h=(int(nodes[0].get('cdnthumb'+k) or 0) for k in ('width','height'))
            if min(w,h)<100 or max(w,h)>2.5*min(w,h):return
            size_hint=tuple(round(z*248/max(w,h)) for z in (w,h))
            hwnd=ui.wmf_handle
            pid=ui._pid_from_hwnd(hwnd)
            attempted=False
            def request(point,active):
                nonlocal attempted
                # visual_review checks the complete group header and its stability.
                if self.cancelled() or (not header_only and ui.current_chat()!=self.title):return 'focus'
                mark('candidate')
                attempted=True
                def open_video():
                    return native_save(hwnd,pid,point,active,None,self.cancelled,None,0,video=(target,size,checksum))
                if playback:return open_video()
                return video_open_once(target,size,open_video,active,self.cancelled,mark,checksum)
            # Once playback data exists, use the first frame only as a locator.
            ordinary=checked(target.with_name(vid+'.mp4'))
            template=ordinary if ordinary.is_file() and 0<ordinary.stat().st_size<=128*1024**2 else None
            if template:
                with ordinary.open('rb') as f:
                    if b'ftyp' not in f.read(128):template=None
            newer=sum((r.get('sort_seq') or 0)>m.sort_seq for r in recent)<40
            for attempt in range(2):
                state=visual_review(self,ui,hwnd,pid,template,'video',newer,export=request,
                                    bubble=None if template else size_hint)
                if state!='not_ready' or attempted or attempt or self.cancelled():break
                import win32api,win32gui
                time.sleep(.65)
                if (self.cancelled() or win32api.GetAsyncKeyState(27)<0
                    or win32gui.GetForegroundWindow()!=hwnd or ui._pid_from_hwnd(hwnd)!=pid
                    or self.previews()):break
                mark('window_retry')
            mark(state)
            # Only bind a negative result when a verified frame identified the message.
            if state=='raw_expired' and template and not header_only:return RAW_EXPIRED
            return
        import win32gui as g,win32api
        hwnd=ui.wmf_handle
        pid=control.ProcessId
        def stop():return self.cancelled() or win32api.GetAsyncKeyState(27)<0
        if (stop() or not pid or g.GetForegroundWindow()!=hwnd or ui._pid_from_hwnd(hwnd)!=pid
            or ui.current_chat()!=self.title or self.previews()):return
        # Re-match after the first observation. Never tag a same-sized neighbour.
        if not self.same_video(messages,control,recent,m,pid):return
        if stop() or g.GetForegroundWindow()!=hwnd:return
        from full_media import media_nodes
        nodes=media_nodes(self.a,row,'video') or []
        seconds=int(nodes[0].get('playlength') or 0) if len(nodes)==1 else 0
        def current_state():
            if not seconds or stop() or g.GetForegroundWindow()!=hwnd or ui.current_chat()!=self.title:return None
            if self.same_video(messages,control,recent,m,pid):return video_row_state(control.Name,seconds)
        initial=current_state()
        if initial=='expired':
            mark('expired')
            return VIDEO_EXPIRED
        if stop() or g.GetForegroundWindow()!=hwnd:return
        mark('attempt')
        control.Click()
        end=time.monotonic()+video_wait_seconds(size)
        requested=False
        viewer=None
        try:
            while time.monotonic()<end and not stop():
                if video_landed(target,size,checksum):mark('landed');return
                time.sleep(.35)
                previews=self.previews()
                if not previews:
                    if viewer:return
                    if video_dialog(hwnd,pid,stop):
                        mark('expired')
                        return VIDEO_EXPIRED
                    if g.GetForegroundWindow()!=hwnd:return
                    state=current_state()
                    if state=='expired':
                        mark('expired')
                        return VIDEO_EXPIRED
                    if initial=='download' and state=='ready':
                        initial='ready'
                        if not stop() and g.GetForegroundWindow()==hwnd:control.Click()
                    continue
                if len(previews)!=1 or previews[0][1].ProcessId!=pid:return
                handle,preview=previews[0]
                if g.GetForegroundWindow()!=handle or viewer not in (None,handle):return
                viewer=handle
                if requested and preview_raw_expired(viewer,pid,lambda h:g.GetForegroundWindow()==h and ui._pid_from_hwnd(h)==pid and not stop()):
                    if video_landed(target,size,checksum):mark('landed');return
                    mark('raw_expired')
                    return RAW_EXPIRED
                if not playback and not requested:
                    button=self.raw_button(preview,pid)
                    if button and not stop() and g.GetForegroundWindow()==viewer:
                        button.GetInvokePattern().Invoke()
                        requested=True
                        mark('raw_requested')
                    elif not button:
                        point=original_video_button(viewer,size)
                        if (point and not stop() and g.GetForegroundWindow()==viewer and
                            g.GetAncestor(g.WindowFromPoint(point),2)==viewer and original_video_button(viewer,size)==point):
                            child=g.WindowFromPoint(point)
                            if g.GetAncestor(child,2)!=viewer or ui._pid_from_hwnd(child)!=pid or stop() or g.GetForegroundWindow()!=viewer:return
                            u,v=g.ScreenToClient(child,point)
                            for msg,flag in ((513,1),(514,0)):
                                g.SendMessageTimeout(child,msg,flag,(v<<16)|u,2,500)
                            requested=True
                            mark('raw_requested')
            mark('timeout')
        finally:
            if (viewer and not stop() and g.GetForegroundWindow()==viewer and
                ui._pid_from_hwnd(viewer)==pid and g.GetWindowText(viewer)=='图片和视频'):
                g.PostMessage(viewer,16,0,0)
                for _ in range(15):
                    if stop() or not g.IsWindowVisible(viewer):break
                    time.sleep(.1)

    @classmethod
    def same_video(cls,messages,control,recent,m,pid):
        screen,controls=review_visible(messages)
        visible=[('文本' if kind=='text' else '视频',text,c) for (kind,text),c in zip(screen,controls)
                 if kind in ('text','video')]
        match=cls.video_match(visible,recent,m)
        def coords(c):
            r=c.BoundingRectangle
            return r.left,r.top,r.right,r.bottom
        return bool(match and match.ProcessId==pid and coords(match)==coords(control))

    @staticmethod
    def video_match(visible,recent,m):
        videos=[i for i,x in enumerate(visible) if x[0]=='视频']
        if not videos or not any(k=='文本' and len(t)>=4 for k,t,_ in visible):return None
        rows=[r for r in reversed(recent) if r['type'] in ('文本','视频')]
        seq=[(r['type'],(r.get('content') or '').strip() if r['type']=='文本' else '') for r in rows]
        want=[(k,t) for k,t,_ in visible]
        hits=[i for i in range(len(seq)-len(want)+1) if seq[i:i+len(want)]==want]
        if len(hits)!=1:return None
        matches=[]
        for index in videos:
            hit=rows[hits[0]+index]
            if (hit['shard'],hit['local_id'],hit['sort_seq'])==(m.shard,m.local_id,m.sort_seq):
                matches.append(visible[index][2])
        return matches[0] if len(matches)==1 else None

    @staticmethod
    def raw_button(preview,pid):
        # The preview adds a localized size, e.g. 查看原视频(11.7M).
        pattern=r'查看原视频(?:\s*[(（]\s*\d+(?:\.\d+)?\s*[KMG]B?\s*[)）])?'
        stack=[(preview,0)]
        found=[]
        for _ in range(256):
            if not stack:break
            node,depth=stack.pop()
            if node.ProcessId!=pid:continue
            if node.ControlTypeName=='ButtonControl' and re.fullmatch(pattern,(node.Name or '').strip(),re.I):
                found.append(node)
            if depth<8:stack.extend((child,depth+1) for child in node.GetChildren())
        return found[0] if not stack and len(found)==1 else None


def run_rule(root,pilot,rule,accounts,progress,max_pages,do_probe,do_upgrade,WeChatDB,MediaDownloader,*,cooldown=False,force=False,ledger=False,restore_missing=False,event=None,cancel_path=None,history=None,publish_scanned=None,collection_mode='history'):
    foreground=collection_mode in ('explicit','fill') and not history and ledger and force
    if collection_mode=='fill' and cancel_path is not None:
        from scan_recovery import PauseGate
        cancel_path=PauseGate(cancel_path)
    if event:event('account_check')
    account=resolve_saved_rule(rule,accounts)
    with tempfile.TemporaryDirectory(prefix='scan-upstream-',dir=root/'work') as work:
        with quiet_upstream():
            db=call(WeChatDB,account=account['account'],workdir=work)
            adapter=Adapter(account['account'],db);adapter.verify_account(account['wxid'])
            groups=adapter.discover_groups()['groups']
        if not any(g['chat']==rule.chat for g in groups): raise f.Blocked('SAVED_GROUP_NOT_DISCOVERED')
        collector=RecoveryCollector(pilot,rule,account['wxid']);collector.r4d_ledger=ledger
        try:
            if ledger:collector.configure_storage(root)
            if rule not in RuleStore(root).list(): raise f.Blocked('RULE_REVISION_CONFLICT')
            fs=probe(collector.root/'archive')
            if fs['status']!='SUPPORTED_SAMPLE': raise f.Blocked('PILOT_FILESYSTEM_UNSUPPORTED')
            target=probe(Path(rule.destination)) if do_probe else {'status':'SKIPPED'}
            ffprobe=shutil.which('ffprobe');ffmpeg=shutil.which('ffmpeg')
            if not ffmpeg and ffprobe:
                sibling=Path(ffprobe).with_name('ffmpeg.exe')
                if sibling.is_file():ffmpeg=str(sibling)
            with collector.db:
                recovered=collector.db.execute("UPDATE pilot_runs SET status='INTERRUPTED',finished=? WHERE status='running'",(datetime.now(timezone.utc).isoformat(),)).rowcount
            progress['stage']='scan'
            if event:event('scan',scanned=0,total=None)
            print('读取、复核分页并反向核对消息…',flush=True)
            with quiet_upstream():
                def scan_progress(phase,i,n):
                    label,stage={'read':('读取','scan'),'recheck':('复核','scan_recheck'),
                                 'reverse':('反向核对','scan_reverse'),'restart':('重新读取','scan_restart')}[phase]
                    print(label+f'第 {i} 页 | 已观察 {n} 条',flush=True)
                    if event:event(stage,page=i,scanned=n,total=None)
                cancelled=cancel_path.is_file if cancel_path is not None else None
                page,coverage=verified_scan(adapter,rule.chat,max_pages=max_pages,indexed=ledger and max_pages=='all_local',progress=scan_progress,cancelled=cancelled,history=history)
                history_stats=history.stats if history is not None else {}
                coverage.update(history_stats)
                if coverage['observed_end']:
                    coverage['previously_absent']=collector.absent_observations(rule,page)
                if cancel_path is not None and cancel_path.is_file():raise ScanCancelled()
                if event:event('scan_complete',scanned=coverage['messages'],pages=coverage['pages'],
                               reverse_matched=coverage['reverse_matched'],scan_attempts=coverage['scan_attempts'],
                               index_matched=coverage.get('index_matched'),index_shards=coverage.get('index_shards'),index_passes=coverage.get('index_passes'),
                               budget_exhausted=coverage['budget_exhausted'],previously_absent=coverage.get('previously_absent'),
                               other_messages=sum(m.kind=='other' for m in page.messages),**history_stats)
                adapter.media=call(local_image_reader(MediaDownloader),db,save_dir=str(collector.root/'staging'),image_key_scan_timeout=30)
            print('本次读取',len(page.messages),'条；已观察到分页末尾：',coverage['observed_end'],flush=True)
            progress['stage']='collection'; metrics=Counter(); attachments=AttachmentCounts()
            if ledger and 'image' in rule.kinds:
                adapter.media=ImageJobs(adapter.media,account,metrics,session=work)
            sources=forward_index(rule,page,forward_peer(root,rule,accounts,WeChatDB,work,cancelled,
                reader=MediaDownloader if foreground else None,policy=collector.policy,metrics=metrics,
                ffmpeg=ffmpeg,ffprobe=ffprobe)) if ledger and 'file' in rule.kinds else {}
            source_files=SourceFiles(collector,adapter,page) if ledger and set(rule.kinds)&{'image','video'} else None
            fetch=OriginalFetch(adapter,rule,account,accounts,groups,metrics,cancelled,pilot) if ledger and foreground else None
            def extract(m,stage,video_tier=None,image_tier=None,*,checking_upgrade=False):
                viewer=fetch if not (video_tier or image_tier) else None
                if viewer and m.kind=='video' and collector.db.execute(
                    "SELECT 1 FROM items WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND seq=? AND state='pending' AND reason IN (?,?)",
                    (rule.rule_id,*m.key,m.sort_seq,VIDEO_EXPIRED,RAW_EXPIRED)).fetchone():
                    viewer=None
                with quiet_upstream():
                    result=extract_media(adapter,m,stage,collector.policy,ffmpeg=ffmpeg,ffprobe=ffprobe,
                                         metrics=metrics,video_tier=video_tier,image_tier=image_tier,
                                         attachment_observer=attachments.observe,forward_sources=sources,
                                         source_files=source_files,upgrade_only=checking_upgrade,fetch_original=viewer)
                if checking_upgrade and result.status=='pending':
                    metrics[m.kind+'_upgrade_not_verified']+=1
                else:
                    metrics[m.kind+'_'+result.status]+=1
                return result
            def tick(i,n,c):
                if i%10==0 or i==n:print(f'进度 {i}/{n} | {c}',flush=True)
            from retry_schedule import RetrySchedule
            schedule=RetrySchedule(collector,force=force) if cooldown else None
            def check_video(m,p):
                return extract(m,p,checking_upgrade=True)
            def check_original(m,p):
                return extract(m,p,checking_upgrade=True)
            result=execute_scan(collector,rule,adapter,page,extract,upgrade=do_upgrade,
                                collection_mode=collection_mode,
                                video_upgrade=check_video if ledger and force and do_upgrade else None,
                                original_upgrade=check_original,source_files=source_files,tick=tick,schedule=schedule,event=event,
                                cancelled=cancel_path.is_file if cancel_path is not None else None)
            if cancel_path is not None and cancel_path.is_file():result['status']='CANCELLED'
            # Exact missing-file recovery below is separate from collection.
            if sum(attachments.nonfiles.values())==result['counts'].get('excluded',0):
                result['nonfile_counts']=dict(attachments.nonfiles)
            if ledger and restore_missing and result['status'] in ('COMPLETE_OBSERVED','PARTIAL','PARTIAL_SCAN_BUDGET'):
                from r4d_maintenance import automatic_recollect
                progress['stage']='missing_recovery'
                if event:event('missing_recovery')
                print('检查已授权的缺失素材恢复策略…',flush=True)
                try:result['missing_recovery']=automatic_recollect(root,pilot,rule,extract,image_extract=extract,approved=True,progress=(lambda i,n,c:event('missing_recovery',processed=i,total=n,counts=c,throttle=i!=n)) if event else None,on_saved=(lambda dst:event('saved_directory',saved_directory=str(dst.parent))) if event else None)
                except (CoreError,OSError):result['missing_recovery']={'recovery_blocked':1}
                if event:event('missing_recovery_complete',counts=result['missing_recovery'])
            if event:event('collection_complete',original_fetch={k:v for k,v in metrics.items() if '_fetch_' in k},counts=result['counts'],retry_activity=result['retry_activity'],retry_outcome=result['retry_outcome'],retry_by_reason=result['retry_by_reason'],recovery=result['recovery'],linked_forward_entries=result.get('linked_forward_entries',0),nonfile_counts=result.get('nonfile_counts'),upgrades=result['upgrade'],upgrade_reasons=result['upgrade_reasons'],processed=result['processed'],total=result['selected']-result['deferred'].get('pending',0),selected=result['selected'],pending_total=result['state']['items'].get('pending',0),pending_reasons=result['pending_reasons'],pending_reasons_total=result['state']['pending_reasons'],deferred=result['deferred'])
            if coverage['budget_exhausted'] and result['status'] in ('COMPLETE_OBSERVED','PARTIAL'): result['status']='PARTIAL_SCAN_BUDGET'
            if coverage.get('previously_absent') and result['status']=='COMPLETE_OBSERVED':result['status']='PARTIAL'
            report={'status':result['status'],'coverage':coverage,'collection':result,'media_policy':{'image':collector.policy.image,'video':collector.policy.video},'media_attempts':dict(metrics),'attachment_type_counts':dict(attachments.types),'attachment_subtype_evidence':dict(attachments.evidence),'filesystem':fs,'configured_destination_probe':target,'interrupted_runs_detected':recovered,'validators':{'ffmpeg':bool(ffmpeg),'ffprobe':bool(ffprobe)}}
            if publish_scanned and result['status']!='CANCELLED' and not (cancelled and cancelled()):
                report['publication']=publish_scanned(report)
            if history is not None and result['status']=='COMPLETE_OBSERVED' and history.candidate:
                if history.remember:
                    from history_watermark import audit_receipts
                    coverage['receipts_verified']=False
                    if report.get('publication',{}).get('status') in ('PUBLISHED_OBSERVED_ARCHIVES','NO_ELIGIBLE_FILES'):
                        try:
                            if event:event('history_verify')
                            with collector.db:
                                collector.db.execute('BEGIN')
                                verified,_=audit_receipts(collector.db,rule,page,collector.policy,cancelled)
                            coverage['verified_identities']=verified
                            coverage['receipts_verified']=verified==result['selected'] and rule in RuleStore(root).list()
                        except (CoreError,ValueError,TypeError,sqlite3.Error):
                            coverage['receipts_verified']=False
                # Keep the authorized source alive through publication. A change
                # while copying must not advance even the local checkpoint.
                try:
                    with quiet_upstream():
                        history.confirm(adapter.history_index(rule.chat,cancelled=cancelled),cancelled)
                except (AdapterError,CoreError,OSError):
                    history.consistent=False
                coverage['history_final_match']=history.consistent
            if cancelled and cancelled():report['status']='CANCELLED'
            return report
        except ScanCancelled:
            return {'status':'CANCELLED','reason':'SCAN_CANCELLED','coverage':{'coverage_proven':False,'cursor_committed':False,'observed_end':False}}
        finally:collector.close()

def child(root,progress,events):
    rm.require_windows();root,pilot=safe_root(root)
    if not rm.reviewed_version(importlib.metadata.version(f.PACKAGE)):raise f.Blocked('UPSTREAM_VERSION_MISMATCH')
    print('P4：复用已保存的群聊及品质规则；仅向隔离目录写入。不会操作微信界面，不提交正式水位。')
    if input('确认本人有权访问所选群聊，输入 PILOT：').strip()!='PILOT':raise f.Blocked('USER_CANCELLED')
    WeChatDB,list_accounts,MediaDownloader,source=rm.provider_api()
    with diagnostic_scope(events,source):
        with quiet_upstream():accounts=Adapter.accounts(list_accounts)
        progress['account_count']=len(accounts)
        rules=[r for r in RuleStore(root).list() if r.enabled and not r.deleted]
        if not rules:raise f.Blocked('NO_ENABLED_RULES_USE_P3_SETUP')
        choice=pick([None,*rules],lambda r:'全部已启用规则' if r is None else r.display_name,'选择执行规则（1=全部）：')
        selected=rules if choice is None else [choice]
        value=input('最大分页数（每页100条，1-200；回车20）：').strip() or '20'
        if not value.isascii() or not value.isdecimal() or not 1<=int(value)<=200:raise f.Blocked('INVALID_SCAN_BUDGET')
        do_upgrade=input('尝试补收集更高图片档位？回车启用，输入 NO 跳过：').strip().upper()!='NO'
        do_probe=input('对已存在的未来归档目录执行临时文件能力测试？输入 TEST 或回车跳过：').strip()=='TEST'
        print('即将处理',len(selected),'条已保存规则。实际文件仅写入',pilot/'archive')
        if input('确认执行，输入 YES：').strip()!='YES':raise f.Blocked('USER_CANCELLED')
        results=[];progress['rule_count']=len(selected)
        for i,rule in enumerate(selected,1):
            print(f'规则 {i}/{len(selected)}',flush=True);progress['rule_index']=i
            try:result=run_rule(root,pilot,rule,accounts,progress,int(value),do_probe,do_upgrade,WeChatDB,MediaDownloader)
            except (f.Blocked,CoreError,AdapterError) as e:result={'status':'BLOCKED','reason':str(e) if re.fullmatch('[A-Z0-9_]+',str(e)) else 'RULE_EXECUTION_BLOCKED'}
            except KeyboardInterrupt:result={'status':'CANCELLED'}
            except Exception as e:result={'status':'ERROR','error_type':type(e).__name__}
            results.append(result);progress['results_completed']=len(results)
            if result['status']=='CANCELLED':break
        progress['stage']='complete'
        return {'rules':results,'rule_count':len(selected),'executed_rules':len(results),'cursor_committed':False,'production_enabled':False,'scan_strategy':'RESCAN_AND_IDENTITY_RETRY_NO_WATERMARK'}

def main():
    p=argparse.ArgumentParser();p.add_argument('--root',type=Path,default=Path(f.DEFAULT_ROOT));p.add_argument('--child',action='store_true');p.add_argument('--run-id');a=p.parse_args();rid=a.run_id or uuid.uuid4().hex
    if not re.fullmatch('[0-9a-f]{32}',rid): return 2
    started=datetime.now(timezone.utc).isoformat(); progress={'stage':'runtime_precheck'};events=[]
    report={'anchor':f.ANCHOR,'version':f.VERSION,'batch':'S3_FINAL_P4_SCAN_RECOVERY','run_id':rid,'started_utc':started,'production_gate':'BLOCKED','cursor_committed':False}
    print(f'WMF {f.VERSION} | {rid}',flush=True)
    try:
        root,_=safe_root(a.root)
        if not a.child:
            rm.require_windows()
            with rm.mutex(root) as base:
                key=rm.pointer(base)['active']
                if key is None: raise f.Blocked('SELECT_INTEGRATION_CANDIDATE_FIRST')
                rm.ready(base,key);folder=rm.candidate_path(base,key)
                code='import sys,runpy; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module("scan_cli",run_name="__main__")'
                cmd=[str(rm.python_at(folder)),'-I','-X','utf8','-c',code,str(Path(__file__).parent),'--child','--root',str(root),'--run-id',rid]
                rc=subprocess.call(cmd,env=rm.safe_env(),cwd=folder)
                try: current=f.load(root/'logs'/FILENAME)
                except (OSError,ValueError): current={}
                if current.get('run_id')==rid and current.get('version')==f.VERSION: return rc
                raise f.Blocked('CHILD_REPORT_MISSING_OR_STALE')
        pilot=child(root,progress,events);report.update(status='SCAN_PILOT_COLLECTED',pilot=pilot)
    except (f.Blocked,CoreError,AdapterError) as e: report.update(status='BLOCKED',reason=str(e))
    except (Exception,KeyboardInterrupt) as e: report.update(status='ERROR',error_type=type(e).__name__)
    report.update(progress=progress,diagnostics=events,finished_utc=datetime.now(timezone.utc).isoformat())
    try: f.atomic_json(safe_root(a.root)[0]/'logs'/FILENAME,report)
    except Exception: print('无法写入报告。');return 1
    print('报告：',root/'logs'/FILENAME if 'root' in locals() else FILENAME)
    if report['status']!='SCAN_PILOT_COLLECTED': print('未完成：',report.get('reason',report.get('error_type')));return 2
    print('本次分页试收集结束。观察到末尾不等于完整覆盖；正式收集仍关闭。')
    return 0 if all(r['status']=='COMPLETE_OBSERVED' and r['coverage']['observed_end'] for r in report['pilot']['rules']) and report['pilot']['executed_rules']==report['pilot']['rule_count'] else 3
if __name__=='__main__': sys.exit(main())
