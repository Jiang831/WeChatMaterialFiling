"""P3 bounded local media collection. Explicit quality policy; no GUI or cursor commit."""
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
import hashlib, json, os, re, shutil, subprocess, tempfile, warnings, xml.etree.ElementTree as ET
from adapter import Result, AdapterError, Message
from adapter.core import call
from collection_core import CoreError, digest
from collection_pilot import attachment, pending, REASONS
from configured_pilot import ConfiguredCollector
from media_equivalence import jpeg_layout, decode_video, rotation_probe
from offline_media_audit import mp4_boxes

IMAGE_POLICIES=('original_only','local_high','all')
VIDEO_POLICIES=('confirmed_high_only','prefer_high','all')
IMAGE_QUALITIES={'original':'image_original_tier_decoded','mid':'image_mid_cache_decoded','thumb':'image_thumbnail_decoded','mid_png':'image_mid_wxgf_rgb_png'}
VIDEO_RAW='video_raw_message_verified'
VIDEO_HD='video_raw_hd_verified'
IMAGE_EXACT='image_original_message_verified'
SOURCE_FILE={'image':'image_source_file_verified','video':'video_source_file_hd_verified'}
PEER_IMAGE='image_peer_original_verified'
PEER_VIDEO='video_peer_raw_hd_verified'
FORWARD_LOCAL_IMAGE='image_forward_record_verified'
FORWARD_LOCAL_VIDEO='video_forward_record_verified'
FORWARD_LOCAL_FILE='file_forward_record_verified'
VIDEO_QUALITIES={'video_cache_decoded',VIDEO_RAW,VIDEO_HD,PEER_VIDEO,SOURCE_FILE['video'],FORWARD_LOCAL_VIDEO}


def media_allowed(quality,kind,policy,kinds):
    if kind not in kinds:return False
    if quality=='manual_image':return kind=='image' and policy.image!='original_only'
    if quality=='manual_video':return kind=='video' and policy.video!='confirmed_high_only'
    if quality in SOURCE_FILE.values():return 'file' in kinds and quality==SOURCE_FILE.get(kind)
    if kind=='image':
        if quality in (PEER_IMAGE,FORWARD_LOCAL_IMAGE):return policy.image!='original_only'
        return quality==IMAGE_EXACT or (quality in IMAGE_QUALITIES.values() and
            (policy.image=='all' or policy.image=='local_high' and quality!=IMAGE_QUALITIES['thumb']))
    return kind=='video' and quality in VIDEO_QUALITIES and (quality in (VIDEO_HD,PEER_VIDEO) or policy.video!='confirmed_high_only')

FORWARDED_FILE='attachment_forward_reference_verified'
FORWARDED_GROUP='attachment_forward_links_verified'
FORWARD_PENDING='MERGED_FILE_SOURCE_UNCONFIRMED'
FORWARD_NOT_DOWNLOADED='MERGED_MEDIA_NOT_DOWNLOADED'
INCREMENTAL_LOCAL_PROBE_REASONS=('MEDIA_NOT_AVAILABLE',FORWARD_PENDING,FORWARD_NOT_DOWNLOADED,'MERGED_RECORD_UNCONFIRMED')
VIDEO_EXPIRED='VIDEO_EXPIRED_OR_DELETED'
RAW_EXPIRED='VIDEO_ORIGINAL_EXPIRED'
EXTRA_REASONS={VIDEO_EXPIRED,RAW_EXPIRED,'VIDEO_EMPTY_PLACEHOLDER','MEDIA_DECODE_FAILED','MEDIA_VALIDATOR_UNAVAILABLE','MEDIA_TYPE_MISMATCH','MEDIA_SIZE_LIMIT','IMAGE_ORIGINAL_UNCONFIRMED','VIDEO_HIGH_QUALITY_UNCONFIRMED','MERGED_RECORD_UNCONFIRMED','MERGED_FILE_SOURCE_UNCONFIRMED',FORWARD_NOT_DOWNLOADED}
# Known top-level app message subtypes; unknown or contradictory stays pending.
NONFILE_TYPES={3,4,5,7,8,33,36,57}
STRUCTURED_CARDS={50:'finder_profile',51:'finder_post',53:'solitaire',63:'finder_live',87:'text_notice'}


def one_text(node,tag):
    fields=node.findall(tag)
    return (fields[0].text or '').strip() if len(fields)==1 and not len(fields[0]) else ''


def mini_program_preview(app,attachment):
    """Recognise only the thumbnail envelope on a verified type-33 card."""
    info=app.findall('weappinfo')
    if len(info)!=1 or not one_text(info[0],'username') or not one_text(info[0],'pagepath'):
        return False
    fields={'totallen','attachid','emoticonmd5','fileext','cdnthumburl','cdnthumbmd5',
            'cdnthumblength','cdnthumbwidth','cdnthumbheight','cdnthumbaeskey','aeskey','encryver'}
    if len(attachment)!=len(fields) or {node.tag for node in attachment}!=fields:
        return False
    if any(len(node) or node.attrib or (node.tail or '').strip() for node in attachment):
        return False
    if any(one_text(attachment,k) for k in ('attachid','fileext','emoticonmd5')):
        return False
    if any(one_text(attachment,k)!='0' for k in ('totallen','encryver')):
        return False
    return bool(one_text(attachment,'cdnthumburl') and
                re.fullmatch('[0-9a-fA-F]{32}',one_text(attachment,'cdnthumbmd5')) and
                all(re.fullmatch('[1-9][0-9]{0,8}',one_text(attachment,k))
                    for k in ('cdnthumblength','cdnthumbwidth','cdnthumbheight')))


def preview_only(app, subtype):
    """Verified link/media share with a thumbnail, no transferable file fields."""
    if subtype==57 and one_text(app,'title') and one_text(app,'refermsg/type')=='49' and one_text(app,'refermsg/content') and one_text(app,'refermsg/svrid').isdigit():
        records=app.findall('recorditem')
        if len(records)!=1 or records[0].attrib or len(records[0]) or (records[0].text or '').strip():return False
        return not has_attachment_payload(app,notice_entries=records)
    if subtype not in (3,4,5,33) or not one_text(app,'title'):return False
    if subtype==33:
        if not one_text(app,'weappinfo/username') or not one_text(app,'weappinfo/pagepath'):return False
    elif not re.match(r'https?://[^/]+',one_text(app,'url')):return False
    attachments=list(app.iter('appattach'))
    if len(attachments)!=1 or attachments!=app.findall('appattach'):return False
    att=attachments[0]
    if att.attrib or (att.text or '').strip() or len(att)!=len({x.tag for x in att}):return False
    allowed={'cdnthumburl','cdnthumbmd5','cdnthumbheight','cdnthumbwidth','cdnthumblength',
             'cdnthumbaeskey','aeskey','filekey','encryver','attachid','fileext','islargefilemsg'}
    if any(x.tag not in allowed or len(x) or x.attrib or (x.tail or '').strip() for x in att):return False
    if not one_text(att,'cdnthumburl') or not re.fullmatch('[a-fA-F0-9]{32}',one_text(att,'cdnthumbmd5')):return False
    if any(x.tag in ('cdnthumbheight','cdnthumbwidth','cdnthumblength') and
           not re.fullmatch('[1-9][0-9]{0,8}',one_text(att,x.tag)) for x in att):return False
    if any(one_text(att,k) not in ('','0') for k in ('attachid','fileext','islargefilemsg')):return False
    if one_text(att,'filekey') and not (one_text(att,'aeskey') and one_text(att,'cdnthumblength')):return False
    # Check the rest of the envelope independently, including nested records.
    outer=ET.Element('appmsg')
    outer.extend(x for x in app if x is not att)
    return not has_attachment_payload(outer)


def has_attachment_payload(app,*,notice_entries=(),mini_card=False):
    # Empty appattach placeholders are common on shares. Never discard a
    # card containing an attachment identifier, payload or nested record.
    attachments=app.findall('appattach')
    if len(attachments)>1:return True
    if any(x.tag in ('recorditem','recordxml','recordinfo','dataitem','datalist') and x not in notice_entries for x in app.iter()):return True
    for x in app.iter():
        if x.tag in ('attachid','cdnattachurl','fileext','filemd5','filekey','fileuploadtoken','totallen') and (
                len(x) or (x.text or '').strip() not in ('','0')):return True
    if (mini_card and len(attachments)==1 and not attachments[0].attrib and
            not (attachments[0].text or '').strip() and mini_program_preview(app,attachments[0])):
        return any(x not in attachments for x in app.iter('appattach'))
    return any(x not in attachments or x.attrib or (x.text or '').strip() or
               any(len(y) or y.attrib or (y.text or '').strip() not in ('','0') for y in x)
               for x in app.iter('appattach'))


def card_xml(text,tag):
    if not text or len(text)>2*1024*1024 or re.search(r'<!\s*(?:DOCTYPE|ENTITY)',text,re.I):return None
    try:root=ET.fromstring(text)
    except (ET.ParseError,ValueError,LookupError):return None
    return root if root.tag==tag else None


def text_solitaire(app):
    root=card_xml(one_text(app,'extinfo/solitaire_info'),'solitaire')
    if root is None or len(root.findall('content'))!=1:return False
    if not one_text(root,'sid') and not (one_text(root,'au') and one_text(root,'tt') and root.find('hrt') is not None):return False
    if any(x.tag not in ('tt','ex','tl','s','au','hrt','loss','sid','content')
           or x.tag!='content' and len(x) for x in root):return False
    content=root.find('content')
    entries=content.findall('i')
    if not entries or len(content)!=1+len(entries) or one_text(content,'s')!=str(len(entries)):return False
    return all(one_text(item,'u') and one_text(item,'s') and
               all(not len(field) and field.tag in ('u','h','s','t','r','c') for field in item)
               for item in entries)


def text_notice(app):
    """Only recognize the paired HTML formatting resource and identical text.
    A real file, a rich notice or an unrecognized resource remains pending.
    """
    root=card_xml(one_text(app,'announcement'),'group_notice_item')
    title=one_text(app,'textannouncement')
    token=one_text(app,'announcement_id')
    if (root is None or not title or one_text(app,'xmlpuretext')!='1' or not token
            or token!=one_text(root,'announcement_id') or len(root.findall('datalist'))!=1):return False
    entries=root.find('datalist')
    if len(entries)!=2 or entries.get('count','2')!='2' or len(list(root.iter('dataitem')))!=2:return False
    html,plain=entries
    if (html.tag!='dataitem' or html.get('datatype')!='8' or 'htmlid' not in html.attrib
            or one_text(html,'datafmt')!='.htm' or not re.fullmatch('[1-9][0-9]{0,19}',one_text(html,'fullsize'))
            or not re.fullmatch('[a-fA-F0-9]{32}',one_text(html,'fullmd5'))):return False
    # Some clients emit an empty Finder contact placeholder on each notice item.
    for item in (html,plain):
        for card in item.findall('finderShareNameCard'):
            if card.attrib or (card.text or '').strip() or any(
                x.tag not in ('authIconUrl','authJob') or len(x) or x.attrib or (x.text or '').strip() not in ('','0')
                for x in card):return False
            item.remove(card)
    fields={'datafmt','cdn_dataurl','cdn_thumbkey','cdn_datakey','fullmd5','head256md5','fullsize'}
    if (one_text(html,'datatitle').lower().endswith('.htm') and one_text(html,'filetype').isdigit()
            and one_text(html,'head256md5') and one_text(html,'cdn_dataurl')):
        fields.update(('datatitle','datadesc','filetype'))
    if any(x.tag not in fields or len(x) for x in html) or len({x.tag for x in html})!=len(html):return False
    return (plain.tag=='dataitem' and plain.get('datatype')=='1' and one_text(plain,'datadesc')==title
            and all(x.tag in ('datadesc','dataitemsource') and not len(x) for x in plain)
            and not has_attachment_payload(root,notice_entries=(entries,html,plain)))


