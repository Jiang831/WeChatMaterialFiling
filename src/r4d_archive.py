"""R4-D durable publication layer. Additive schema; no production watermark changes.
Caller holds the existing runtime write lock. Legacy unknowns are not inferred.
"""
from collections import Counter
from datetime import datetime, timezone, timedelta
from pathlib import Path, PureWindowsPath
import json, re, sqlite3, os, stat
from collection_core import CoreError, safe_name, digest

ZONE=timezone(timedelta(hours=8))
KINDS={'image':'图片','video':'视频','file':'文件'}
NEW_MEDIA_TEMPLATE='{素材日期}｜{主题名}｜{纯时间差}｜{素材时间}'
TOKENS={'纯时间差','纪念时长','姓名时间差','主题名','时间差','累计天数','群聊','前缀','素材日期','素材时间','拍摄日期','拍摄时间','发送日期','发送时间','发送者','类型','原名','短摘要','时间来源'}
DEFAULT={'group_folder':True,'folder_name':'','by_type':False,'date_layout':'none','by_sender':False,'image_template':'{素材日期}_{素材时间}','video_template':'{素材日期}_{素材时间}','prefix':'','time_policy':'auto','missing_policy':'ignore','legacy_layout':False}

ALBUM_FIELDS={'topic_before','topic_after','topic_override','subjects','subject_join','name_join','album_sep'}

def check_day(value):
    if not isinstance(value,str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}(?: [0-9]{2}:[0-9]{2}:[0-9]{2})?',value):
        raise CoreError('INVALID_LAYOUT_OPTIONS')
    try:datetime.fromisoformat(value)
    except ValueError:raise CoreError('INVALID_LAYOUT_OPTIONS')

def validate_options(value):
    if not isinstance(value,dict) or set(value)-set(DEFAULT)-{'three_folders','origin_date',*ALBUM_FIELDS}:raise CoreError('INVALID_LAYOUT_OPTIONS')
    d=DEFAULT|value
    if type(d.get('three_folders',False)) is not bool:raise CoreError('INVALID_LAYOUT_OPTIONS')
    if not d.get('three_folders'):d.pop('three_folders',None)
    for k in ('group_folder','by_type','by_sender','legacy_layout'):
        if type(d[k]) is not bool:raise CoreError('INVALID_LAYOUT_OPTIONS')
    for key in ('topic_before','topic_after','topic_override','origin_date'):
        value=d.get(key,'')
        if not isinstance(value,str) or len(value)>80:raise CoreError('INVALID_LAYOUT_OPTIONS')
        if not value:d.pop(key,None)
    for k in ('folder_name','prefix','image_template','video_template'):
        if not isinstance(d[k],str) or len(d[k])>240:raise CoreError('INVALID_LAYOUT_OPTIONS')
    for k in ('image_template','video_template'):
        t=d[k]; rest=re.sub(r'\{([^{}]+)\}',lambda m:'' if m[1] in TOKENS else '{INVALID}',t)
        if not t.strip() or re.search(r'[{}<>:"/\\|?*\x00-\x1f]',rest):raise CoreError('INVALID_NAME_TEMPLATE')
    for key in ('subject_join','name_join','album_sep'):
        value=d.get(key,'')
        if not isinstance(value,str) or len(value)>8 or re.search(r'[{}<>:"/\\|?*\x00-\x1f]',value):
            raise CoreError('INVALID_LAYOUT_OPTIONS')
    people=d.get('subjects',[])
    if not isinstance(people,list) or len(people)>4:raise CoreError('INVALID_LAYOUT_OPTIONS')
    for person in people:
        if not isinstance(person,dict) or set(person)!={'name','start','event','mode','enabled'}:
            raise CoreError('INVALID_LAYOUT_OPTIONS')
        if type(person['enabled']) is not bool or person['mode'] not in ('child','couple','event'):
            raise CoreError('INVALID_LAYOUT_OPTIONS')
        if not isinstance(person['name'],str) or len(person['name'])>24:raise CoreError('INVALID_LAYOUT_OPTIONS')
        for field in ('start','event'):
            if person[field]!='':check_day(person[field])
        if not person['start'] and not person['event']:raise CoreError('INVALID_LAYOUT_OPTIONS')
        if person['start'] and person['event'] and datetime.fromisoformat(person['start'])>=datetime.fromisoformat(person['event']):raise CoreError('INVALID_LAYOUT_OPTIONS')
    if 'origin_date' in d:check_day(d['origin_date'])
    if people and 'origin_date' in d:raise CoreError('INVALID_LAYOUT_OPTIONS')
    active=[p for p in people if p['enabled']]
    if len(active)>1 and any(not p['name'].strip() for p in active):raise CoreError('INVALID_LAYOUT_OPTIONS')
    if not active and 'origin_date' not in d and any(token in d[key] for key in ('image_template','video_template') for token in ('{时间差}','{累计天数}','{姓名时间差}','{纪念时长}')):
        raise CoreError('INVALID_LAYOUT_OPTIONS')
    if d['date_layout'] not in ('none','year','month','day') or d['time_policy'] not in ('auto','send','created','filename') or d['missing_policy'] not in ('ignore','ask','restore'):raise CoreError('INVALID_LAYOUT_OPTIONS')
    return d

def sent_time(ts):
    try:return datetime.fromtimestamp(ts,ZONE) if type(ts) is int and ts>0 else None
    except (ValueError,OverflowError,OSError):return None