def confirmed_card(app,subtype):
    if has_attachment_payload(app):return False
    # Positive structural evidence is required in every representation.
    tags={50:'findernamecard',51:'finderFeed',63:'finderLive'}
    nodes=[x for x in app if x.tag in tags.values()]
    if subtype!=87 and one_text(app,'announcement'):return False
    if subtype!=53 and one_text(app,'extinfo/solitaire_info'):return False
    if subtype==87:return not nodes and text_notice(app)
    if subtype in (51,53):
        nodes=[n for n in nodes if not (n.tag=='findernamecard' and not n.attrib and
               all(not (x.text or '').strip() or (x.text or '').strip()=='0' for x in n.iter()))]
    if subtype==53:return not nodes and text_solitaire(app)
    if len(nodes)!=1 or nodes[0].tag!=tags.get(subtype):return False
    card=nodes[0]
    def number(tag):return bool(re.fullmatch('[1-9][0-9]{0,19}',one_text(card,tag)))
    if subtype==50:return bool(one_text(card,'username') and one_text(card,'nickname'))
    if subtype==63:return number('finderLiveID') and bool(one_text(card,'finderUsername'))
    if not number('objectId') or not one_text(card,'username') or not number('mediaCount'):return False
    lists=card.findall('mediaList')
    return (len(lists)==1 and len(lists[0])==int(one_text(card,'mediaCount'))
            and all(x.tag=='media' and one_text(x,'mediaType') and one_text(x,'url') for x in lists[0]))

@dataclass(frozen=True)
class MediaPolicy:
    image: str='original_only'
    video: str='confirmed_high_only'
    def validate(self):
        if self.image not in IMAGE_POLICIES or self.video not in VIDEO_POLICIES: raise CoreError('INVALID_MEDIA_POLICY')
        return self


def effective_policy(rule,legacy=None):
    return MediaPolicy(**rule.quality_override).validate() if rule.quality_override is not None else (legacy or MediaPolicy(rule.image_policy)).validate()


def exact_row(adapter,m):
    if m.account!=adapter.account: raise CoreError('RULE_IDENTITY_MISMATCH')
    kw={'shard':m.shard}
    if m.kind in ('image','video'): kw['local_type']={'image':3,'video':43}[m.kind]
    row=call(adapter.db.get_message_row,m.chat,m.local_id,**kw)
    if row is None: return None,'SOURCE_MISSING'
    if not isinstance(row,Mapping) or any(row.get(k)!=getattr(m,k) for k in ('shard','local_id','sort_seq')): return None,'SOURCE_IDENTITY_MISMATCH'
    if (m.create_time is not None and row.get('create_time') is not None and row['create_time']!=m.create_time
            or m.sender and row.get('sender_username') and row['sender_username']!=m.sender):
        return None,'SOURCE_IDENTITY_MISMATCH'
    return row,None


@dataclass(frozen=True,repr=False)
class ForwardFile:
    name: str
    size: int
    sent: int
    server_id: int
    md5: str
    position: tuple=()
    kind: str='file'


def forward_media(item,kind,position):
    # These fields describe the forwarded rendition, not the original tier.
    # Require either message-origin reference IDs or cryptographic (datasize + fullmd5).
    def optional_scalar(tag):
        nodes=item.findall(tag)
        if len(nodes)>1 or (nodes and len(nodes[0])):raise ValueError()
        return (nodes[0].text or '').strip() if nodes else ''
    size=optional_scalar('datasize')
    if not re.fullmatch('[1-9][0-9]{0,19}',size):raise ValueError()
    sent,server=optional_scalar('srcMsgCreateTime'),optional_scalar('fromnewmsgid')
    if sent and not re.fullmatch('[1-9][0-9]{0,19}',sent):raise ValueError()
    if server and not re.fullmatch('[1-9][0-9]{0,19}',server):raise ValueError()
    md5=optional_scalar('fullmd5').lower()
    if md5 and (not re.fullmatch('[a-f0-9]{32}',md5) or md5=='0'*32):raise ValueError()
    if not ((sent and server) or md5):raise ValueError()
    return ForwardFile('',int(size),int(sent) if sent else 0,int(server) if server else 0,md5,position,kind)


def forward_file(item):
    def single(tag):
        fields=item.findall(tag)
        if len(fields)>1 or (fields and len(fields[0])):raise ValueError()
        return (fields[0].text or '') if fields else ''
    name=single('datatitle')
    size,sent,source=map(single,('datasize','srcMsgCreateTime','fromnewmsgid'))
    if not name or name!=name.strip() or re.search(r'[\\/:\x00-\x1f]',name):raise ValueError()
    if not re.fullmatch('[1-9][0-9]{0,19}',size):raise ValueError()
    if sent and not re.fullmatch('[1-9][0-9]{0,19}',sent):raise ValueError()
    if source and not re.fullmatch('[1-9][0-9]{0,19}',source):raise ValueError()
    for field in ('datafmt','fileext'):
        ext=single(field)
        if ext and '.'+ext.lstrip('.').lower()!=Path(name).suffix.lower():raise ValueError()
    hashes={v.lower() for v in map(single,('fullmd5','md5')) if v}
    if len(hashes)>1 or any(not re.fullmatch('[0-9a-f]{32}',v) for v in hashes):raise ValueError()
    md5=next(iter(hashes),'')
    if not ((sent and source) or (md5 and md5!='0'*32)):raise ValueError()
    return ForwardFile(name,int(size),int(sent) if sent else 0,int(source) if source else 0,md5)


def record_files(app):
    """Only accept a complete tree. Keep positions, never the chat text."""
    files=[]
    remaining=2*1024*1024
    count=0
    structural={'recordinfo','recorditem','recordxml','dataitem','datalist','appattach'}
    def children(node):
        return [x for x in node if x.tag in structural]
    def unpack(node):
        nonlocal remaining
        if node.tag=='recordinfo':return node
        text=(node.text or '').strip()
        if len(node):
            if len(node)!=1 or text or (node[0].tail or '').strip():raise ValueError()
            return node[0]
        remaining-=len(text)
        if not text or remaining<0 or re.search(r'<!\s*(?:DOCTYPE|ENTITY)',text,re.I):raise ValueError()
        return ET.fromstring(text)
    def visit(node,path,parent=None):
        nonlocal count
        if len(path)>4:raise ValueError()
        root=unpack(node)
        lists=children(root)
        if root.tag!='recordinfo' or len(lists)!=1 or lists[0].tag!='datalist':raise ValueError()
        entries=lists[0]
        count+=len(entries)
        if not len(entries) or count>256 or entries.get('count')!=str(len(entries)):raise ValueError()
        # Reject structural elements concealed under unrelated metadata.
        for container in [root,*entries]:
            for field in container:
                if field.tag not in structural and any(x.tag in structural for x in field.iter()):raise ValueError()
        for index,item in enumerate(entries,1):
            if item.tag!='dataitem':raise ValueError()
            position=path+(index,)
            kind=item.get('datatype')
            nested=children(item)
            if kind=='17':
                if len(nested)!=1 or nested[0].tag not in ('recordinfo','recorditem','recordxml'):raise ValueError()
                visit(nested[0],position,item)
                continue
            if nested:raise ValueError()
            if kind in ('2','4'):
                if len(files)>=64:raise ValueError()
                files.append(forward_media(item,{'2':'image','4':'video'}[kind],position))
                continue
            if kind=='8':
                if len(files)>=64:raise ValueError()
                files.append(replace(forward_file(item),position=position))
                continue
            if any((child.text or '').strip() not in ('','0') or len(child) or child.attrib
                   for child in item.iter() if child.tag in ('datasize','datafmt','fileext','cdnattachurl','cdnurl','cdndataurl',
                                                              'attachid','filemd5','fileuploadtoken','totallen')):
                raise ValueError()
            if kind=='1' and (item.findtext('datadesc') or '').strip():
                if parent is not None and item.findtext('datadesc')=='[聊天记录]':
                    # WeChat replaces deeper cards by text. The enclosing item's
                    # server ID, never the text, identifies the earlier card.
                    if len(files)>=64:raise ValueError()
                    keys=('srcMsgCreateTime','fromnewmsgid')
                    if any(len(parent.findall(k))!=1 or not re.fullmatch('[1-9][0-9]{0,19}',parent.findtext(k) or '') for k in keys):
                        raise ValueError()
                    files.append(ForwardFile('',0,int(parent.findtext(keys[0])),int(parent.findtext(keys[1])),'',position,'record'))
                continue
            if kind=='19' and len(item.findall('appbranditem'))==1 and (item.findtext('appbranditem/username') or '').strip():continue
            raise ValueError()
    records=app.findall('recorditem')
    if len(records)!=1:return None
    try:visit(records[0],())
    except (ET.ParseError,ValueError,LookupError):return None
    return tuple(files)


def _classify_app(adapter,row):
    raw=row.get('local_type')
    if type(raw) is not int or raw & 0xffffffff !=49: return {'classification':'unknown','wrapped':None,'xml_types':[]},None
    wrapped=raw>>32
    values=set()
    malformed=False
    records=set()
    cards=[]
    ambiguous=False
    file_specs=set()
    for field in ('content','compress_content'):
        v=row.get(field)
        if isinstance(v,bytes) and v:
            if len(v)>2*1024*1024:
                malformed=True
                continue
            # Use the same locked upstream text conversion as _file_info.
            fn=getattr(adapter.db,'_friendly_content',None)
            if not fn:
                malformed=True
                continue
            v=call(fn,v,'文件')
            if not v:malformed=True
        if not v:continue
        if not isinstance(v,str) or len(v)>2*1024*1024 or re.search(r'<!\s*(?:DOCTYPE|ENTITY)',v,re.I):
            malformed=True
            continue
        match=re.fullmatch(r'(?:[^<\r\n]+:\s*)?(<.*)',v.strip(),re.S)
        if not match:
            malformed=True
            continue
        try: root=ET.fromstring(match.group(1))
        except (ET.ParseError,ValueError,LookupError):
            malformed=True
            continue
        apps=[root] if root.tag=='appmsg' else root.findall('appmsg') if root.tag=='msg' else []
        if len(apps)!=1:
            malformed=True
            continue
        types=apps[0].findall('type')
        if len(types)==1 and not len(types[0]) and re.fullmatch(r'[0-9]{1,5}',(types[0].text or '').strip()):
            subtype=int(types[0].text)
            values.add(subtype)
            if subtype in NONFILE_TYPES and has_attachment_payload(apps[0],mini_card=wrapped==subtype==33) and not (wrapped==subtype and preview_only(apps[0],subtype)):
                ambiguous=True
            if subtype==6:
                entries=apps[0].findall('appattach')
                if len(entries)>1 or any(x not in entries for x in apps[0].iter('appattach')):
                    ambiguous=True
                if entries:
                    fields=[]
                    for name in ('totallen','filemd5','attachid','fileext'):
                        nodes=entries[0].findall(name)
                        if len(nodes)>1 or any(len(node) for node in nodes):ambiguous=True
                        fields.append((entries[0].findtext(name) or '').strip())
                    file_specs.add(tuple(fields))
            if subtype==19:records.add(record_files(apps[0]))
            if subtype in STRUCTURED_CARDS:cards.append(confirmed_card(apps[0],subtype))
        else:malformed=True
    t=next(iter(values)) if len(values)==1 else None
    if malformed:classification='malformed'
    elif ambiguous or len(file_specs)>1 or len(values)>1 or t is not None and wrapped not in (0,t): classification='conflict'
    elif t==6: classification='file'
    elif t==19:
        if len(records)!=1 or None in records:classification='record_unknown'
        elif () in records:classification='nonfile'
        else:classification='forward_file'
    elif t in STRUCTURED_CARDS:classification='nonfile' if wrapped==t and cards and all(cards) else 'unknown'
    elif t in NONFILE_TYPES: classification='nonfile'
    else: classification='unknown'
    ref=next(iter(records)) if classification=='forward_file' else None
    if classification=='file' and file_specs:
        ref=next(iter(file_specs))[:2]
    return {'classification':classification,'wrapped':wrapped,'xml_types':sorted(values)},ref


def app_type_evidence(adapter,row):
    return _classify_app(adapter,row)[0]

def matches_file_spec(spec,info):
    if not isinstance(info,(tuple,list)) or len(info)!=3:return False
    if not spec:return True
    size,md5=spec
    return (size in ('','0') or size==str(info[1])) and (not md5 or md5.lower()==str(info[2]).lower())


def declared_file_info(adapter,row):
    ev,spec=_classify_app(adapter,row)
    if ev['classification']!='file':return None
    info=call(adapter.media._file_info,row)
    return info if matches_file_spec(spec,info) else None


def reference_source(adapter,m,ref,sources):
    """Resolve only within the current rule's planned messages, never by filename."""
    unavailable=None
    if sources is None or not m.create_time or not ref.sent or not ref.server_id or ref.sent>m.create_time:return unavailable
    if ref.kind in ('image','video'):
        # Phone capture and server delivery can differ by a few seconds.
        # Never infer a source from capture time or forwarded bytes alone.
        found=None
        for when in range(ref.sent,min(ref.sent+5,m.create_time)+1):
            candidates=sources.get(when,())
            if len(candidates)>64:return unavailable
            for source in candidates:
                if (source.kind!=ref.kind or source.key==m.key or source.create_time!=when
                    or source.sort_seq>=m.sort_seq or (source.account,source.chat)!=(m.account,m.chat)):continue
                row,error=exact_row(adapter,source)
                if error:return unavailable
                if str(row.get('server_id'))!=str(ref.server_id):continue
                if (found or row.get('create_time')!=when or
                    row.get('local_type')!={'image':3,'video':43}[ref.kind]):return unavailable
                spec=high_spec(media_nodes(adapter,row,ref.kind),ref.kind)
                if not spec:return unavailable
                found=source,row,spec
        if not found and getattr(sources,'peer',None):
            return sources.peer(adapter,m,ref)
        return found
    candidates=sources.get(ref.sent,())
    if len(candidates)>32:return unavailable
    match=None
    for source in candidates:
        if ((source.account,source.chat)!=(m.account,m.chat) or source.key==m.key
                or source.create_time!=ref.sent or source.kind not in ('file_candidate','file')):continue
        row,reason=exact_row(adapter,source)
        if reason:return unavailable
        if str(row.get('server_id'))!=str(ref.server_id):continue
        if match or row.get('create_time')!=ref.sent:return unavailable
        match=source,row
    if not match:return unavailable
    source,row=match
    info=declared_file_info(adapter,row)
    if not isinstance(info,(list,tuple)) or len(info)!=3 or (info[0],info[1])!=(ref.name,ref.size):return unavailable
    if type(info[1]) is not int or not isinstance(info[2],str) or not re.fullmatch('[a-fA-F0-9]{32}',info[2]):return unavailable
    if ref.md5 and info[2].lower()!=ref.md5:return unavailable
    return source,row,info[2].lower()


@dataclass(frozen=True,repr=False)
class ForwardLinks:
    links: tuple
    fetch: object=None
    local_refs: tuple=()
    local_fetch: object=None
    unresolved: tuple=()
    total_count: int=0
    status='forward_references'


def _protobuf_fields(data):
    """Minimal read-only wire parser for WeChat packed_info protobuf blobs."""
    if not isinstance(data,(bytes,bytearray)) or not data or len(data)>65536:return ()
    out=[]
    i,n=0,len(data)
    while i<n:
        shift=key=0
        while i<n:
            b=data[i];i+=1;key|=(b&0x7f)<<shift
            if not (b&0x80):break
            shift+=7
            if shift>63:return ()
        else:return ()
        fnum,wtype=key>>3,key&7
        if fnum<=0:return ()
        if wtype==0:
            shift=val=0
            while i<n:
                b=data[i];i+=1;val|=(b&0x7f)<<shift
                if not (b&0x80):break
                shift+=7
                if shift>63:return ()
            else:return ()
            out.append((fnum,0,val))
        elif wtype==2:
            shift=length=0
            while i<n:
                b=data[i];i+=1;length|=(b&0x7f)<<shift
                if not (b&0x80):break
                shift+=7
                if shift>63:return ()
            else:return ()
            if length<0 or i+length>n:return ()
            out.append((fnum,2,bytes(data[i:i+length])))
            i+=length
        elif wtype==5:
            if i+4>n:return ()
            out.append((fnum,5,bytes(data[i:i+4])));i+=4
        elif wtype==1:
            if i+8>n:return ()
            out.append((fnum,1,bytes(data[i:i+8])));i+=8
        else:return ()
    return tuple(out)


def packed_rec_ids(packed):
    """Extract safe Rec/<hex-id> folder names from WeChat 4.x packed_info protobuf."""
    found=[]
    for fnum,wtype,val in _protobuf_fields(packed):
        if wtype!=2:continue
        if fnum==9:
            for _,sw,sv in _protobuf_fields(val):
                if sw==2 and re.fullmatch(rb'[0-9a-fA-F]{8,64}',sv):
                    token=sv.decode('ascii')
                    if token not in found:found.append(token)
        elif re.fullmatch(rb'[0-9a-fA-F]{16}',val):
            token=val.decode('ascii')
            if token not in found:found.append(token)
    return tuple(found)


def _month_candidates(ts):
    from datetime import datetime,timezone,timedelta
    if type(ts) is not int or ts<=0:return ()
    try:dt=datetime.fromtimestamp(ts,timezone(timedelta(hours=8)))
    except (ValueError,OverflowError,OSError):return ()
    y,m=dt.year,dt.month
    prev=(y-1,12) if m==1 else (y,m-1)
    nxt=(y+1,1) if m==12 else (y,m+1)
    return (f'{y:04d}-{m:02d}',f'{prev[0]:04d}-{prev[1]:02d}',f'{nxt[0]:04d}-{nxt[1]:02d}')


def find_forward_rec_dir(account_dir,account,chat,create_time,packed):
    """Locate this message's local WeChat Rec/<id> folder within this exact chat."""
    from target_publish import checked
    if not account_dir or not chat or not create_time:return None
    try:
        base=checked(Path(account_dir))
        if not base.is_dir() or base.name!=account:return None
        rec_ids=packed_rec_ids(packed)
        if not rec_ids:return None
        chat_md5=hashlib.md5(chat.encode('utf-8'),usedforsecurity=False).hexdigest()
        attach=base/'msg'/'attach'/chat_md5
        if not attach.is_dir():return None
        for month in _month_candidates(create_time):
            for rec_id in rec_ids:
                cand=checked(attach/month/'Rec'/rec_id)
                if cand.is_dir():return cand
    except (CoreError,OSError,ValueError,TypeError):
        return None
    return None