def metadata(path,kind):
    """Read explicit EXIF or QuickTime device date; generic creation_time is recorded only.
    """
    result={}
    if kind in ('file','file_candidate'):
        suffix=Path(path).suffix.lower()
        if suffix in ('.jpg','.jpeg','.png','.webp','.tif','.tiff'):kind='image'
        if suffix in ('.mov','.mp4','.m4v'):kind='video'
    if kind=='video':
        import shutil, subprocess
        exe=shutil.which('ffprobe')
        if not exe:return {'metadata_status':'validator_unavailable'}
        try:
            proc=subprocess.run([exe,'-v','error','-show_entries','format=format_name,duration:format_tags=creation_time,com.apple.quicktime.creationdate:stream=codec_type,width,height,codec_name:stream_tags=creation_time','-of','json',str(Path(path).resolve())],capture_output=True,timeout=12,check=True,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if len(proc.stdout)>262144:return {'metadata_status':'output_too_large'}
            raw=json.loads(proc.stdout);fmt=raw.get('format',{});tags=fmt.get('tags',{})
            result={'format':fmt.get('format_name'),'duration':fmt.get('duration'),'container_creation':tags.get('creation_time'),'streams':raw.get('streams',[])}
            device=tags.get('com.apple.quicktime.creationdate')
            if device:
                result['capture_raw']=device
                dt=datetime.fromisoformat(device.replace('Z','+00:00'))
                if 1990<=dt.year<=datetime.now().year+1 and 'T' in device:
                    result.update(capture=dt.isoformat(),capture_source='QuickTime.com.apple.quicktime.creationdate',timezone_known=dt.tzinfo is not None)
        except (OSError,ValueError,TypeError,subprocess.SubprocessError) as e:result['metadata_status']='unavailable';result['metadata_error']=type(e).__name__
        return result
    if kind!='image':return result
    try:
        from PIL import Image
        with Image.open(path) as im:
            result.update(format=im.format,width=im.width,height=im.height)
            ex=im.getexif(); sub=ex.get_ifd(34665) if 34665 in ex else {}
            for tag,key in ((36868,'digitized'),(306,'modified')):
                try:
                    stamp=datetime.strptime(str(sub.get(tag,ex.get(tag))).strip(' \0'),'%Y:%m:%d %H:%M:%S')
                    if 1900<=stamp.year<=datetime.now().year+1:result[key]=stamp.isoformat()
                except ValueError:pass
            raw=sub.get(36867,ex.get(36867));off=sub.get(36881,ex.get(36881))
            fraction=sub.get(37521,ex.get(37521))
            if isinstance(raw,str):
                result['capture_raw']=raw
                dt=datetime.strptime(raw.strip(' \0'),'%Y:%m:%d %H:%M:%S')
                if isinstance(fraction,str) and re.fullmatch('[0-9]{1,9}',fraction.strip()):
                    result['subsecond_original']=fraction.strip()
                    dt=dt.replace(microsecond=int(fraction.strip()[:6].ljust(6,'0')))
                if 1900<=dt.year<=datetime.now().year+1:
                    if isinstance(off,str) and re.fullmatch(r'[+-](?:(?:0\d|1[0-3]):[0-5]\d|14:00)',off):
                        dt=dt.replace(tzinfo=timezone((1 if off[0]=='+' else -1)*timedelta(hours=int(off[1:3]),minutes=int(off[4:6]))))
                    result.update(capture=dt.isoformat(),capture_source='EXIF.DateTimeOriginal',timezone_known=dt.tzinfo is not None)
    except Exception as e:result['metadata_status']='unavailable';result['metadata_error']=type(e).__name__
    return result

def time_evidence(entries):
    """Resolve device timestamps from a blob and its direct message siblings only."""
    candidates={}
    invalid=False
    for direct,body in entries:
        meta=body.get('metadata') or {}
        if not meta.get('capture'):continue
        if meta.get('capture_source') not in ('EXIF.DateTimeOriginal','QuickTime.com.apple.quicktime.creationdate'):continue
        try:
            dt=datetime.fromisoformat(meta['capture'])
            sent=sent_time(body.get('create_time'))
            placeholder=dt.year in (1900,1904,1970) and (dt.month,dt.day,dt.hour,dt.minute,dt.second)==(1,1,0,0,0)
            if placeholder or dt.year<1900 or dt.year>datetime.now().year+1 or (sent and
                    (dt>sent+timedelta(minutes=5) if dt.tzinfo else dt>sent.replace(tzinfo=None)+timedelta(hours=24))):
                invalid=True;continue
            key=dt.replace(tzinfo=None,microsecond=0)
            candidates.setdefault(key,[]).append((direct,dt,meta['capture_source']))
        except (ValueError,TypeError,OverflowError):invalid=True
    if invalid or len(candidates)>1:return {'time_status':'conflict'}
    if not candidates:return {'time_status':'unknown'}
    group=next(iter(candidates.values()))
    if len({dt.utcoffset() for _,dt,_ in group if dt.tzinfo})>1 or len({dt.microsecond for _,dt,_ in group if dt.microsecond})>1:
        return {'time_status':'conflict'}
    direct,dt,field=max(group,key=lambda v:(v[0],v[1].tzinfo is not None,v[1].microsecond))
    return dict(capture=dt.isoformat(),capture_source=field,timezone_known=dt.tzinfo is not None,
                time_status='direct' if direct else 'same_message')


def related_versions(c,rid,digests):
    # No joins by name, time, sender or visual similarity. A merged file can
    # reference several different assets, so only photo/video rows link peers.
    rows={h:[] for h in digests}
    if not rows:return rows
    marks=','.join('?' for _ in rows)
    query=f"""SELECT DISTINCT a.digest,b.digest,b.quality,b.body
        FROM r4d_source_versions a JOIN r4d_source_versions b
        USING(rule_id,account,chat,shard,local_id)
        WHERE a.rule_id=? AND a.digest IN ({marks}) AND
        (a.digest=b.digest OR (json_extract(a.body,'$.kind') IN ('image','video')
        AND json_extract(a.body,'$.kind')=json_extract(b.body,'$.kind')))"""
    for h,other,q,body in c.execute(query,(rid,*rows)):
        rows[h].append((other,q,json.loads(body)))
    return rows


def naming_time(c,rid,h):
    versions=related_versions(c,rid,[h])[h]
    return time_evidence((other==h,body) for other,_,body in versions)


def version_page(pilot,rule,view='all',offset=0,compare=None):
    """One saved digest per row. File existence is checked separately on request."""
    from contextlib import closing
    from target_publish import checked,MARKER,MARKER_VALUE
    if view not in ('all','current','history') or type(offset) is not int or not 0<=offset<2**31:
        raise CoreError('INVALID_PAGE')
    if compare is not None and (not isinstance(compare,str) or not re.fullmatch('[0-9a-f]{64}',compare)):
        raise CoreError('INVALID_RECORD_FILTER')
    empty=dict(rows=[],current=0,history=0,total=0)
    db=checked(pilot/'configured.db')
    if not db.is_file():return empty
    if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
    rid=rule.rule_id
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        c.execute('BEGIN')
        tables={t for t, in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {'r4d_publications','r4d_source_versions','items'}<=tables:return empty
        sql="""WITH active AS (
            SELECT digest FROM items WHERE rule_id=? AND state='archived'
            UNION SELECT v.digest FROM items i JOIN r4d_source_versions v
              USING(rule_id,account,chat,shard,local_id)
              WHERE i.rule_id=? AND ((i.state='linked' AND i.quality=v.quality)
                OR (i.state='pending' AND i.reason='MERGED_MEDIA_NOT_DOWNLOADED' AND v.quality='attachment_forward_links_verified'))
        ), files AS (
            SELECT p.digest,p.path,p.size,a.digest IS NOT NULL AS current
            FROM r4d_publications p LEFT JOIN active a ON p.digest=a.digest
            WHERE p.rule_id=? AND p.state='saved'"""
        args=[rid,rid,rid]
        if compare:
            # Restrict comparison to *direct* photo/video siblings, including the chosen version.
            siblings={compare,*[h for h,_,_ in related_versions(c,rid,[compare])[compare]]}
            sql+=" AND p.digest IN ("+','.join('?' for _ in siblings)+")"
            args.extend(sorted(siblings))
        sql+=') '
        current,total=c.execute(sql+'SELECT coalesce(sum(current),0),count(*) FROM files',args).fetchone()
        where={'current':' WHERE current=1','history':' WHERE current=0','all':''}[view]
        page=c.execute(sql+'SELECT * FROM files'+where+' ORDER BY current DESC,path COLLATE NOCASE,digest LIMIT 50 OFFSET ?',(*args,offset)).fetchall()
        related=related_versions(c,rid,[x[0] for x in page])
        retired={h for h, in c.execute("SELECT digest FROM r4d_publications WHERE rule_id=? AND state IN ('retiring','superseded')",(rid,))}
        result=[]
        for h,path,size,active in page:
            versions=related[h]
            direct=[(q,b) for other,q,b in versions if other==h]
            time=time_evidence((other==h,body) for other,_,body in versions)
            sent=sorted({dt.isoformat() for _,b in direct if (dt:=sent_time(b.get('create_time')))})
            extra=set();dims=set();containers=set();names=set()
            for _,b in direct:
                meta=b.get('metadata') or {}
                for key,label in [('digitized','数字化'),('modified','EXIF 修改')]:
                    if meta.get(key):extra.add(label+' '+meta[key])
                if meta.get('container_creation'):containers.add(meta['container_creation'])
                for v in [meta,*meta.get('streams',[])]:
                    if v.get('width') and v.get('height'):dims.add(f"{v['width']} × {v['height']}")
                name=b.get('original_name') or b.get('upstream_name')
                if stamp:=original_timestamp(name):
                    names.add(stamp.isoformat())
            result.append(dict(digest=h,name=Path(path).name,path=path,size=size,current=bool(active),
                qualities=sorted({q for q,_ in direct}),dimensions=sorted(dims),sent=sent[:4],
                extra_times=sorted(extra)[:4],containers=sorted(containers)[:2],filename_times=sorted(names)[:2],
                versions=len({h,*[other for other,_,_ in versions if other not in retired]}),**time))
        return dict(rows=result,current=current,history=total-current,
                    total={'all':total,'current':current,'history':total-current}[view])


def creation_hint(meta):
    for key in ('digitized','container_creation'):
        try:dt=datetime.fromisoformat(meta.get(key))
        except (TypeError,ValueError):continue
        if 1900<=dt.year<=datetime.now().year+1:return dt
    return None

def album_interval(origin,chosen):
    from calendar import monthrange
    if not chosen:return '时间未知','时间未知'
    timed=len(origin)>10
    start=datetime.fromisoformat(origin)
    end=chosen.replace(tzinfo=None,microsecond=0)
    if not timed:start,end=start.date(),end.date()
    def clock(delta):
        hours,seconds=divmod(delta.seconds,3600)
        minutes,seconds=divmod(seconds,60)
        return f'{hours}小时{minutes}分{seconds}秒' if timed else ''
    total=(end-start).days
    if total<0:
        delta=start-end
        return '提前'+(f'{delta.days}天' if delta.days else '')+clock(delta),f'提前{delta.days}天'
    months=(end.year-start.year)*12+end.month-start.month
    def anniversary(n):
        year,m=divmod(start.year*12+start.month-1+n,12)
        return start.replace(year=year,month=m+1,day=min(start.day,monthrange(year,m+1)[1]))
    if anniversary(months)>end:months-=1
    years,rest=divmod(months,12)
    days=(end-anniversary(months)).days
    age=''.join(f'{n}{unit}' for n,unit in ((years,'岁'),(rest,'个月'),(days,'天')) if n)
    return (age+clock(end-anniversary(months))) or '0天',f'{total}天'

def original_timestamp(name):
    if not isinstance(name,str):return None
    match=re.fullmatch(r'(?:(?:IMG|VID|PXL|MVIMG|WX)[_-])?([12][0-9]{7})[_-]?([0-9]{6})(?:[._-][0-9]{1,3})?\.[a-z0-9]{2,5}',name,re.I)
    if not match:return None
    try:stamp=datetime.strptime(''.join(match.groups()),'%Y%m%d%H%M%S')
    except ValueError:return None
    if 1900<=stamp.year<=datetime.now().year+1:return stamp

def album_values(d,chosen):
    people=[p for p in d.get('subjects',[]) if p['enabled']]
    if d.get('origin_date'):people=[dict(name='',mode='child',event=d['origin_date'],start='')]
    parts={key:[] for key in ('时间差','累计天数','姓名时间差','纪念时长','纯时间差')}
    for p in people:
        event=p['event']
        early=p['start'] and (not event or (chosen and chosen.replace(tzinfo=None)<datetime.fromisoformat(event)))
        age,total=album_interval(p['start'] if early else event,chosen)
        duration=age.replace('岁','年')
        label=''
        if chosen and early:label={'child':'孕期','couple':'相恋','event':'开始后'}[p['mode']]
        elif chosen and p['mode']=='couple' and chosen.replace(tzinfo=None)>=datetime.fromisoformat(event):label='婚后'
        if early or p['mode']!='child':age=duration
        for key,value in zip(parts,(age,total,age,duration,age)):
            name=p['name'] if key!='纯时间差' and (len(people)>1 or key=='姓名时间差') else ''
            parts[key].append((name+d.get('name_join','') if name else '')+label+value)
    return {key:d.get('subject_join','&').join(items) for key,items in parts.items()}

def relative_path(rule,options,kind,source,old_rel,h,meta):
    d=validate_options(options); sent=sent_time(source.get('create_time')); capture=None
    if meta.get('capture'):
        try:capture=datetime.fromisoformat(meta['capture'])
        except (ValueError,TypeError):pass
    hint=original_timestamp(source.get('original_name') or source.get('upstream_name')) if d['time_policy']=='filename' and not capture else None
    chosen=capture if d['time_policy'] in ('auto','filename') and capture else hint or sent
    created=creation_hint(source.get('metadata') or {}) if d['time_policy']=='created' else None
    if created:chosen=created
    def fmt(dt,pattern):return dt.strftime(pattern) if dt else '时间未知'
    original=source.get('original_name')
    values={'群聊':rule.display_name,'前缀':d['prefix'],'素材日期':fmt(chosen,'%Y%m%d'),'素材时间':fmt(chosen,'%H%M%S'),'拍摄日期':fmt(capture,'%Y%m%d'),'拍摄时间':fmt(capture,'%H%M%S'),'发送日期':fmt(sent,'%Y%m%d'),'发送时间':fmt(sent,'%H%M%S'),'发送者':source.get('sender') or '未知发送者','类型':KINDS[kind],'原名':PureWindowsPath(original).stem if original else '原名未知','短摘要':h[:12],'时间来源':'创建时间' if created else '拍摄时间' if chosen is capture and capture else '发送时间' if sent else '时间未知'}
    if hint:values['时间来源']='原文件名'
    values['主题名']=d.get('topic_before','')+(d.get('topic_override') or rule.display_name)+d.get('topic_after','')
    if d.get('origin_date') or d.get('subjects'):values.update(album_values(d,chosen))
    ext=old_rel.suffix.lower()
    if not re.fullmatch(r'\.[a-z0-9]{1,10}',ext):raise CoreError('INVALID_BLOB_EXTENSION')
    if kind=='file':name=safe_name(PureWindowsPath(original).stem if original else old_rel.stem)+ext
    else:
        template=d[kind+'_template']
        if '{纯时间差}' in template and not values.get('纯时间差'):
            template='｜'.join(part for part in template.split('｜') if part!='{纯时间差}')
            values['纯时间差']=''
            if not template.strip():raise CoreError('INVALID_NAME_TEMPLATE')
        template=template.replace('｜',d.get('album_sep','｜'))
        raw=re.sub(r'\{([^{}]+)\}',lambda m:values[m[1]],template)
        name=safe_name(raw)+ext
        if len(raw)>64 and any(t in template for t in ('{主题名}','{纯时间差}','{姓名时间差}','{时间差}','{累计天数}','{纪念时长}')):
            # Preserve the time suffix in long multi-person names.
            clean=re.sub(r'[<>:"/\\|?*\x00-\x1f]','_',raw).strip(' .')
            while len(clean.encode('utf-16-le'))>360:
                mid=len(clean)//2
                clean=clean[:mid-1]+'…'+clean[mid+1:]
            if len(clean)>64:name=clean+ext
    parts=[]
    if d['group_folder']:parts.append(safe_name(d['folder_name'] or rule.display_name))
    if d.get('three_folders'):
        media={'.jpg','.jpeg','.heic','.heif','.png','.gif','.webp','.bmp','.tif','.tiff','.avif','.mp4','.m4v','.mov','.mkv','.avi','.wmv','.webm','.mpeg','.mpg','.3gp'}
        programs={'.zip','.7z','.rar','.tar','.gz','.xz','.bz2','.tgz','.iso','.exe','.msi','.msix','.apk','.dmg','.pkg','.deb','.rpm','.appx','.cab','.ipa'}
        parts.append('媒体类' if kind in ('image','video') or ext in media else '程序类' if ext in programs else '文档类')
    elif d['by_type']:parts.append(KINDS[kind])
    if d['date_layout']!='none':
        if chosen:parts.extend(chosen.strftime('%Y/%m/%d').split('/')[:{'year':1,'month':2,'day':3}[d['date_layout']]])
        else:parts.append('日期未知')
    if d['by_sender']:parts.append(safe_name(source.get('sender') or '未知发送者'))
    return Path(*parts,name)

SCHEMA='''CREATE TABLE IF NOT EXISTS r4d_source_versions(rule_id TEXT, account TEXT, chat TEXT, shard TEXT, local_id INTEGER, digest TEXT, quality TEXT, body TEXT NOT NULL, PRIMARY KEY(rule_id,account,chat,shard,local_id,digest,quality));
CREATE TABLE IF NOT EXISTS r4d_publications(rule_id TEXT,digest TEXT,path TEXT NOT NULL,revision INTEGER NOT NULL,size INTEGER NOT NULL,state TEXT NOT NULL,updated TEXT NOT NULL,PRIMARY KEY(rule_id,digest));
CREATE TABLE IF NOT EXISTS r4d_restore_exclusions(rule_id TEXT,digest TEXT,PRIMARY KEY(rule_id,digest));
CREATE TABLE IF NOT EXISTS r4d_publication_events(id INTEGER PRIMARY KEY,rule_id TEXT,digest TEXT,path TEXT,state TEXT,updated TEXT);
'''
def init(c):
    # Avoid executescript's implicit transaction commit.
    for statement in SCHEMA.split(';'):
        if statement.strip():c.execute(statement)

def now():return datetime.now(timezone.utc).isoformat()

def file_stamp(path):
    from target_publish import checked
    s=checked(path).stat()
    if not stat.S_ISREG(s.st_mode) or not s.st_ino or s.st_nlink!=1:return None
    return f'{s.st_dev}:{s.st_ino}:{s.st_mtime_ns}'


def record_source(c,r,m,result,*,created=None):
    init(c)
    from dataclasses import asdict
    body=asdict(m);body.update(original_name=result.original_name if m.kind in ('file','file_candidate') else None,upstream_name=result.original_name,source_path=result.path,source_path_kind='temporary_extraction',size=result.size_bytes,obtained=now(),metadata=metadata(result.path,m.kind))
    from full_media import SOURCE_FILE,PEER_IMAGE,PEER_VIDEO
    if result.quality in ('manual_image','manual_video'):
        body.update(provenance='manual_user_confirmed',source_path=None,source_path_kind='manual_import')
    if result.quality in (PEER_IMAGE,PEER_VIDEO):
        body.update(provenance="peer_media",peer=asdict(result.source),peer_quality=result.source_quality)
    if result.quality in SOURCE_FILE.values():body['provenance']='source_file_reference'
    if created is not None and m.kind in ('image','video'):
        body['created_payload']=file_stamp(created)
    key=(r.rule_id,*m.key,result.sha256,result.quality)
    existing=c.execute('SELECT body FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND digest=? AND quality=?',key).fetchone()
    if existing and json.loads(existing[0]).get('provenance')=='legacy_backfill':
        # Actual acquisition may enrich a reconstructed observation, but the legacy evidence remains separate.
        body['provenance']='live_acquisition'
        body['historical_backfill']=json.loads(existing[0])
        c.execute('UPDATE r4d_source_versions SET body=? WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND digest=? AND quality=?',(json.dumps(body,ensure_ascii=False),*key))
    else:c.execute('INSERT OR IGNORE INTO r4d_source_versions VALUES(?,?,?,?,?,?,?,?)',(*key,json.dumps(body,ensure_ascii=False)))

def publication(c,rid,h):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_publications'").fetchone():return None
    return c.execute('SELECT path,revision,size,state FROM r4d_publications WHERE rule_id=? AND digest=?',(rid,h)).fetchone()

def saved(c,rid,h):
    row=publication(c,rid,h);return bool(row and row[3]=='saved')

def put(c,r,h,path,size,state,*,ownership=None):
    with c:
        c.execute('INSERT INTO r4d_publications VALUES(?,?,?,?,?,?,?) ON CONFLICT(rule_id,digest) DO UPDATE SET path=excluded.path,revision=excluded.revision,size=excluded.size,state=excluded.state,updated=excluded.updated',(r.rule_id,h,str(path),r.revision,size,state,now()))
        c.execute('INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,?,?)',(r.rule_id,h,str(path),state,now()))

        if ownership:
            c.execute('INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,?,?)',
                      (r.rule_id,h,str(path),'owned:'+json.dumps(ownership),now()))

def local_state(root,path,h,size):
    from target_publish import checked
    try:
        checked(root);checked(path)
        if not path.is_relative_to(root):return 'outside_current_root'
        if not stat.S_ISDIR(root.stat().st_mode):return 'unavailable'
        try:s=path.stat()
        except FileNotFoundError:return 'missing'
        if not stat.S_ISREG(s.st_mode) or s.st_size!=size:return 'changed'
        return 'present' if digest(path)==h else 'changed'
    except (OSError,CoreError):return 'unavailable'

def release_outbox(c,rule,pilot,target,src,h,size):
    # Only transient payloads created in single-copy mode are eligible.
    # The durable publication record is the recovery point after a crash.
    from target_publish import checked,verify,relative_blob
    if not src.is_relative_to(pilot/'outbox') or not checked(src).exists():return
    row=publication(c,rule.rule_id,h)
    if not row or row[3]!='saved' or row[2]!=size:return
    blob=c.execute('SELECT path,size FROM blobs WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone()
    if not blob or blob[1]!=size or not blob[0].startswith('outbox/'):return
    if src!=pilot/'outbox'/relative_blob(blob[0],rule.rule_id):return
    dst=checked(Path(row[0]))
    if not dst.is_relative_to(checked(target)):return
    verify(src,h,size)
    verify(dst,h,size)
    if not src.samefile(dst):checked(src).unlink()


def retire_lower_tiers(c,rule,pilot,target,jobs):
    """Scope retirement to direct, ranked upgrades of files this writer created.
    The caller holds the runtime writer lock. Missing/replaced/shared files are protected.
    """
    from scan_recovery import RANK,VIDEO_RANK
    from target_publish import checked,relative_blob,verify
    rid=rule.rule_id
    if not c.execute("SELECT 1 FROM sqlite_master WHERE name='media_versions'").fetchone():return
    rows=c.execute("""SELECT DISTINCT v.digest,i.digest,v.quality,i.quality,p.path,p.size,p.state,b.path
        FROM media_versions v JOIN items i USING(rule_id,account,chat,shard,local_id)
        JOIN r4d_publications p ON p.rule_id=v.rule_id AND p.digest=v.digest
        JOIN blobs b ON b.rule_id=v.rule_id AND b.digest=v.digest
        WHERE v.rule_id=? AND i.account=? AND i.chat=? AND i.state='archived'
          AND v.digest<>i.digest AND p.state IN ('saved','retiring')""",(rid,rule.account,rule.chat)).fetchall()
    for old,new,low,high,path,size,state,rel in rows:
        ranks=RANK if low in RANK else VIDEO_RANK
        if new not in jobs or low not in ranks or ranks.get(high,0)<=ranks[low]:continue
        # Every other message that depended on this content must already have a valid replacement.
        owners=c.execute('''SELECT i.digest,p.path,p.size,p.state FROM media_versions v
            JOIN items i USING(rule_id,account,chat,shard,local_id)
            LEFT JOIN r4d_publications p ON p.rule_id=i.rule_id AND p.digest=i.digest
            WHERE v.rule_id=? AND v.digest=?''',(rid,old)).fetchall()
        if any(h==old or saved_state!='saved' or local_state(target,Path(name),h,n)!='present'
               for h,name,n,saved_state in owners):continue
        if c.execute("SELECT 1 FROM r4d_publications WHERE rule_id<>? AND path=? COLLATE NOCASE AND state IN ('saved','intent')",(rid,path)).fetchone():continue
        if c.execute('SELECT 1 FROM items WHERE rule_id=? AND digest=?',(rid,old)).fetchone():continue
        if c.execute("""SELECT 1 FROM r4d_source_versions v JOIN items i USING(rule_id,account,chat,shard,local_id)
                        WHERE v.rule_id=? AND v.digest=? AND (i.state='linked' OR (i.state='pending' AND i.reason='MERGED_MEDIA_NOT_DOWNLOADED'))""",(rid,old)).fetchone():continue
        event=c.execute("SELECT path,state FROM r4d_publication_events WHERE rule_id=? AND digest=? ORDER BY id DESC LIMIT 1",(rid,old)).fetchone()
        if not event or event[0]!=path or not event[1].startswith('owned:'):continue
        replacement=publication(c,rid,new)
        if not replacement or replacement[3]!='saved':continue
        dst=checked(Path(path));best=checked(Path(replacement[0]))
        if not dst.is_relative_to(target) or not best.is_relative_to(target) or dst==best:continue
        if local_state(target,best,new,replacement[2])!='present':continue
        owner=json.loads(event[1][6:])
        if not isinstance(owner,dict) or not owner.get('file'):continue
        files=[(dst,owner['file'])]
        if rel.startswith('archive/'):
            files.append((checked(pilot/'archive'/relative_blob(rel,rid)),owner.get('payload')))
        if any(not stamp or (not p.exists() and state!='retiring') or
               (p.exists() and (file_stamp(p)!=stamp or local_state(pilot if p!=dst else target,p,old,size)!='present'))
               for p,stamp in files):continue
        # A committed intent keeps a crash between unlinks out of missing-file recovery.
        with c:
            if not c.execute("UPDATE r4d_publications SET state='retiring' WHERE rule_id=? AND digest=? AND state IN ('saved','retiring') AND path=?",
                             (rid,old,path)).rowcount:continue
        for p,stamp in files:
            if not p.exists():continue
            verify(best,new,replacement[2])
            verify(p,old,size)
            if file_stamp(p)!=stamp:raise CoreError('UPGRADE_FILE_CHANGED')
            checked(p).unlink()
        with c:
            c.execute("UPDATE r4d_publications SET state='superseded',updated=? WHERE rule_id=? AND digest=?",(now(),rid,old))
            c.execute("DELETE FROM blobs WHERE rule_id=? AND digest=?",(rid,old))
            c.execute("INSERT INTO r4d_publication_events(rule_id,digest,path,state,updated) VALUES(?,?,?,'superseded',?)",(rid,old,path,now()))


def publish_jobs(dbpath,rule,target,pilot,jobs,progress=None,on_saved=None):
    from target_publish import copy_one,verify,checked
    counts=Counter(); reasons=Counter()
    from contextlib import closing
    with closing(sqlite3.connect(dbpath)) as c:
        init(c);c.commit()
        options=rule.layout
        missing_policy=validate_options(options)['missing_policy'] if options is not None else 'ignore'
        for index,(h,(src,legacy,size)) in enumerate(sorted(jobs.items()),1):
            try:
                row=publication(c,rule.rule_id,h)
                if row and row[3]=='saved':
                    if src.is_relative_to(pilot/'outbox') and checked(src).exists() and local_state(target,Path(row[0]),h,size)=='present':
                        release_outbox(c,rule,pilot,target,src,h,size)
                    if missing_policy=='ignore' or c.execute('SELECT 1 FROM r4d_restore_exclusions WHERE rule_id=? AND digest=?',(rule.rule_id,h)).fetchone():counts['history_skipped']+=1;continue
                    dst=Path(row[0]);state=local_state(target,dst,h,size)
                    if state=='present':counts['already_present']+=1;continue
                    if state!='missing':counts[state]+=1;continue
                    if missing_policy=='ask':counts['missing_needs_confirmation']+=1;continue
                    if src.is_relative_to(pilot/'outbox') and not checked(src).exists():
                        counts['missing_needs_confirmation']+=1;continue
                    outcome=copy_one(src,dst,h,size);put(c,rule,h,dst,size,'saved');counts[outcome]+=1
                    release_outbox(c,rule,pilot,target,src,h,size)
                    if on_saved and outcome=='published':on_saved(dst)
                    continue
                if row and row[3]=='intent':dst=Path(row[0]);checked(dst)
                else:
                    from r4e_legacy import held
                    if held(c,rule.rule_id,h):counts['legacy_unknown']+=1;continue
                    source=c.execute("SELECT body FROM r4d_source_versions WHERE rule_id=? AND digest=? ORDER BY CASE json_extract(body,'$.provenance') WHEN 'source_file_reference' THEN 3 WHEN 'peer_media' THEN 2 WHEN 'forward_reference' THEN 2 WHEN 'forward_local_record' THEN 2 WHEN 'legacy_backfill' THEN 1 ELSE 0 END,account,chat,shard,local_id,quality LIMIT 1",(rule.rule_id,h)).fetchone()
                    if local_state(target,legacy,h,size)=='present':
                        put(c,rule,h,legacy,size,'saved');counts['legacy_verified']+=1
                        release_outbox(c,rule,pilot,target,src,h,size);continue
                    if not source:
                        # Archived before the ledger existed. Missing prior publication cannot be inferred.
                        counts['legacy_unknown']+=1;continue
                    body=json.loads(source[0]);kind=body.get('media_kind') or ('file' if body['kind']=='file_candidate' else body['kind'])
                    dst=legacy if options is None or validate_options(options)['legacy_layout'] else target/relative_path(rule,options,kind,body,src,h,naming_time(c,rule.rule_id,h))
                    # No overwrite; stable disambiguator for a different existing file.
                    if local_state(target,dst,h,size)=='changed':dst=dst.with_name(dst.stem+'__'+h[:16]+dst.suffix)
                if not dst.is_relative_to(target):raise CoreError('PUBLICATION_OUTSIDE_CURRENT_ROOT')
                checked(dst);verify(src,h,size)
                put(c,rule,h,dst,size,'intent')
                outcome=copy_one(src,dst,h,size)
                ownership=None
                if outcome=='published' and (not row or row[3]=='superseded') and body.get('created_payload'):
                    ownership={'file':file_stamp(dst),'payload':body['created_payload']}
                put(c,rule,h,dst,size,'saved',ownership=ownership);counts[outcome]+=1
                release_outbox(c,rule,pilot,target,src,h,size)
                if on_saved and outcome=='published':on_saved(dst)
            except (OSError,CoreError,ValueError,KeyError,sqlite3.Error) as e:
                counts['failed']+=1;reasons[str(e) if isinstance(e,CoreError) else type(e).__name__]+=1
            finally:
                if progress:progress(index,len(jobs),dict(counts))
        try:retire_lower_tiers(c,rule,pilot,target,jobs)
        except (OSError,CoreError,ValueError,sqlite3.Error) as e:
            counts['failed']+=1;reasons['UPGRADE_RETIREMENT_INCOMPLETE']+=1
    return counts,reasons


def list_records(pilot,rule,offset=0,limit=50,*,query="",publication_filter="all",sort="newest",kind_filter="all"):
    from contextlib import closing
    from target_publish import checked,MARKER,MARKER_VALUE
    if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:raise CoreError('INVALID_PAGE')
    if not isinstance(query,str) or len(query)>256 or publication_filter not in ('all','materials','multiple','excluded','saved','unknown','intent','pending','handled') or sort not in ('newest','oldest','kind','archive_state','quality','publication_state','path') or kind_filter not in ('all','image','video','file','unknown'):raise CoreError('INVALID_RECORD_FILTER')
    db=checked(pilot/'configured.db')
    if not db.is_file():return {'total':0,'rows':[],'archive_status':'database_missing','unfiltered_total':0}
    if not checked(pilot/MARKER).is_file() or (pilot/MARKER).read_text()!=MARKER_VALUE:raise CoreError('PILOT_OWNERSHIP_MISMATCH')
    with closing(sqlite3.connect(db.as_uri()+'?mode=ro',uri=True)) as c:
        # Count and page must describe the same read snapshot.
        c.execute("BEGIN")
        records=[]
        tables={x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        has_sources='r4d_source_versions' in tables
        has_pub='r4d_publications' in tables
        join=' LEFT JOIN r4d_publications p ON p.rule_id=i.rule_id AND p.digest=i.digest' if has_pub else ''
        retired={h for h, in c.execute("SELECT digest FROM r4d_publications WHERE rule_id=? AND state IN ('retiring','superseded')",(rule.rule_id,))} if has_pub else set()
        state_expr="COALESCE(p.state,'unknown')" if has_pub else "'unknown'"
        # Prefer the extracted source's type, then the original observed message. No guessing from filename.
        def identity(alias):return f"{alias}.rule_id=i.rule_id AND {alias}.account=i.account AND {alias}.chat=i.chat AND {alias}.shard=i.shard AND {alias}.local_id=i.local_id"
        kind_sources=[]
        if has_sources:kind_sources.append(f"(SELECT COALESCE(json_extract(v.body,'$.media_kind'),json_extract(v.body,'$.kind')) FROM r4d_source_versions v WHERE {identity('v')} AND i.state<>'pending' AND (i.digest IS NULL OR v.digest=i.digest) ORDER BY v.digest,v.quality LIMIT 1)")
        if 'observed_messages' in tables:kind_sources.append(f"(SELECT json_extract(o.body,'$.kind') FROM observed_messages o WHERE {identity('o')} LIMIT 1)")
        observed_time=(f"(SELECT json_extract(o.body,'$.create_time') FROM observed_messages o WHERE {identity('o')} LIMIT 1)"
                       if 'observed_messages' in tables else 'NULL')
        kind_expr="COALESCE("+",".join(kind_sources+["'unknown'"])+")" if kind_sources else "'unknown'"
        # Expand a linked parent (or partially extracted merged-forward parent) before filtering and paging.
        # Unlike quality upgrades, different digests here correspond to different files.
        items='items'
        if has_sources:
            items="""(SELECT * FROM items WHERE state<>'linked'
                      UNION ALL
                      SELECT x.rule_id,x.account,x.chat,x.shard,x.local_id,x.seq,'linked' AS state,NULL AS reason,v.digest,
                             COALESCE(json_extract(v.body,'$.media_quality'),v.quality) AS quality
                      FROM items x JOIN r4d_source_versions v USING(rule_id,account,chat,shard,local_id)
                      WHERE (x.state='linked' AND x.quality=v.quality)
                         OR (x.state='pending' AND x.reason='MERGED_MEDIA_NOT_DOWNLOADED' AND v.quality='attachment_forward_links_verified'))"""
        where=['i.rule_id=?'];params=[rule.rule_id]
        if kind_filter!='all':
            if kind_filter=='file':where.append(kind_expr+" IN ('file','file_candidate')")
            elif kind_filter=='unknown':where.append(kind_expr+" NOT IN ('image','video','file','file_candidate')")
            else:where.append(kind_expr+'=?');params.append(kind_filter)
        if publication_filter=='materials':where.append("i.state<>'excluded'")
        elif publication_filter=='multiple':
            # Only alternative content for the same archived message, never linked attachments.
            where.append("i.state='archived' AND EXISTS (SELECT 1 FROM r4d_source_versions v WHERE "+
                         identity('v')+" AND v.digest<>i.digest"+(" AND NOT EXISTS (SELECT 1 FROM r4d_publications z WHERE z.rule_id=v.rule_id AND z.digest=v.digest AND z.state IN ('retiring','superseded'))" if has_pub else "")+")" if has_sources else '0')
        elif publication_filter=='excluded':where.append("i.state='excluded'")
        elif publication_filter=='handled':where.append("i.state='handled'")
        elif publication_filter=='pending':where.append("i.state='pending'")
        elif publication_filter!='all':where.append(state_expr+'=?');params.append(publication_filter)
        if query.strip():
            # instr treats wildcard characters as literals. Match before pagination.
            cols=['CAST(i.local_id AS TEXT)','i.digest','i.quality','i.state']+(['p.path'] if has_pub else [])
            terms=[f"instr(lower(coalesce({col},'')),lower(?))>0" for col in cols];params.extend([query.strip()]*len(cols))
            if has_sources:
                terms.append(f"EXISTS (SELECT 1 FROM r4d_source_versions v WHERE {identity('v')} AND (i.state<>'linked' OR v.digest=i.digest) AND instr(lower(v.body),lower(?))>0)");params.append(query.strip())
            where.append('('+' OR '.join(terms)+')')
        source=' FROM '+items+' i'+join+' WHERE '+' AND '.join(where)
        total=c.execute('SELECT count(*)'+source,params).fetchone()[0]
        unfiltered=c.execute('SELECT count(*) FROM '+items+' WHERE rule_id=?',(rule.rule_id,)).fetchone()[0]
        bound=bool(c.execute('SELECT 1 FROM rule_bindings WHERE id=?',(rule.rule_id,)).fetchone())
        # Fixed expressions only, never interpolate a user-provided SQL fragment.
        order={"newest":"i.seq DESC","oldest":"i.seq ASC","kind":kind_expr+" ASC",
               "archive_state":"i.state ASC","quality":"i.quality ASC",
               "publication_state":state_expr+" ASC","path":("COALESCE(p.path,'') COLLATE NOCASE ASC" if has_pub else "i.seq ASC")}[sort]
        for account,chat,shard,lid,seq,state,h,quality,reason,kind,observed_at in c.execute('SELECT i.account,i.chat,i.shard,i.local_id,i.seq,i.state,i.digest,i.quality,i.reason,'+kind_expr+','+observed_time+source+f' ORDER BY {order},i.account,i.chat,i.shard,i.local_id,i.digest LIMIT ? OFFSET ?',(*params,limit,offset)):
            pub=publication(c,rule.rule_id,h) if h else None
            versions=[{'digest':v[0],'quality':v[1],'source':json.loads(v[2])} for v in c.execute('SELECT digest,quality,body FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? ORDER BY digest,quality',(rule.rule_id,account,chat,shard,lid))] if has_sources else []
            versions=[v for v in versions if v['digest'] not in retired]
            if state=='linked':versions=[v for v in versions if v['digest']==h]
            elif state=='pending' and not h:versions=[]
            times={when for version in versions if (when:=sent_time(version['source'].get('create_time'))) is not None}
            if (when:=sent_time(observed_at)) is not None:times.add(when)
            sent_at=next(iter(times)).isoformat() if len(times)==1 else None
            capture=time_evidence((v['digest']==h,v['source']) for v in versions).get('capture') if h else None
            records.append({'capture':capture,'kind':kind,'versions':versions,'account':account,'chat':chat,'shard':shard,'local_id':str(lid),'seq':str(seq),'sent_at':sent_at,'archive_state':state,'pending_reason':reason if state in ('pending','handled') else None,'digest':h,'quality':quality,'path':pub[0] if pub else None,'publication_state':pub[3] if pub else 'unknown','revision':pub[1] if pub else None})
        return {'total':total,'rows':records,'unfiltered_total':unfiltered,'archive_status':'ready' if unfiltered else ('rule_empty' if bound else 'rule_unbound')}


def preview_reorg(dbpath,rule,target,digests,*,source_roots=None):
    """Bounded, read-only plan for verified existing publications; never restore missing files."""
    from contextlib import closing
    from target_publish import checked
    target=checked(target);dbpath=checked(dbpath)
    opts=validate_options(rule.layout) if rule.layout is not None else None
    legacy=opts is None or opts['legacy_layout']
    roots=tuple(checked(p) for p in (source_roots or (target,)))
    if not isinstance(digests,list) or not 1<=len(digests)<=100 or any(not isinstance(h,str) or not re.fullmatch('[0-9a-f]{64}',h) for h in digests) or len(set(digests))!=len(digests):raise CoreError('INVALID_REORG_SELECTION')
    jobs=[]; reserved={}
    with closing(sqlite3.connect(dbpath.as_uri()+'?mode=ro',uri=True)) as c:
        for h in sorted(digests):
            row=publication(c,rule.rule_id,h)
            if not row or row[3]!='saved':jobs.append({'digest':h,'state':'unknown_publication'});continue
            old=Path(row[0]);base=next((p for p in sorted(roots,key=lambda p:len(p.parts),reverse=True) if old.is_relative_to(p)),None);state=local_state(base,old,h,row[2]) if base else 'outside_historical_roots';job={'digest':h,'old':str(old),'size':row[2],'state':state}
            if state!='present':jobs.append(job);continue
            source=c.execute("SELECT body FROM r4d_source_versions WHERE rule_id=? AND digest=? ORDER BY CASE WHEN json_extract(body,'$.provenance') IN ('source_file_reference','forward_reference','forward_local_record','peer_media') THEN 1 ELSE 0 END,account,chat,shard,local_id,quality LIMIT 1",(rule.rule_id,h)).fetchone()
            if legacy:
                dst=target/old.relative_to(base)
            else:
                if not source:job['state']='unknown_source_metadata';jobs.append(job);continue
                body=json.loads(source[0]);kind=body.get('media_kind') or ('file' if body['kind']=='file_candidate' else body['kind'])
                dst=target/relative_path(rule,rule.layout,kind,body,old,h,naming_time(c,rule.rule_id,h))
            key=str(dst).casefold()
            if local_state(target,dst,h,row[2])=='changed' or key in reserved and reserved[key]!=h:
                dst=dst.with_name(dst.stem+'__'+h[:16]+dst.suffix);key=str(dst).casefold()
            target_state=local_state(target,dst,h,row[2]);job['new']=str(dst)
            if str(old).casefold()==str(dst).casefold():job['state']='unchanged'
            elif target_state not in ('present','missing') or key in reserved and reserved[key]!=h:job['state']='target_conflict'
            else:job['state']='ready';reserved[key]=h
            jobs.append(job)
    return {'rule_id':rule.rule_id,'revision':rule.revision,'jobs':jobs,'keep_old':True}


def execute_reorg(dbpath,rule,target,digests,expected,*,approved=False,source_roots=None):
    """Copy-only checkpoint implementation, caller must hold existing writer lock.
    New file verified before current mapping commits. Old copies always remain.
    """
    from contextlib import closing
    from target_publish import copy_one,verify,checked
    if approved is not True:raise CoreError('REORG_APPROVAL_REQUIRED')
    plan=preview_reorg(dbpath,rule,target,digests,source_roots=source_roots)
    if expected!=plan:raise CoreError('REORG_PLAN_CHANGED')
    results=[]
    with closing(sqlite3.connect(checked(dbpath))) as c:
        for job in plan['jobs']:
            if job['state']!='ready':results.append({'digest':job['digest'],'state':job['state']});continue
            h=job['digest'];src=Path(job['old']);dst=Path(job['new']);size=job['size']
            try:
                # Both paths constrained to selected target and original bytes re-verified.
                if not any(src.is_relative_to(p) for p in (source_roots or (target,))) or not dst.is_relative_to(target):raise CoreError('REORG_OUTSIDE_ROOT')
                verify(src,h,size);copy_one(src,dst,h,size);put(c,rule,h,dst,size,'saved')
                results.append({'digest':h,'state':'copied_verified'})
            except (CoreError,OSError,sqlite3.Error) as e:results.append({'digest':h,'state':'failed','reason':str(e) if isinstance(e,CoreError) else type(e).__name__})
    return results