def _file_md5_matches(path,expected_size,expected_md5):
    try:
        st=path.stat()
        if st.st_size!=expected_size:return False
        with path.open('rb') as stream:
            return hashlib.file_digest(stream,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()==expected_md5
    except OSError:
        return False


def _copy_verified_forward_file(src,dst,expected_size,expected_md5):
    sha=hashlib.sha256()
    md5=hashlib.md5(usedforsecurity=False)
    total=0
    with src.open('rb') as inp,dst.open('xb') as out:
        while chunk:=inp.read(1024*1024):
            sha.update(chunk);md5.update(chunk);out.write(chunk);total+=len(chunk)
        out.flush();os.fsync(out.fileno())
    if total!=expected_size or md5.hexdigest()!=expected_md5:
        dst.unlink(missing_ok=True)
        return None
    return sha.hexdigest()


def extract_local_forward_media(adapter,m,row,ref,stage,policy,*,ffmpeg=None,ffprobe=None,rec_dir=None,rec_cache=None):
    """Extract and cryptographically verify one media item from local Rec/ or msg/file/.

    Never guesses by filename or thumbnail alone: requires exact (datasize, fullmd5)
    match plus strict image/video decoding before accepting any payload.
    """
    from types import SimpleNamespace
    from target_publish import checked
    from offline_v2_image import MAX_DAT_BYTES,decrypt_v2_bytes_matching
    if (type(ref.size) is not int or ref.size<=0 or not isinstance(ref.md5,str)
            or not re.fullmatch('[0-9a-f]{32}',ref.md5) or ref.md5=='0'*32):
        return None,FORWARD_PENDING
    account_dir=getattr(adapter.db,'account_dir',None)
    if not account_dir:return None,FORWARD_PENDING
    try:
        base=checked(Path(account_dir))
        if not base.is_dir() or base.name!=m.account:return None,FORWARD_PENDING
    except (CoreError,OSError):
        return None,FORWARD_PENDING
    if rec_cache is None:rec_cache={}
    if rec_dir is None and 'rec_dir' not in rec_cache:
        rec_cache['rec_dir']=find_forward_rec_dir(account_dir,m.account,m.chat,m.create_time,row.get('packed_info'))
    rdir=rec_dir if rec_dir is not None else rec_cache.get('rec_dir')
    pos_label='_'.join(str(x) for x in ref.position) or '0'

    def rec_files():
        if 'files' not in rec_cache:
            listed=[]
            if rdir and rdir.is_dir():
                for p in sorted(rdir.rglob('*')):
                    try:
                        if not p.is_file():continue
                        checked(p)
                        name=p.name.lower()
                        if name.endswith('_t') or name.endswith('_t.dat'):continue
                        listed.append((p,p.stat().st_size))
                    except (CoreError,OSError):continue
            rec_cache['files']=listed
        return rec_cache['files']

    if ref.kind=='image':
        if ref.size>128*1024*1024:return None,'MEDIA_SIZE_LIMIT'
        if not rdir or not rdir.is_dir():return None,FORWARD_NOT_DOWNLOADED
        candidates=[]
        seen_paths=set()
        if len(ref.position)==1 and ref.position[0]>=1:
            idx0=ref.position[0]-1
            for name in (str(idx0),f'{idx0}.dat'):
                try:
                    direct=checked(rdir/'Img'/name)
                    if direct.is_file():
                        candidates.append(direct);seen_paths.add(direct)
                except (CoreError,OSError):pass
        lo,hi=max(1,ref.size-32),ref.size+128
        for p,sz in rec_files():
            if p not in seen_paths and lo<=sz<=hi:
                candidates.append(p);seen_paths.add(p)
        reader=adapter.media if getattr(adapter.media,'db',None) is not None else SimpleNamespace(db=adapter.db,_wmf_v2_key=getattr(adapter.media,'_wmf_v2_key',None))
        for cand in candidates:
            try:
                sz=cand.stat().st_size
                if sz<=0 or sz>MAX_DAT_BYTES:continue
                raw=cand.read_bytes()
                matched=decrypt_v2_bytes_matching(reader,raw,ref.size,ref.md5)
            except (OSError,ValueError,RuntimeError):
                continue
            if matched is None:continue
            if hasattr(reader,'_wmf_v2_key') and adapter.media is not None and reader is not adapter.media:
                try:adapter.media._wmf_v2_key=reader._wmf_v2_key
                except Exception:pass
            plain,kind=matched
            sub=Path(tempfile.mkdtemp(prefix='fwd-img-',dir=stage))
            raw_path=sub/f'item.{kind}'
            with raw_path.open('xb') as fp:fp.write(plain)
            if kind=='wxgf':
                final,err=save_wxgf_still(raw_path,adapter.media,ffmpeg)
                if err:return None,err
                ext,err=image_check(final)
                if err:return None,err
            else:
                ext,err=image_check(raw_path)
                if err:return None,err
                final=raw_path
            if policy.image=='original_only':return None,'QUALITY_POLICY'
            return Result('local_media_verified',FORWARD_LOCAL_IMAGE,str(final),digest(final),
                          final.stat().st_size,original_name=f'图片_{m.local_id}_{pos_label}{ext}'),None
        return None,FORWARD_NOT_DOWNLOADED

    if ref.kind=='video':
        if ref.size>2*1024**3:return None,'MEDIA_SIZE_LIMIT'
        candidates=[]
        seen_paths=set()
        for p,sz in rec_files():
            if sz==ref.size and p not in seen_paths:
                candidates.append(p);seen_paths.add(p)
        for month in _month_candidates(m.create_time):
            vdir=base/'msg'/'video'/month
            if vdir.is_dir():
                try:
                    for p in sorted(vdir.iterdir()):
                        if p.is_file() and p.suffix.lower()=='.mp4':
                            checked(p)
                            if p.stat().st_size==ref.size and p not in seen_paths:
                                candidates.append(p);seen_paths.add(p)
                except (CoreError,OSError):pass
        for cand in candidates:
            if not _file_md5_matches(cand,ref.size,ref.md5):continue
            sub=Path(tempfile.mkdtemp(prefix='fwd-vid-',dir=stage))
            target=sub/'video.mp4'
            h=_copy_verified_forward_file(cand,target,ref.size,ref.md5)
            if not h:continue
            info,err=video_check(target,ffmpeg,ffprobe)
            if err:return None,err
            if policy.video=='confirmed_high_only':return None,'QUALITY_POLICY'
            return Result('local_media_verified',FORWARD_LOCAL_VIDEO,str(target),h,ref.size,
                          original_name=f'视频_{m.local_id}_{pos_label}_{info["display_width"]}x{info["display_height"]}.mp4'),None
        return None,FORWARD_NOT_DOWNLOADED

    if ref.kind=='file':
        if not ref.name:return None,FORWARD_PENDING
        stem,ext=os.path.splitext(ref.name)
        family=re.compile(r'%s(?:\([1-9][0-9]*\))?%s'%(re.escape(stem),re.escape(ext)),re.I)
        candidates=[]
        seen_paths=set()
        for p,sz in rec_files():
            if sz==ref.size and p not in seen_paths and (p.name.casefold()==ref.name.casefold() or family.fullmatch(p.name) or p.parent.name in ('F','File')):
                candidates.append(p);seen_paths.add(p)
        fdir=base/'msg'/'file'
        if fdir.is_dir():
            for p in sorted(fdir.rglob('*')):
                try:
                    if not p.is_file() or not family.fullmatch(p.name):continue
                    checked(p)
                    if p.stat().st_size==ref.size and p not in seen_paths:
                        candidates.append(p);seen_paths.add(p)
                except (CoreError,OSError):continue
        for cand in candidates:
            if not _file_md5_matches(cand,ref.size,ref.md5):continue
            sub=Path(tempfile.mkdtemp(prefix='fwd-file-',dir=stage))
            safe_ext=ext.lower() if re.fullmatch(r'\.[a-zA-Z0-9]{1,10}',ext) else '.bin'
            target=sub/f'item{safe_ext}'
            h=_copy_verified_forward_file(cand,target,ref.size,ref.md5)
            if not h:continue
            return Result('message_metadata_verified',FORWARD_LOCAL_FILE,str(target),h,ref.size,
                          original_name=ref.name),None
        return None,FORWARD_NOT_DOWNLOADED

    return None,FORWARD_PENDING


def expanded_records(adapter,m,refs,sources):
    """Recover a truncated branch only from its unique preceding same-chat card."""
    budget=[32]
    def walk(parent,items,depth):
        if depth>4 or not items or len(items)>64:return None
        out=[]
        for ref in items:
            if ref.kind!='record':
                out.append(ref)
                continue
            if not sources or not parent.create_time or budget[0]<=0:return None
            budget[0]-=1
            hits=[]
            for when in range(ref.sent,min(ref.sent+5,parent.create_time)+1):
                rows=sources.get(when,())
                if len(rows)>64:return None
                for src in rows:
                    if (src.kind not in ('file','file_candidate') or src.sort_seq>=parent.sort_seq
                        or (src.account,src.chat,src.create_time)!=(parent.account,parent.chat,when)):continue
                    row,error=exact_row(adapter,src)
                    if error:return None
                    if str(row.get('server_id'))==str(ref.server_id) and row.get('create_time')==when:
                        hits.append((src,row))
            if len(hits)!=1:return None
            src,row=hits[0]
            ev,children=_classify_app(adapter,row)
            if ev['classification']!='forward_file':return None
            full=walk(src,children,depth+1)
            if not full:return None
            prefix=ref.position[:-1]
            branch=[r for r in full if len(r.position)>1 and r.position[0]==ref.position[-1]]
            if not branch:return None
            out.extend(replace(r,position=prefix+r.position) for r in branch)
        if len(out)>64 or any(len(r.position)>5 for r in out) or len({r.position for r in out})!=len(out):return None
        return out
    return walk(m,refs,0)


def referenced_file(adapter,m,refs,sources,stage,*,row=None,policy=None,ffmpeg=None,ffprobe=None):
    unavailable=pending(FORWARD_PENDING)
    if any(r.kind=='record' for r in refs):
        refs=expanded_records(adapter,m,refs,sources)
        if not refs:return unavailable
    matches={}
    links=[]
    link_rows={}
    local_refs=[]
    unresolved=[]
    has_local_store=bool(row is not None and getattr(adapter.db,'account_dir',None))
    for ref in refs:
        # Nested copies may have different preview checksums and sizes.
        # Resolve the original once per server identity, type and time window.
        found=None
        if ref.sent and ref.server_id:
            key=((ref.kind,ref.server_id,ref.sent) if ref.kind in ('image','video')
                 else replace(ref,position=()))
            if key not in matches:matches[key]=reference_source(adapter,m,ref,sources)
            found=matches[key]
        if found:
            source,src_row,md5=found
            if ref.kind in ('image','video'):
                size,md5_hex=md5
                resolved_ref=replace(ref,size=size,md5=md5_hex,sent=source.create_time)
            else:resolved_ref=replace(ref,md5=md5)
            links.append((source,resolved_ref))
            link_rows[len(links)-1]=src_row
            continue
        if (has_local_store and ref.size>0 and isinstance(ref.md5,str)
                and re.fullmatch('[0-9a-f]{32}',ref.md5) and ref.md5!='0'*32):
            local_refs.append(ref)
        else:
            unresolved.append((ref,FORWARD_PENDING))
    if not local_refs:
        if unresolved:return unavailable
        if len(links)==1 and len(links[0][1].position)==1 and links[0][1].kind=='file':
            source,ref=links[0]
            result=attachment(adapter,source,stage,observed_row=link_rows[0])
            if result.status!='message_metadata_verified':return result
            if result.original_name!=ref.name or result.size_bytes!=ref.size:return unavailable
            return replace(result,quality=FORWARDED_FILE)
        return ForwardLinks(tuple(links),getattr(getattr(sources,'source',None),'fetch',None),total_count=len(links))
    active_policy=policy if policy is not None else MediaPolicy()
    rec_cache={}
    def local_fetch(item_ref,work_dir):
        return extract_local_forward_media(adapter,m,row,item_ref,work_dir,active_policy,
                                           ffmpeg=ffmpeg,ffprobe=ffprobe,rec_cache=rec_cache)
    return ForwardLinks(tuple(links),getattr(getattr(sources,'source',None),'fetch',None),
                        local_refs=tuple(local_refs),local_fetch=local_fetch,
                        unresolved=tuple(unresolved),total_count=len(refs))


def app_kind(adapter,row):
    return app_type_evidence(adapter,row)['classification']


def safe_artifact(path,stage):
    if path is None: return None
    p=Path(path);base=stage.resolve()
    if not p.is_absolute() or not p.resolve().is_relative_to(base) or not p.is_file() or any(x.is_symlink() or (hasattr(x,'is_junction') and x.is_junction()) for x in (p,*p.parents) if x.is_relative_to(stage)): raise CoreError('UNSAFE_ARTIFACT_PATH')
    if not p.stat().st_size: return None
    return p.resolve()


def image_check(p):
    # No mutation/re-encoding; validate all frames exposed by Pillow, preserve trailing bytes.
    if p.stat().st_size>128*1024*1024: return None,'MEDIA_SIZE_LIMIT'
    try: from PIL import Image, ImageFile
    except ImportError: return None,'MEDIA_VALIDATOR_UNAVAILABLE'
    if ImageFile.LOAD_TRUNCATED_IMAGES: return None,'MEDIA_VALIDATOR_UNAVAILABLE'
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error')
            with Image.open(p) as im:
                fmt=im.format
                if fmt not in ('JPEG','MPO','PNG','GIF','WEBP','BMP'): return None,'MEDIA_TYPE_MISMATCH'
                if fmt in ('JPEG','MPO'):
                    data=p.read_bytes()
                    _,end,_=jpeg_layout(data)
                    if fmt=='MPO':
                        # Preserve the original JPEG container, including auxiliary frames.
                        if not 2<=im.n_frames<=256:return None,'MEDIA_SIZE_LIMIT'
                        for _ in range(1,im.n_frames):
                            start=data.find(b'\xff\xd8',end)
                            if start<0:return None,'MEDIA_DECODE_FAILED'
                            _,length,_=jpeg_layout(data[start:])
                            end=start+length
                im.verify()
            with Image.open(p) as im:
                count=getattr(im,'n_frames',1)
                if count>256: return None,'MEDIA_SIZE_LIMIT'
                pixels=0
                for i in range(count):
                    im.seek(i); pixels+=im.width*im.height
                    if pixels>100_000_000: return None,'MEDIA_SIZE_LIMIT'
                    im.load()
        return {'JPEG':'.jpg','MPO':'.jpg','PNG':'.png','GIF':'.gif','WEBP':'.webp','BMP':'.bmp'}[fmt],None
    except Exception: return None,'MEDIA_DECODE_FAILED'


def local_image_reader(downloader):
    """Wrap the pinned reader with WMF's pure-offline V2 kvcomm decryption channel
    and native WXGF fallback for ordinary stills only.

    The reader belongs to one worker. Keep non-V2 tiers, legacy recovery, and
    accounts without offline key material falling back cleanly to the original
    upstream path without modifying installed wheels.
    """
    # An unsuccessful original-tier read can affect the next ordinary
    # image on the same upstream object. Keep their mutable state separate.
    class OrdinaryReader(downloader):
        def _wxgf_to_jpg(self,data):
            return None

        def download_image(self,*args,**kwargs):
            from offline_v2_image import FALLBACK,try_download_v2_call
            res=try_download_v2_call(self,args,kwargs,keep_wxgf=True)
            if res is not FALLBACK:
                return res
            return super().download_image(*args,**kwargs)

    class LocalReader(downloader):
        def __init__(self,*args,**kwargs):
            super().__init__(*args,**kwargs)
            self._ordinary_factory=lambda:OrdinaryReader(*args,**kwargs)
            self._ordinary_reader=None

        def download_image(self,*args,**kwargs):
            from offline_v2_image import FALLBACK,try_download_v2_call
            res=try_download_v2_call(self,args,kwargs,keep_wxgf=False)
            if res is not FALLBACK:
                return res
            return super().download_image(*args,**kwargs)

        def download_native_mid(self,*args,**kwargs):
            if kwargs.get('tier')!='mid':raise ValueError('INVALID_IMAGE_TIER')
            if self._ordinary_reader is None:
                self._ordinary_reader=self._ordinary_factory()
                if hasattr(self,'_wmf_v2_key'):
                    self._ordinary_reader._wmf_v2_key=self._wmf_v2_key
            try:
                result=self._ordinary_reader.download_image(*args,**kwargs)
                if hasattr(self._ordinary_reader,'_wmf_v2_key'):
                    self._wmf_v2_key=self._ordinary_reader._wmf_v2_key
                return result
            except Exception:
                self._ordinary_reader=None
                raise
    return LocalReader


def wxgf_still_stream(data,reader):
    """Unwrap the observed length-prefixed WXGF still layout before decoding.

    Its size fields and optional ICC data can contain Annex B start codes.
    Never search forward for a decodable picture within a damaged record.
    Other container layouts retain the upstream extraction path.
    """
    if not (data.startswith(b'wxgf\x13') and data[19:22]==b'\x03\x02\x02'):
        return call(reader._extract_hevc,data)
    pos=data[4]
    if data[pos:pos+8]!=b'\x03\x02\x02\x00\x01\x06\x02\x02':
        return None
    pos+=10  # two short fields, including the single-image count
    if data.startswith(b'\x08\x02\x00',pos):
        size=int.from_bytes(data[pos+3:pos+5],'big')
        pos+=5
        profile=data[pos:pos+size]
        raw_icc=(size>=128 and int.from_bytes(profile[:4],'big')==size
                 and profile[36:40]==b'acsp' and profile[16:20]==b'RGB ')
        if len(profile)!=size or not raw_icc and (not profile.startswith(b'\xff\xe2') or
                int.from_bytes(profile[2:4],'big')+2!=size or
                not profile.startswith(b'ICC_PROFILE\0',4)):
            return None
        pos+=size
    # Both observed records include the header in the outer size.
    # Compact records have one reserved byte instead of five.
    if data[pos:pos+1]!=b'\0':
        return None
    header=13 if data[pos:pos+5]==bytes(5) else 9
    start=pos+header
    record=int.from_bytes(data[start-8:start-4],'big')
    length=int.from_bytes(data[start-4:start],'big')
    # The 0x400020/22/23 variant excludes the five reserved bytes
    # from the record length. Its stream still starts after both sizes.
    short_count = header==13 and data[16:19] in (b'\x40\x00\x20',b'\x40\x00\x22',b'\x40\x00\x23')
    if record!=header+length and not (short_count and record==8+length):
        return None
    if start+length+24!=len(data):
        return None
    stream=data[start:start+length]
    if not stream.startswith(b'\0\0\0\1\x40\1'):
        return None
    # Both three- and four-byte prefixes contain this suffix. Reject a
    # second VPS even if a decoder would silently discard the other stream.
    if stream.find(b'\0\0\1\x40\1',6)!=-1:
        return None
    return stream


def save_wxgf_still(path,reader,ffmpeg):
    """Preserve the decoded RGB frame without an intermediate lossy JPEG."""
    if not ffmpeg:return None,'MEDIA_VALIDATOR_UNAVAILABLE'
    if path.stat().st_size>32*1024**2:return None,'MEDIA_SIZE_LIMIT'
    data=path.read_bytes()
    if not data.startswith(b'wxgf'):return None,'MEDIA_TYPE_MISMATCH'
    # A separate opaque mask and a color still. Only the observed
    # two-plane variant is supported. Never drop a non-white mask.
    if data.startswith(bytes.fromhex('77786766120002')) and data[16:18]==bytes.fromhex('8210'):
        if data[18:26]!=bytes.fromhex('0302020001060202') or len(data)<44:
            return None,'MEDIA_DECODE_FAILED'
        number=lambda pos:int.from_bytes(data[pos:pos+4],'big')
        split=40+number(36)
        if data[28]!=0 or number(29)!=len(data)-28 or data[33:36]!=bytes(3) or split+4>=len(data) or number(split)!=len(data)-split-4:
            return None,'MEDIA_DECODE_FAILED'
        mask,stream=data[40:split],data[split+4:]
        if any(not x.startswith(bytes.fromhex('000000014001')) or x.find(bytes.fromhex('0000014001'),6)>=0 for x in (mask,stream)):
            return None,'MEDIA_DECODE_FAILED'
        shape=(int.from_bytes(data[7:9],'big'),int.from_bytes(data[9:11],'big'))
        # The observed 4:2:0 streams pad odd dimensions to even pixels.
        shape=tuple(n+(n%2) for n in shape)
        _,err=_decode_still(path,mask,ffmpeg,shape,True)
        if err:return None,err
        return _decode_still(path,stream,ffmpeg,shape)
    stream=wxgf_still_stream(data,reader)
    if not stream:return None,'MEDIA_DECODE_FAILED'
    return _decode_still(path,stream,ffmpeg)

def _decode_still(path,stream,ffmpeg,shape=None,mask=False):
    # Ask for up to two frames. Never silently flatten an animation or
    # accept a truncated frame. The PPM header and length describe one RGB frame.
    dest=path.parent/'ordinary.png'
    try:
        from PIL import Image
        with tempfile.TemporaryFile(dir=path.parent) as frames:
            proc=subprocess.run([ffmpeg,'-nostdin','-v','error','-xerror','-threads','1',
                '-f','hevc','-max_pixels','32000000','-i','pipe:0','-map','0:v:0',
                '-frames:v','2','-pix_fmt','rgb24','-c:v','ppm','-threads','1',
                '-f','image2pipe','pipe:1'],input=stream,stdout=frames,
                stderr=subprocess.DEVNULL,timeout=30,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            if proc.returncode:return None,'MEDIA_DECODE_FAILED'
            frames.seek(0)
            if frames.readline(16)!=b'P6\n':return None,'MEDIA_DECODE_FAILED'
            dims=re.fullmatch(rb'([1-9]\d{0,5}) ([1-9]\d{0,5})\n',frames.readline(32))
            if not dims or frames.readline(16)!=b'255\n':return None,'MEDIA_DECODE_FAILED'
            width,height=map(int,dims.groups())
            if width*height>32_000_000:return None,'MEDIA_SIZE_LIMIT'
            size=width*height*3
            if os.fstat(frames.fileno()).st_size!=frames.tell()+size:return None,'MEDIA_DECODE_FAILED'
            if shape and shape!=(width,height):return None,'MEDIA_DECODE_FAILED'
            rgb=frames.read(size)
            if mask:
                return (None,None) if rgb.count(255)==size else (None,'MEDIA_DECODE_FAILED')
        with Image.frombytes('RGB',(width,height),rgb) as im,dest.open('xb') as fp:
            im.save(fp,'PNG',compress_level=3)
        with Image.open(dest) as saved:
            if saved.size!=(width,height) or saved.mode!='RGB' or saved.tobytes()!=rgb:
                return None,'MEDIA_DECODE_FAILED'
        return dest,None
    except ImportError:return None,'MEDIA_VALIDATOR_UNAVAILABLE'
    except (ValueError,subprocess.TimeoutExpired):return None,'MEDIA_DECODE_FAILED'


def video_check(p,ffmpeg,ffprobe):
    if not ffmpeg or not ffprobe: return None,'MEDIA_VALIDATOR_UNAVAILABLE'
    if p.stat().st_size>2*1024**3: return None,'MEDIA_SIZE_LIMIT'
    try:
        boxes=mp4_boxes(p)
        if not boxes.get('has_ftyp') and p.stat().st_size:
            with p.open('rb') as f:
                if all(chunk.count(0)==len(chunk) for chunk in iter(lambda:f.read(1024*1024),b'')):
                    return None,'VIDEO_EMPTY_PLACEHOLDER'
        if not all(boxes.get(k) for k in ('top_level_bounds_complete','has_ftyp','has_moov','has_media_data')): return None,'MEDIA_DECODE_FAILED'
        if decode_video(p,ffmpeg)!='DECODE_COMPLETED': return None,'MEDIA_DECODE_FAILED'
        info=rotation_probe(p,ffprobe)
        if info.get('status')!='PARSED': return None,'MEDIA_DECODE_FAILED'
        return info,None
    except (OSError,ValueError,TypeError): return None,'MEDIA_DECODE_FAILED'


def media_nodes(adapter,row,kind):
    tag,label=('img','图片') if kind=='image' else ('videomsg','视频')
    found=[]
    for field in ('content','compress_content'):
        value=row.get(field)
        if not value:continue
        if isinstance(value,bytes):
            convert=getattr(adapter.db,'_friendly_content',None)
            if not convert or len(value)>2*1024*1024:return None
            value=call(convert,value,label)
        if not value:continue
        if not isinstance(value,str) or len(value)>2*1024*1024 or re.search(r'<!\s*(?:DOCTYPE|ENTITY)',value,re.I):return None
        try:root=ET.fromstring(re.sub(r'^[^<\r\n]+:\s*','',value.strip()))
        except (ET.ParseError,ValueError):return None
        nodes=root.findall(tag) if root.tag=='msg' else []
        if len(nodes)!=1:return None
        found.append(nodes[0])
    return found


def source_md5(nodes):
    values={node.get('originsourcemd5','').lower() for node in nodes or ()}
    if len(values)!=1:return None
    value=values.pop()
    return value if re.fullmatch('[a-f0-9]{32}',value) and value!='0'*32 else None


def high_spec(nodes,kind):
    length,key=('hdlength','md5') if kind=='image' else ('rawlength','rawmd5')
    values={(x.get(length,''),x.get(key,'').lower()) for x in nodes or ()}
    if len(values)!=1:return None
    n,h=values.pop()
    if re.fullmatch('[1-9][0-9]{0,9}',n) and re.fullmatch('[a-f0-9]{32}',h) and h!='0'*32:
        return int(n),h


def original_evidence(nodes,path):
    """Never elevate an original tier that contradicts declared length or checksum."""
    spec=high_spec(nodes,'image')
    if not spec:
        lengths={x.get('hdlength','') for x in nodes or ()}
        hashes={x.get('md5','').lower() for x in nodes or ()}
        if len(lengths)>1 or len(hashes)>1:return 'mismatch'
        length=next(iter(lengths),'')
        if length not in ('','0'):
            if length!=str(path.stat().st_size) or next(iter(hashes),''):return 'mismatch'
        return 'tier'
    if spec[0]!=path.stat().st_size:return 'mismatch'
    with path.open('rb') as stream:
        actual=hashlib.file_digest(stream,lambda:hashlib.md5(usedforsecurity=False)).hexdigest()
    if actual!=spec[1]:return 'mismatch'
    return 'exact' if actual==source_md5(nodes) else 'tier'


def ordinary_video_spec(adapter,row):
    packed=row.get('packed_info')
    if not isinstance(packed,bytes):return None
    ids=re.findall(rb'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])',packed)
    values={(x.get('length',''),(x.get('md5') or x.get('newmd5','')).lower()) for x in media_nodes(adapter,row,'video') or ()}
    if len(ids)!=1 or len(values)!=1:return None
    n,h=values.pop()
    if re.fullmatch('[1-9][0-9]{0,9}',n) and int(n)<=2*1024**3 and re.fullmatch('[a-f0-9]{32}',h) and h!='0'*32:
        return ids[0].decode().lower(),int(n),h


def raw_video_spec(adapter,row):
    """An ordinary video ID can be shared across messages. Require this row's raw evidence."""
    packed=row.get('packed_info')
    if not isinstance(packed,bytes):return None
    ids=re.findall(rb'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])',packed)
    if len(ids)!=1:return None
    spec=high_spec(media_nodes(adapter,row,'video'),'video')
    if spec and spec[0]<=2*1024**3:return ids[0].decode().lower(),*spec


def imported_video_available(adapter,m):
    """Local-only probe for an expired message. A hit permits verification, never publication."""
    from target_publish import checked
    from datetime import datetime,timezone,timedelta
    try:
        row,reason=exact_row(adapter,m)
        if reason or row.get('local_type')!=43:return False
        base=Path(adapter.db.account_dir)
        if not base.is_absolute() or base.name!=m.account:return False
        month=datetime.fromtimestamp(m.create_time,timezone(timedelta(hours=8))).strftime('%Y-%m')
        ids=re.findall(rb'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])',row.get('packed_info') or b'')
        if len(ids)!=1:return False
        for suffix in ('_raw.mp4','.mp4'):
            path=checked(base/'msg'/'video'/month/(ids[0].decode().lower()+suffix))
            if path.is_file() and 8<=path.stat().st_size<=2*1024**3:
                with path.open('rb') as f:
                    if b'ftyp' in f.read(128):return True
    except (AdapterError,CoreError,OSError,ValueError,TypeError,OverflowError,AttributeError):
        pass
    return False


def local_pending_available(adapter,db,rule,m,policy,reason):
    """Pure local disk probe for silent incremental recovery. Never touches UI or decrypts."""
    from target_publish import checked
    from datetime import datetime,timezone,timedelta
    if reason not in INCREMENTAL_LOCAL_PROBE_REASONS or getattr(adapter,'db',None) is None:
        return False
    try:
        if reason in (FORWARD_PENDING,FORWARD_NOT_DOWNLOADED,'MERGED_RECORD_UNCONFIRMED'):
            if m.kind not in ('file','file_candidate'):return False
            row,err=exact_row(adapter,m)
            if err or not row:return False
            ev,refs=_classify_app(adapter,row)
            if ev.get('classification')!='forward_file' or not refs:return False
            allowed=[]
            for r in refs:
                if r.kind=='image' and ('image' not in rule.kinds or policy.image=='original_only'):continue
                if r.kind=='video' and ('video' not in rule.kinds or policy.video=='confirmed_high_only'):continue
                if r.kind=='file' and 'file' not in rule.kinds:continue
                if r.kind not in ('image','video','file') or r.size<=0 or not isinstance(r.md5,str) or not re.fullmatch('[0-9a-f]{32}',r.md5) or r.md5=='0'*32:
                    continue
                allowed.append(r)
            if not allowed:return False
            resolved_positions=set()
            resolved_img_count=0
            if db is not None and db.execute("SELECT 1 FROM sqlite_master WHERE name='r4d_source_versions'").fetchone():
                for (body,) in db.execute(
                    'SELECT body FROM r4d_source_versions WHERE rule_id=? AND account=? AND chat=? AND shard=? AND local_id=? AND quality=?',
                    (rule.rule_id,*m.key,FORWARDED_GROUP)):
                    info=json.loads(body)
                    for entry in info.get('forward_entries') or ():
                        pos=entry.get('position')
                        if pos:resolved_positions.add(tuple(pos))
                        if entry.get('source_kind')=='image':resolved_img_count+=1
            unresolved=[r for r in allowed if tuple(r.position) not in resolved_positions]
            if not unresolved:return False
            account_dir=getattr(adapter.db,'account_dir',None)
            if not account_dir:return False
            base=Path(account_dir)
            if not base.is_absolute() or base.name!=m.account:return False
            rdir=find_forward_rec_dir(account_dir,m.account,m.chat,m.create_time,row.get('packed_info'))
            rec_listed=None
            def list_rec():
                nonlocal rec_listed
                if rec_listed is None:
                    rec_listed=[]
                    if rdir and rdir.is_dir():
                        for p in sorted(rdir.rglob('*')):
                            try:
                                if not p.is_file():continue
                                checked(p)
                                nm=p.name.lower()
                                if nm.endswith('_t') or nm.endswith('_t.dat'):continue
                                rec_listed.append((p,p.stat().st_size))
                            except (CoreError,OSError):continue
                return rec_listed
            unres_imgs=[r for r in unresolved if r.kind=='image']
            if unres_imgs and rdir and rdir.is_dir():
                for r in unres_imgs:
                    if len(r.position)==1 and r.position[0]>=1:
                        idx0=r.position[0]-1
                        for nm in (str(idx0),f'{idx0}.dat'):
                            try:
                                if checked(rdir/'Img'/nm).is_file():return True
                            except (CoreError,OSError):pass
                img_windows=[(max(1,r.size-32),r.size+128) for r in allowed if r.kind=='image']
                matched_files=sum(1 for _,sz in list_rec() if any(lo<=sz<=hi for lo,hi in img_windows))
                if matched_files>resolved_img_count:return True
            unres_vids=[r for r in unresolved if r.kind=='video']
            if unres_vids:
                want_sizes={r.size for r in unres_vids}
                if any(sz in want_sizes for _,sz in list_rec()):return True
                for month in _month_candidates(m.create_time):
                    vdir=base/'msg'/'video'/month
                    if vdir.is_dir():
                        for p in sorted(vdir.iterdir()):
                            try:
                                if p.is_file() and p.suffix.lower()=='.mp4':
                                    checked(p)
                                    if p.stat().st_size in want_sizes:return True
                            except (CoreError,OSError):continue
            unres_files=[r for r in unresolved if r.kind=='file' and r.name]
            if unres_files:
                fdir=base/'msg'/'file'
                for r in unres_files:
                    stem,ext=os.path.splitext(r.name)
                    family=re.compile(r'%s(?:\([1-9][0-9]*\))?%s'%(re.escape(stem),re.escape(ext)),re.I)
                    if any(sz==r.size and (p.name.casefold()==r.name.casefold() or family.fullmatch(p.name) or p.parent.name in ('F','File')) for p,sz in list_rec()):
                        return True
                    if fdir.is_dir():
                        for p in sorted(fdir.rglob('*')):
                            try:
                                if p.is_file() and family.fullmatch(p.name):
                                    checked(p)
                                    if p.stat().st_size==r.size:return True
                            except (CoreError,OSError):continue
            return False

        if reason=='MEDIA_NOT_AVAILABLE':
            if m.kind=='image':
                if 'image' not in rule.kinds or getattr(adapter,'media',None) is None or not callable(getattr(adapter.media,'image_status',None)):
                    return False
                st=call(adapter.media.image_status,m.chat,m.local_id,verify=False,shard=m.shard)
                tiers=(st or {}).get('tiers') or {}
                return bool(tiers.get('original')) if policy.image=='original_only' else bool(tiers.get('original') or tiers.get('mid'))
            if m.kind=='video':
                if 'video' not in rule.kinds:return False
                if policy.video=='confirmed_high_only':
                    row,err=exact_row(adapter,m)
                    if err or not row or row.get('local_type')!=43:return False
                    spec=raw_video_spec(adapter,row)
                    account_dir=getattr(adapter.db,'account_dir',None)
                    if not spec or not account_dir or type(m.create_time) is not int or m.create_time<=0:return False
                    base=Path(account_dir)
                    if not base.is_absolute() or base.name!=m.account:return False
                    vid,size,_=spec
                    month=datetime.fromtimestamp(m.create_time,timezone(timedelta(hours=8))).strftime('%Y-%m')
                    raw_p=checked(base/'msg'/'video'/month/(vid+'_raw.mp4'))
                    if raw_p.is_file() and 8<=raw_p.stat().st_size<=2*1024**3:
                        with raw_p.open('rb') as fp:
                            if b'ftyp' in fp.read(128):return True
                    ord_p=checked(base/'msg'/'video'/month/(vid+'.mp4'))
                    if ord_p.is_file() and ord_p.stat().st_size==size:
                        with ord_p.open('rb') as fp:
                            if b'ftyp' in fp.read(128):return True
                    return False
                return imported_video_available(adapter,m)
            if m.kind in ('file','file_candidate'):
                if 'file' not in rule.kinds or getattr(adapter,'media',None) is None or not callable(getattr(adapter.media,'_file_info',None)):
                    return False
                row,err=exact_row(adapter,m)
                if err or not row:return False
                info=call(adapter.media._file_info,row)
                if not isinstance(info,(tuple,list)) or len(info)!=3:return False
                fname,fsize,_=info
                if not isinstance(fname,str) or not fname or type(fsize) is not int or fsize<=0:return False
                account_dir=getattr(adapter.db,'account_dir',None)
                if not account_dir:return False
                base=Path(account_dir)
                if not base.is_absolute() or base.name!=m.account:return False
                fdir=base/'msg'/'file'
                if not fdir.is_dir():return False
                stem,ext=os.path.splitext(fname)
                family=re.compile(r'%s(?:\([1-9][0-9]*\))?%s'%(re.escape(stem),re.escape(ext)),re.I)
                for p in sorted(fdir.rglob('*')):
                    try:
                        if p.is_file() and family.fullmatch(p.name):
                            checked(p)
                            if p.stat().st_size==fsize:return True
                    except (CoreError,OSError):continue
                return False
    except (AdapterError,CoreError,OSError,ValueError,TypeError,OverflowError,AttributeError,LookupError):
        pass
    return False


def local_raw_video(adapter,m,row,stage,ffmpeg,ffprobe,event):
    from datetime import datetime, timezone, timedelta
    from target_publish import checked
    spec=raw_video_spec(adapter,row)
    account_dir=getattr(adapter.db,'account_dir',None)
    if not spec or not account_dir or type(m.create_time) is not int or m.create_time<=0:return None
    base=Path(account_dir)
    if not base.is_absolute() or base.name!=m.account:return None
    vid,size,expected=spec
    month=datetime.fromtimestamp(m.create_time,timezone(timedelta(hours=8))).strftime('%Y-%m')
    path=checked(base/'msg'/'video'/month/(vid+'_raw.mp4'))
    event('video_raw_declared')
    ordinary=not path.is_file()
    if ordinary:
        # A normal cache name alone proves nothing. Require the raw bytes.
        try:
            path=checked(base/'msg'/'video'/month/(vid+'.mp4'))
            if not path.is_file() or path.stat().st_size!=size:return None
        except (OSError,CoreError):return None
    if path.stat().st_size!=size:
        event('video_raw_size_mismatch');return pending('MESSAGE_METADATA_MISMATCH')
    target=(Path(tempfile.mkdtemp(dir=stage)) if ordinary else stage)/'verified_raw.mp4'
    checksum=hashlib.md5(usedforsecurity=False)
    with path.open('rb') as inp,target.open('xb') as dest:
        remaining=size
        while remaining:
            chunk=inp.read(min(remaining,1024*1024))
            if not chunk:break
            checksum.update(chunk);dest.write(chunk);remaining-=len(chunk)
        if remaining or inp.read(1) or checksum.hexdigest()!=expected:
            if ordinary:
                event('video_cache_not_raw')
                return None
            event('video_raw_digest_mismatch');return pending('MESSAGE_METADATA_MISMATCH')
    info,reason=video_check(target,ffmpeg,ffprobe)
    if reason:
        event('video_raw_validation_failed');return pending(reason)
    if ordinary:event('video_cache_matches_raw')
    event('video_raw_message_verified')
    quality=VIDEO_HD if min(info['display_width'],info['display_height'])>=1080 else VIDEO_RAW
    return Result('local_media_verified',quality,str(target),digest(target),size,
                  original_name=f'视频_{m.local_id}_微信原视频档_{info["display_width"]}x{info["display_height"]}.mp4')


def verified_viewer_image(adapter,m,row,stage,policy,fetch,event):
    """Only accept a fresh single export matching this exact message, never a UI path."""
    nodes=media_nodes(adapter,row,'image')
    spec=high_spec(nodes,'image')
    if not spec or spec[0]>128*1024**2:return None
    folder=Path(tempfile.mkdtemp(prefix='viewer-',dir=stage))
    fetch(m,row,folder)
    candidates=list(folder.iterdir())
    if len(candidates)!=1:return None
    p=safe_artifact(candidates[0],stage)
    if not p or p.stat().st_nlink!=1 or p.stat().st_size!=spec[0]:return None
    evidence=original_evidence(nodes,p)
    if evidence=='mismatch' or (policy.image=='original_only' and evidence!='exact'):return None
    ext,reason=image_check(p)
    if reason:return None
    quality=IMAGE_EXACT if evidence=='exact' else IMAGE_QUALITIES['original']
    event('image_viewer_verified')
    return Result('local_media_verified',quality,str(p),digest(p),p.stat().st_size,
                  original_name=f'图片_{m.local_id}_原图档{ext}')


def extract_media(adapter,m,stage,policy,*,ffmpeg=None,ffprobe=None,metrics=None,video_tier=None,image_tier=None,attachment_observer=None,forward_sources=None,source_files=None,upgrade_only=False,fetch_original=None):
    policy.validate(); metrics=metrics if metrics is not None else {}
    def event(k): metrics[k]=metrics.get(k,0)+1
    expected=None
    def peer():
        if not expected:return None
        try:
            item=source_files.peer(m,row,expected,stage,policy,ffmpeg,ffprobe)
            if item:event(item.quality)
            return item
        except (OSError,CoreError,AdapterError,ValueError,TypeError):
            event('peer_unavailable')
            return None
    if not stage.is_dir() or stage.is_symlink() or any(stage.iterdir()): raise CoreError('FRESH_STAGING_REQUIRED')
    try:
        row,reason=exact_row(adapter,m)
        if reason: return pending(reason)
        if m.kind in SOURCE_FILE and row.get('local_type')=={'image':3,'video':43}[m.kind]:
            # Never substitute another version on an exact repair request.
            if source_files and image_tier is None and video_tier is None and m.create_time and row.get('create_time')==m.create_time:
                try:
                    expected=source_md5(media_nodes(adapter,row,m.kind))
                    if expected:
                        result=source_files.resolve(m,expected,stage,ffmpeg,ffprobe)
                        if result:
                            event(result.quality)
                            return result
                    if m.kind=='image' and hasattr(source_files,'repeated_image'):
                        repeated=source_files.repeated_image(m,row,stage,policy)
                        if repeated:
                            event('image_repeat_verified')
                            return repeated
                except (OSError,CoreError,AdapterError,ValueError,TypeError):
                    event('source_file_unavailable')
            if video_tier in SOURCE_FILE.values() or image_tier in SOURCE_FILE.values() or video_tier==PEER_VIDEO or image_tier==PEER_IMAGE:return pending('MEDIA_NOT_AVAILABLE')
        if m.kind in ('file','file_candidate'):
            ev,ref=_classify_app(adapter,row)
            kind=ev['classification']
            if attachment_observer:attachment_observer(row.get('local_type'),ev)
            if kind=='forward_file':
                result=referenced_file(adapter,m,ref,forward_sources,stage,row=row,policy=policy,ffmpeg=ffmpeg,ffprobe=ffprobe)
                if isinstance(result,ForwardLinks):
                    event('forward_group_identified')
                    return result
                event('forward_file_verified' if result.quality==FORWARDED_FILE else 'forward_file_pending')
                return result
            if kind=='record_unknown':
                event('attachment_record_unknown')
                return pending('MERGED_RECORD_UNCONFIRMED')
            if kind=='nonfile': event('nonfile_excluded');return Result('excluded',reason='NONFILE_APP_MESSAGE')
            # Preserve P2 verified attachment path; require valid upstream _file_info even if XML unavailable here.
            if kind in ('conflict','malformed') or kind=='unknown' and (ev['xml_types'] or row.get('local_type') not in (49,(6<<32)|49) or not call(adapter.media._file_info,row)):
                event('attachment_'+kind);return pending('ATTACHMENT_TYPE_UNCONFIRMED')
            if kind=='file' and ref:
                info=call(adapter.media._file_info,row)
                if not isinstance(info,(tuple,list)) or len(info)!=3:return pending('ATTACHMENT_METADATA_MISSING')
                if not matches_file_spec(ref,info):
                    event('attachment_metadata_conflict')
                    return pending('MESSAGE_METADATA_MISMATCH')
                event('file_attempted')
                return attachment(adapter,m,stage,observed_row=row,observed_info=info)
            event('file_attempted'); return attachment(adapter,m,stage,observed_row=row)
        if m.kind=='image':
            if row.get('local_type')!=3: return pending('MEDIA_TYPE_MISMATCH')
            status=call(adapter.media.image_status,m.chat,m.local_id,verify=False,shard=m.shard)
            fetched=False
            cached_mid=None
            mid_failure=None
            def local_before_viewer():
                nonlocal cached_mid,mid_failure
                nodes=media_nodes(adapter,row,'image')
                spec=high_spec(nodes,'image')
                if not spec or spec[0]>128*1024**2 or not status['tiers'].get('mid'):return None
                # Never promote an ordinary encoding by dimensions or file name.
                if source_md5(nodes)!=spec[1]:return None
                try:
                    folder=Path(tempfile.mkdtemp(prefix='mid-probe-',dir=stage))
                    read=getattr(adapter.media,'download_native_mid',adapter.media.download_image)
                    candidate=safe_artifact(call(read,m.chat,m.local_id,save_dir=str(folder),tier='mid',shard=m.shard),folder)
                    if not candidate or candidate.stat().st_nlink!=1:return None
                    cached_mid=(folder,candidate)
                    evidence=original_evidence(nodes,candidate)
                    if evidence!='exact':return None
                    ext,reason=image_check(candidate)
                    if reason:return None
                    event('image_cache_matches_hd')
                    quality=IMAGE_EXACT
                    return Result('local_media_verified',quality,str(candidate),digest(candidate),spec[0],
                                  original_name=f'图片_{m.local_id}_原图档{ext}')
                except (AdapterError,CoreError,OSError) as exc:
                    # Without a viewer or refresh the very next native read is
                    # identical. Preserve its error, never cache it across items.
                    if isinstance(exc,AdapterError) and not fetch_original:
                        mid_failure=str(exc)
                    event('image_cache_probe_failed')
                    return None
            def confirmed_or_viewer(*,key_unavailable=False):
                fetch=fetch_original
                if key_unavailable and hasattr(type(fetch),'after_image_key_failure'):
                    fetch=fetch.after_image_key_failure
                return local_before_viewer() or verified_viewer_image(adapter,m,row,stage,policy,fetch,event)
            if (not fetch_original and image_tier is None and isinstance(status,Mapping)
                and isinstance(status.get('tiers'),Mapping) and status['tiers'].get('mid')
                and not status['tiers'].get('original')):
                local=local_before_viewer()
                if local:return local
            if fetch_original and isinstance(status,Mapping) and isinstance(status.get('tiers'),Mapping) and not status['tiers'].get('original'):
                fetched=True
                if image_tier is None and high_spec(media_nodes(adapter,row,'image'),'image'):
                    exported=confirmed_or_viewer()
                    if exported:return exported
                else:fetch_original(m,row,stage)
                status=call(adapter.media.image_status,m.chat,m.local_id,verify=False,shard=m.shard)
            if not isinstance(status,Mapping) or not isinstance(status.get('tiers'),Mapping):return peer() or pending('MEDIA_NOT_AVAILABLE')
            tiers={'original_only':('original',),'local_high':('original','mid'),'all':('original','mid','thumb')}[policy.image]
            if image_tier is not None:
                requested='original' if image_tier==IMAGE_EXACT else 'mid' if image_tier==IMAGE_QUALITIES['mid_png'] else next((t for t in tiers if IMAGE_QUALITIES[t]==image_tier),None)
                tiers=(requested,) if requested in tiers else ()
            elif upgrade_only:tiers=('original',)
            last='MEDIA_NOT_AVAILABLE'
            for tier in tiers:
                if tier=='mid':
                    higher=peer()
                    if higher:return higher
                if tier not in status['tiers']: continue
                if (tier=='original' and fetch_original and not fetched and image_tier is None
                    and not upgrade_only and hasattr(type(fetch_original),'prefer_native')
                    and fetch_original.prefer_native(m) and high_spec(media_nodes(adapter,row,'image'),'image')):
                    event('image_native_burst_attempt')
                    exported=verified_viewer_image(adapter,m,row,stage,policy,fetch_original.after_image_key_failure,event)
                    if exported:
                        event('image_worker_wait_avoided')
                        return exported
                    # One native attempt only. Retry the actual reader on failure.
                    fetched=True
                    fetch_original.native_burst=None
                event('image_'+tier+'_attempted')
                sub=Path(tempfile.mkdtemp(prefix=tier+'-',dir=stage))
                native=tier=='mid' and image_tier!=IMAGE_QUALITIES['mid']
                read=getattr(adapter.media,'download_native_mid',adapter.media.download_image) if native else adapter.media.download_image
                can_export=(tier=='original' and fetch_original and not fetched and image_tier is None)
                try:
                    if tier=='mid' and native and mid_failure is not None:
                        event('image_repeated_failure_avoided')
                        raise AdapterError(mid_failure)
                    if tier=='mid' and cached_mid and native:
                        p=safe_artifact(cached_mid[1],cached_mid[0])
                    else:
                        p=safe_artifact(call(read,m.chat,m.local_id,save_dir=str(sub),tier=tier,shard=m.shard),sub)
                except AdapterError as exc:
                    if can_export and str(exc) in ('UPSTREAM_CALL_FAILED','IMAGE_KEY_UNAVAILABLE'):
                        missing_key=str(exc)=='IMAGE_KEY_UNAVAILABLE'
                        exported=confirmed_or_viewer(key_unavailable=missing_key)
                        if exported:
                            if missing_key and hasattr(type(fetch_original),'remember_native_success') and m.key in fetch_original.seen:
                                fetch_original.remember_native_success(m)
                            return exported
                    raise
                if p is None:
                    if can_export:
                        exported=confirmed_or_viewer()
                        if exported:return exported
                    continue
                quality=IMAGE_QUALITIES[tier]
                if native and p.suffix.lower()=='.wxgf':
                    p,reason=save_wxgf_still(p,adapter.media,ffmpeg)
                    if reason:
                        event('image_wxgf_rejected')
                        return pending(reason)
                    quality=IMAGE_QUALITIES['mid_png']
                    event('image_wxgf_png_verified')
                ext,reason=image_check(p)
                if reason:
                    last=reason
                    event('image_decode_rejected')
                    if can_export:
                        exported=confirmed_or_viewer()
                        if exported:return exported
                    continue
                event('image_decoded')
                if tier=='original':
                    evidence=original_evidence(media_nodes(adapter,row,'image'),p)
                    if evidence=='mismatch':
                        last='MESSAGE_METADATA_MISMATCH';event('image_original_mismatch')
                        if can_export:
                            exported=confirmed_or_viewer()
                            if exported:return exported
                        continue
                    if evidence=='exact' and image_tier!=IMAGE_QUALITIES['original']:quality=IMAGE_EXACT
                if image_tier and quality!=image_tier:return pending('MEDIA_NOT_AVAILABLE')
                if policy.image=='original_only' and quality!=IMAGE_EXACT:return pending('IMAGE_ORIGINAL_UNCONFIRMED')
                return Result('local_media_verified',quality,str(p),digest(p),p.stat().st_size,original_name=f'图片_{m.local_id}_{ {"original":"原图档","mid":"普通缓存","thumb":"缩略图"}[tier]}{ext}')
            if 'mid' not in tiers:
                higher=peer()
                if higher:return higher
            return pending('IMAGE_ORIGINAL_UNCONFIRMED' if policy.image=='original_only' and last=='MEDIA_NOT_AVAILABLE' else last)
        if m.kind=='video':
            if row.get('local_type')!=43: return pending('MEDIA_TYPE_MISMATCH')
            strict=policy.video=='confirmed_high_only'
            raw_failure=None
            if strict and video_tier in (VIDEO_RAW,'video_cache_decoded'):return pending('VIDEO_HIGH_QUALITY_UNCONFIRMED')
            if video_tier!='video_cache_decoded':
                try:raw=local_raw_video(adapter,m,row,stage,ffmpeg,ffprobe,event)
                except (OSError,ValueError,OverflowError,CoreError,AdapterError):
                    event('video_raw_unavailable');raw=None;raw_failure=pending('ARTIFACT_IO_FAILED')
                expired=None
                # A preallocated, corrupt or truncated raw file is not a successful download.
                if fetch_original and not raw_failure and not video_tier and (raw is None or
                    raw.status=='pending' and raw.reason in ('MESSAGE_METADATA_MISMATCH','VIDEO_EMPTY_PLACEHOLDER','MEDIA_DECODE_FAILED')):
                    if raw_video_spec(adapter,row):
                        notice=fetch_original(m,row,stage)
                        if notice in (VIDEO_EXPIRED,RAW_EXPIRED):expired=notice
                        # Re-read only the message-bound path, never a file returned by the UI.
                        fresh=Path(tempfile.mkdtemp(dir=stage,prefix='video-check-'))
                        raw=local_raw_video(adapter,m,row,fresh,ffmpeg,ffprobe,event)
                    elif not strict and ordinary_video_spec(adapter,row):
                        if fetch_original(m,row,stage)==VIDEO_EXPIRED:expired=VIDEO_EXPIRED
                    else:event('video_fetch_no_raw_metadata')
                if raw and raw.status=='pending':
                    raw_failure,raw=raw,None
                if raw and video_tier==VIDEO_RAW:return replace(raw,quality=VIDEO_RAW)
                if raw and raw.quality==VIDEO_HD:return raw
                higher=peer()
                if higher:return higher
                if raw and not strict and not video_tier:return raw
                if expired and (strict or upgrade_only):return pending(expired)
            else:expired=False
            if raw_failure and (strict or video_tier or upgrade_only):return raw_failure
            if video_tier in (VIDEO_RAW,VIDEO_HD) or upgrade_only:return pending('VIDEO_HIGH_QUALITY_UNCONFIRMED')
            event('video_attempted')
            try:
                p=safe_artifact(call(adapter.media.download_video,m.chat,m.local_id,save_dir=str(stage),shard=m.shard),stage)
            except (AdapterError,OSError):
                if expired:return pending(expired)
                raise
            if p is None: return pending(expired) if expired else raw_failure or pending('MEDIA_NOT_AVAILABLE')
            if expired==RAW_EXPIRED or fetch_original and not raw_video_spec(adapter,row):
                ordinary=ordinary_video_spec(adapter,row)
                if ordinary:
                    import hashlib as hashes
                    with p.open('rb') as stream:
                        if p.stat().st_size!=ordinary[1] or hashes.file_digest(stream,'md5').hexdigest()!=ordinary[2]:
                            return pending(expired if expired else 'MEDIA_DIGEST_MISMATCH')
            info,reason=video_check(p,ffmpeg,ffprobe)
            if reason: return pending(expired if expired else reason)
            event('video_decoded')
            event('video_display_short_edge_ge_1080' if min(info['display_width'],info['display_height'])>=1080 else 'video_display_short_edge_lt_1080')
            # A7 did not prove highest-quality resource identity. Resolution is not proof of original/HD source.
            if policy.video=='confirmed_high_only': return pending('VIDEO_HIGH_QUALITY_UNCONFIRMED')
            return Result('local_media_verified','video_cache_decoded',str(p),digest(p),p.stat().st_size,original_name=f'视频_{m.local_id}_本地缓存_{info["display_width"]}x{info["display_height"]}.mp4')
        return pending('MEDIA_TYPE_MISMATCH')
    except AdapterError as e: return pending(str(e) if str(e) in REASONS else 'UPSTREAM_CALL_FAILED')
    except CoreError as e:
        if str(e)=='UNSAFE_ARTIFACT_PATH': return pending(str(e))
        raise
    except (OSError,ValueError,TypeError): return pending('ARTIFACT_IO_FAILED')


class FullMediaCollector(ConfiguredCollector):
    """Reuse P2 owned DB/layout; pilot policy is separate from immutable layout binding."""
    def __init__(self,root,rule,wxid):
        super().__init__(root,rule,wxid)
        with self.db:
            self.db.execute('CREATE TABLE IF NOT EXISTS pilot_media_policy(rule_id TEXT PRIMARY KEY,image TEXT NOT NULL,video TEXT NOT NULL)')
        old=self.db.execute('SELECT image,video FROM pilot_media_policy WHERE rule_id=?',(rule.rule_id,)).fetchone()
        self.policy=effective_policy(rule,MediaPolicy(*old).validate() if old else None)
    def save_policy(self,policy):
        policy.validate()
        with self.db:
            self.db.execute('INSERT INTO pilot_media_policy VALUES(?,?,?) ON CONFLICT(rule_id) DO UPDATE SET image=excluded.image,video=excluded.video',(self.configured_rule.rule_id,policy.image,policy.video))
        self.policy=policy
    def _accepted(self,result):
        return super()._accepted(result) or isinstance(result,Result) and result.status=='local_media_verified'
    def _quality_allowed(self,r,kind,result):
        if kind=='file': return result.status=='message_metadata_verified' and bool(result.original_name) and (result.quality in (FORWARDED_FILE,FORWARD_LOCAL_FILE) or super()._quality_allowed(r,kind,result))
        if result.status!='local_media_verified' or not result.original_name: return False
        return media_allowed(result.quality,kind,self.policy,r.kinds)
    def _pending_reason(self,result):
        return result.reason if isinstance(result,Result) and result.reason in REASONS|EXTRA_REASONS else 'QUALITY_POLICY'
    def _destination(self,r,m,kind,result,p):
        dest=super()._destination(r,m,kind,result,p)
        if kind=='file': return dest
        parts=list(dest.relative_to(self.root).parts);parts[2]={'image':'图片','video':'视频'}[kind]
        return self.root.joinpath(*parts)
    def process(self,r,m,result):
        if isinstance(result,Result) and result.status=='excluded' and result.reason=='NONFILE_APP_MESSAGE':
            if m.kind not in ('file','file_candidate') or (m.account,m.chat)!=(r.account,r.chat): raise CoreError('RULE_IDENTITY_MISMATCH')
            if self.already_archived(r,m): return 'already_archived'
            with self.db:
                self._rule(r); self._item(r,m,'excluded','NONFILE_APP_MESSAGE')
            return 'excluded'
        return super().process(r,m,result)
    def rule_summary(self,r):
        out=super().rule_summary(r)
        out['archived_quality']=dict(self.db.execute("SELECT quality,count(*) FROM items WHERE rule_id=? AND state='archived' GROUP BY quality",(r.rule_id,)))
        out['quality_upgrade_candidates']=sum(v for k,v in out['archived_quality'].items() if k in set(IMAGE_QUALITIES.values())|{'video_cache_decoded',PEER_IMAGE,PEER_VIDEO,VIDEO_RAW,VIDEO_HD})
        return out
