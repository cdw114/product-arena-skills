"""Inspect, recompose and audit academic OOXML presentations. Python >= 3.9."""
import sys, json, re, math, hashlib, zipfile, posixpath as pp, shutil, subprocess, tempfile
from pathlib import Path
import xml.etree.ElementTree as X
from urllib.parse import unquote
from io import BytesIO
from copy import deepcopy
from unicodedata import east_asian_width

BASE='http://schemas.openxmlformats.org/'
NS=dict(p=BASE+'presentationml/2006/main',a=BASE+'drawingml/2006/main',
        r=BASE+'officeDocument/2006/relationships',c=BASE+'package/2006/content-types',
        b=BASE+'package/2006/relationships')
for k,v in NS.items(): X.register_namespace(k,v)
def tag(s):
    k,local=s.split(':')
    return '{'+NS[k]+'}'+local
def sub(e,s,**kw):
    return X.SubElement(e,tag(s),{k:str(v) for k,v in kw.items()})
def xml(e):
    b=X.tostring(e,encoding='utf-8',xml_declaration=True)
    for k in ('b','c'):
        if e.tag.startswith('{'+NS[k]+'}'):
            b=b.replace(('xmlns:'+k+'=').encode(),b'xmlns=').replace(('<'+k+':').encode(),b'<').replace(('</'+k+':').encode(),b'</')
    return b
def sha(b): return hashlib.sha256(b).hexdigest()
def dump(path,data):
    Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
def read(p): return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def relpath(p): return pp.join(pp.dirname(p),'_rels',pp.basename(p)+'.rels')
def target(p,t):
    return pp.normpath(pp.join(pp.dirname(p),unquote(t))).lstrip('/')
def links(z,p):
    if relpath(p) not in z: return {}
    return {e.get('Id'):(e.get('Type').split('/')[-1],target(p,e.get('Target')))
            for e in X.fromstring(z[relpath(p)]) if e.get('TargetMode')!='External'}
def related(z,p,k): return [t for a,t in links(z,p).values() if a==k]
def link(rels,p,t,k):
    i=1
    while any(e.get('Id')=='rId'+str(i) for e in rels): i+=1
    rid='rId'+str(i)
    sub(rels,'b:Relationship',Id=rid,Target=pp.relpath(t,pp.dirname(p)),Type=NS['r']+'/'+k)
    return rid
def pkg(p):
    with zipfile.ZipFile(p) as f: return {n:f.read(n) for n in f.namelist() if not n.endswith('/')}
P='ppt/presentation.xml'
CT='[Content_Types].xml'
def slides(z):
    r=links(z,P)
    return [r[e.get(tag('r:id'))][1] for e in X.fromstring(z[P]).findall('p:sldIdLst/p:sldId',NS)]
def paragraphs(e):
    return [''.join(t.text or '' for t in p.iter(tag('a:t'))) for p in e.iter(tag('a:p'))]
def phs(z,path):
    for shape in X.fromstring(z[path]).findall('.//p:sp',NS):
        ph=shape.find('p:nvSpPr/p:nvPr/p:ph',NS)
        if ph is None: continue
        x=shape.find('p:spPr/a:xfrm',NS)
        box=None
        if x is not None and x.find('a:off',NS) is not None and x.find('a:ext',NS) is not None:
            box=[round(int(x.find('a:'+part,NS).get(a))/12700,3)
                 for part,a in [('off','x'),('off','y'),('ext','cx'),('ext','cy')]]
        yield dict(type=ph.get('type','obj'),idx=int(ph.get('idx','0')),box=box,
                   name=shape.find('p:nvSpPr/p:cNvPr',NS).get('name'))
def family(t):
    return 'title' if t in ['title','ctrTitle'] else 'body' if t in ['obj','body','subTitle','pic','chart','tbl','media'] else t
def inspect(z):
    size=X.fromstring(z[P]).find('p:sldSz',NS)
    data=dict(size_pt=[float(size.get(k))/12700 for k in ['cx','cy']],layouts=[],themes={},slides=[])
    for master in related(z,P,'slideMaster'):
        slots=list(phs(z,master))
        for theme in related(z,master,'theme'):
            root=X.fromstring(z[theme])
            data['themes'][theme]=dict(fonts={k: {e.tag.split('}')[-1] if 'script' not in e.attrib else e.get('script'):e.get('typeface') for e in root.findall('.//a:'+k+'/*',NS) if e.get('typeface') and e.get('script') in (None,'Hans','Hant','Jpan')} for k in ['majorFont','minorFont']},
             colors={e.tag.split('}')[-1]:e[0].get('lastClr',e[0].get('val')) for e in root.findall('.//a:clrScheme/*',NS) if len(e)})
        for path in related(z,master,'slideLayout'):
            l=X.fromstring(z[path])
            ph=list(phs(z,path))
            for s in ph:
                if not s['box']:
                    s['box']=next((m['box'] for m in slots if family(m['type'])==family(s['type']) and m['box']),None)
            data['layouts'].append(dict(path=path,master=master,name=l.find('p:cSld',NS).get('name',''),
                                        type=l.get('type','custom'),slots=ph))
    for i,p in enumerate(slides(z),1):
        names=related(z,p,'notesSlide')
        data['slides'].append(dict(page=i,path=p,layout=related(z,p,'slideLayout'),text=paragraphs(X.fromstring(z[p])),
                notes=paragraphs(X.fromstring(z[names[0]])) if names else [],
                images=related(z,p,'image'),charts=related(z,p,'chart')))
    return data

def image_size(b):
    if b.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png',int.from_bytes(b[16:20],'big'),int.from_bytes(b[20:24],'big')
    if b.startswith(b'\xff\xd8'):
        f=BytesIO(b[2:])
        while f.read(1)==b'\xff':
            m=f.read(1)
            while m==b'\xff': m=f.read(1)
            n=int.from_bytes(f.read(2),'big')
            if not m or n<2: break
            if m[0] in (192,193,194,195,197,198,199,201,202,203,205,206,207):
                d=f.read(5)
                return 'jpg',int.from_bytes(d[3:5],'big'),int.from_bytes(d[1:3],'big')
            f.seek(n-2,1)
    raise ValueError('Expected real PNG or JPEG, convert with pdftoppm or LibreOffice')
def tree(kind):
    root=X.Element(tag('p:'+kind))
    t=sub(sub(root,'p:cSld'),'p:spTree')
    nv=sub(t,'p:nvGrpSpPr')
    sub(nv,'p:cNvPr',id=1,name='')
    sub(nv,'p:cNvGrpSpPr')
    sub(nv,'p:nvPr')
    sub(t,'p:grpSpPr')
    if kind!='notesMaster': sub(sub(root,'p:clrMapOvr'),'a:masterClrMapping')
    return root,t
def nvshape(t,kind,name,slot=None):
    obj=sub(t,'p:'+kind)
    cap=kind[0].upper()+kind[1:]
    nv=sub(obj,'p:nv'+cap+'Pr')
    sub(nv,'p:cNvPr',id=len(t),name=name)
    sub(nv,'p:cNv'+cap+'Pr')
    extra=sub(nv,'p:nvPr')
    if slot: sub(extra,'p:ph',type=slot['type'],idx=slot['idx'])
    return obj
def xfrm(parent,box,frame=False):
    x=sub(parent,'p:xfrm' if frame else 'a:xfrm')
    l,t,w,h=[round(v*12700) for v in box]
    sub(x,'a:off',x=l,y=t)
    sub(x,'a:ext',cx=w,cy=h)
def units(s):
    return sum(1 if east_asian_width(c) in 'WF' else .32 if c in ' .,:;ilI' else .61 for c in s)
def fit(lines,b,sz,low,flags,role):
    for pt in range(sz,low-1,-1):
        n=sum(max(1,math.ceil(units(x)*pt*1.08/max(1,b[2]-10))) for x in lines)
        if n*pt*1.26+max(0,len(lines)-1)*4<=b[3]-4: return pt
    flags.append(role+': overflow risk at floor, shorten or reallocate')
    return low
def textbody(parent,lines,pt,role,cfg,cell=False):
    tb=sub(parent,'a:txBody' if cell else 'p:txBody')
    bp=sub(tb,'a:bodyPr',wrap='square',lIns=50800,rIns=50800,tIns=12700,bIns=12700,
           anchor='ctr' if role in ('title','footer','cell') else 't')
    sub(bp,'a:noAutofit')
    sub(tb,'a:lstStyle')
    for line in lines:
        p=sub(tb,'a:p')
        prop=sub(p,'a:pPr',lvl=0)
        if role!='notes':
            prop.set('marL','0')
            prop.set('indent','0')
            sub(sub(prop,'a:spcBef'),'a:spcPts',val=0)
            sub(sub(prop,'a:spcAft'),'a:spcPts',val=400 if role=='body' else 0)
            sub(prop,'a:buNone')
        r=sub(p,'a:r')
        rp=sub(r,'a:rPr',sz=round(pt*100),lang=cfg.get('lang','zh-CN'))
        if role in ('title','head'): rp.set('b','1')
        color=cfg.get(role+'_color',cfg.get('color'))
        if color: sub(sub(rp,'a:solidFill'),'a:srgbClr',val=color.lstrip('#'))
        for k in ('latin','ea'):
            if cfg.get(k): sub(rp,'a:'+k,typeface=cfg[k])
        sub(r,'a:t').text=str(line)
def textbox(t,b,lines,role,pt,cfg,slot=None,inherit=False):
    obj=nvshape(t,'sp',role,slot)
    props=sub(obj,'p:spPr')
    if not inherit: xfrm(props,b)
    if not slot:
        sub(sub(props,'a:prstGeom',prst='rect'),'a:avLst')
        sub(props,'a:noFill')
        sub(sub(props,'a:ln'),'a:noFill')
    textbody(obj,lines,pt,role,cfg)
def table(t,box,rows,cfg,flags):
    if not rows or not rows[0] or len(set(map(len,rows)))!=1: raise ValueError('table must be rectangular')
    obj=nvshape(t,'graphicFrame','evidence table')
    xfrm(obj,box,True)
    data=sub(sub(obj,'a:graphic'),'a:graphicData',uri=NS['a'].replace('/main','/table'))
    tbl=sub(data,'a:tbl')
    sub(tbl,'a:tblPr',firstRow=1,bandRow=1)
    grid=sub(tbl,'a:tblGrid')
    w=box[2]/len(rows[0])
    h=box[3]/len(rows)
    for _ in rows[0]: sub(grid,'a:gridCol',w=round(w*12700))
    pt=min(fit([str(c)],[0,0,w,h],cfg.get('table_pt',16),cfg.get('min_table',12),flags,'table') for row in rows for c in row)
    for i,row in enumerate(rows):
        tr=sub(tbl,'a:tr',h=round(h*12700))
        for value in row:
            cell=sub(tr,'a:tc')
            textbody(cell,[str(value)],pt,'head' if i==0 else 'cell',cfg,True)
            props=sub(cell,'a:tcPr',marL=50800,marR=50800,marT=12700,marB=12700,anchor='ctr')
            fill=sub(props,'a:solidFill')
            c=sub(fill,'a:schemeClr',val='accent1' if i==0 or i%2==0 else 'bg1')
            if i==0 or i%2==0: sub(c,'a:tint',val=72000 if i==0 else 91000)
def add_picture(t,box,b,z,rels,path,caption,flags,slot):
    ext,w,h=image_size(b)
    factor=min(box[2]/w,box[3]/h)
    r=[box[0]+(box[2]-w*factor)/2,box[1]+(box[3]-h*factor)/2,w*factor,h*factor]
    name='ppt/media/evidence_'+sha(b)[:16]+'.'+ext
    z[name]=b
    rid=link(rels,path,name,'image')
    pic=nvshape(t,'pic',caption,slot)
    pic.find('p:nvPicPr/p:cNvPr',NS).set('descr',caption)
    fill=sub(pic,'p:blipFill')
    sub(fill,'a:blip').set(tag('r:embed'),rid)
    sub(sub(fill,'a:stretch'),'a:fillRect')
    sp=sub(pic,'p:spPr')
    xfrm(sp,r)
    sub(sub(sp,'a:prstGeom',prst='rect'),'a:avLst')
    if 72/factor<100: flags.append('image below 100 ppi: '+caption)
    return dict(part=name,sha256=sha(b),pixels=[w,h],rect_pt=r,ppi=round(72/factor))


def choose(layouts,s,cover,visual):
    if s.get('layout'):
        matches=[l for l in layouts if s['layout'] in (l['path'],l['name'])]
        if len(matches)!=1: raise ValueError('select a unique layout by full part path: '+s['layout'])
        return matches[0]
    def score(l):
        slots=l['slots']
        n=sum(family(a['type'])=='body' and bool(a['box']) for a in slots)
        return (6*any(family(a['type'])=='title' for a in slots)
                +10*((l['type']=='title')==cover)-3*abs(n-(2 if visual and s.get('body') else 1))
                +2*(l['type'] in ('obj','twoObj'))-4*('vert' in l['type'].lower()))
    return max(layouts,key=score)
def inside(b,w,h):
    return b and min(b)>=0 and b[2]>0 and b[3]>0 and b[0]+b[2]<=w+.25 and b[1]+b[3]<=h+.25
def overlap(b,c):
    return min(b[0]+b[2],c[0]+c[2])-max(b[0],c[0])>1 and min(b[1]+b[3],c[1]+c[3])-max(b[1],c[1])>1
def compose(z,meta,path,s,i,cfg,base,old):
    W,H=meta['size_pt']
    flags=[]
    visuals=s.get('visuals',[])
    lines=s.get('body',[])
    if isinstance(lines,str): lines=lines.splitlines()
    cover=s.get('role','cover' if i==1 else 'content')=='cover'
    l=choose(meta['layouts'],s,cover,visuals)
    slots=l['slots']
    ts=next((a for a in slots if family(a['type'])=='title'),None)
    bs=[a for a in slots if family(a['type'])=='body']
    if not ts: flags.append('missing title placeholder: textbox fallback')
    if not bs and (lines or visuals): flags.append('missing content placeholder: textbox fallback')
    root,t=tree('sld')
    rels=X.Element(tag('b:Relationships'))
    link(rels,path,l['path'],'slideLayout')
    profile={**cfg,**s.get('style',{})}
    boxes=s.get('boxes',{})
    def rect(key,slot,fallback):
        if key in boxes: return boxes[key]
        return slot['box'] if slot and inside(slot['box'],W,H) else fallback
    title=rect('title',ts,[.05*W,.04*H,.90*W,.14*H])
    bottom=H*profile.get('bottom',.90)
    top=max(H*.19,title[1]+title[3]+7)
    if top>bottom-50 and (lines or visuals):
        flags.append('title leaves insufficient room')
        top=H*.22
    safe=[.05*W,top,.9*W,bottom-top]
    content=list(rect('body',bs[0] if bs else None,safe))
    if 'body' not in boxes and overlap(title,content): content=safe
    if 'body' not in boxes: content[3]=min(content[3],bottom-content[1])
    vslot=bs[1] if len(bs)>1 and lines else bs[0] if bs and not lines else None
    region=list(rect('visual',vslot,list(content)))
    if visuals and lines and 'visual' not in boxes and (not vslot or overlap(region,content)):
        x,y,w,h=content
        frac=profile.get('text_fraction',.41)
        content=[x,y,w*frac-6,h]
        region=[x+w*frac+6,y,w*(1-frac)-6,h]
    if 'visual' not in boxes: region[3]=min(region[3],bottom-region[1])
    records=[]
    def record(role,b,slot=None,pt=None):
        if not inside(b,W,H): flags.append(role+': out of bounds')
        if b[2]<=0 or b[3]<=0: raise ValueError('invalid box '+role+str(b))
        for a in records:
            if overlap(b,a['box']): flags.append(role+' overlaps '+a['role'])
        records.append(dict(role=role,box=b,idx=slot['idx'] if slot else None,pt=pt))
    def tx(role,b,txt,start,low,slot=None):
        if not txt: return
        floor=profile.get('min_'+role,low)
        pt=fit(txt,b,max(floor,profile.get(role+'_pt',start)),floor,flags,role)
        record(role,b,slot,pt)
        textbox(t,b,txt,role,pt,profile,slot,slot and slot['box']==b)
    tx('title',title,[s['title']],34 if cover else 30,22,ts)
    if lines: tx('body',content,lines,21 if not cover else 19,16,bs[0] if bs else None)
    images=[]
    for j,v in enumerate(visuals):
        x,y,w,h=region
        cols=s.get('cols',min(2,len(visuals)))
        rows=math.ceil(len(visuals)/cols)
        cw,ch=(w+10)/cols,(h+10)/rows
        box=v.get('box',[x+j%cols*cw,y+j//cols*ch,cw-10,ch-10])
        caption=v.get('caption','')
        if not caption or not v.get('source'): flags.append('missing figure/table caption or source')
        caph=v.get('caption_h',max(22,profile.get('caption_pt',13)*1.6)) if caption else 0
        area=box[:3]+[box[3]-caph]
        slot=vslot if j==0 and 'table' not in v and vslot and vslot['type'] in ('obj','pic') else None
        record('visual'+str(j+1),area,slot)
        if 'table' in v: table(t,area,v['table'],profile,flags)
        else:
            try:
                b=old[v['part']] if 'part' in v else (base/v['file']).read_bytes()
                images.append(dict(add_picture(t,area,b,z,rels,path,caption,flags,slot),visual_index=j))
            except (OSError,KeyError,ValueError,ZeroDivisionError) as e:
                flags.append('missing/invalid image '+str(e))
                textbox(t,area,['[Missing figure] '+caption],'body',16,profile)
        if caption:
            cap_y=box[1]+area[3]
            if 'table' not in v and len(images) and images[-1].get('visual_index')==j:
                actual=images[-1]['rect_pt']
                cap_y=min(cap_y,actual[1]+actual[3]+3)
                records[-1]['box']=actual
            tx('caption',[box[0],cap_y,box[2],caph],[caption],13,11)
    sources=s.get('sources',[])
    if not sources or not all(isinstance(a,str) and a.strip() for a in sources): flags.append('missing page source')
    if not s.get('notes'): flags.append('missing speaker notes')
    if not s.get('claim'): flags.append('missing claim')
    foot=s.get('footer',profile.get('footer','{page}')).replace('{page}',str(i)).replace('{total}',str(cfg['total']))
    if foot: tx('footer',boxes.get('footer',[.05*W,.925*H,.9*W,.055*H]),[foot],12,10)
    notes='\n'.join(str(x) for x in [s.get('notes',''),s.get('claim',''),*sources,
              *(v.get('source','') for v in visuals),s.get('uncertainty','')] if x)
    nr,nt=tree('notes')
    nvshape(nt,'sp','Slide Image',dict(type='sldImg',idx=2))
    sub(nt[-1],'p:spPr')
    textbox(nt,None,notes.splitlines(),'notes',12,{},dict(type='body',idx=cfg.get('notes_idx',1)),True)
    return root,rels,nr,dict(page=i,layout=l['path'],layout_name=l['name'],master=l['master'],
             elements=records,images=images,flags=list(dict.fromkeys(flags)),**{k:s[k] for k in
             ('title','body','claim','notes','sources','uncertainty','changes','from','seconds','visuals','role') if k in s})

def build(planfile,out):
    plan=read(planfile)
    base=Path(planfile).resolve().parent
    out=Path(out)
    out.mkdir(parents=True,exist_ok=True)
    if any((out/name).exists() for name in ['deck.pdf','render.json']) or any(out.glob('preview-*.png')):
        raise ValueError('Use a fresh output directory per revision to prevent stale previews')
    template=base/plan['template']
    z=pkg(template)
    meta=inspect(z)
    old=pkg(base/plan['starting']) if plan.get('starting') else {}
    old_pages=inspect(old)['slides'] if old else []
    pages=plan['slides']
    assert pages and meta['layouts'], 'empty slides or no template layout'
    cfg=dict(plan.get('style',{}),total=len(pages))
    flags=[]
    if len(pages)!=plan.get('count',len(pages)): flags.append('wrong slide count')
    seconds=sum(s.get('seconds',0) for s in pages)
    if 'seconds' in plan and seconds!=plan['seconds']: flags.append('time budget mismatch')
    used=set()
    for s in pages:
        for n in s.get('from',[]):
            if not 1<=n<=len(old_pages): flags.append('invalid origin '+str(n))
            else: used.add(n)
    omitted=sorted(set(range(1,len(old_pages)+1))-used)
    if omitted and not plan.get('omissions'): flags.append('unmapped starting pages '+str(omitted))
    pres=X.fromstring(z[P])
    pres.attrib.pop('{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable',None)
    # Remove stale extension references to old slide ids, while leaving master and layout files untouched.
    for e in list(pres):
        if e.tag in [tag('p:custShowLst'),tag('p:extLst')]: pres.remove(e)
    ids=pres.find('p:sldIdLst',NS)
    if ids is None:
        ids=X.Element(tag('p:sldIdLst'))
        pres.insert(list(pres).index(pres.find('p:sldSz',NS)),ids)
    ids.clear()
    rels=X.fromstring(z[relpath(P)])
    for e in list(rels):
        if e.get('Type').endswith('/slide'): rels.remove(e)
    ct=X.fromstring(z[CT])
    for e in ct:
        if e.get('PartName')=='/'+P: e.set('ContentType','application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml')
    def register(path,kind):
        if not any(e.get('PartName')=='/'+path for e in ct):
            sub(ct,'c:Override',PartName='/'+path,ContentType='application/vnd.openxmlformats-officedocument.presentationml.'+kind+'+xml')
    for ext,mime in [('png','image/png'),('jpg','image/jpeg')]:
        if not any(e.get('Extension')==ext for e in ct): sub(ct,'c:Default',Extension=ext,ContentType=mime)
    nm=related(z,P,'notesMaster')
    if not nm:
        name='ppt/notesMasters/notesMaster1.xml'
        nr,nt=tree('notesMaster')
        for typ,idx,b in [('sldImg',2,[54,40,432,290]),('body',1,[54,365,432,310])]:
            textbox(nt,b,[],typ,12,{},dict(type=typ,idx=idx))
            sub(nt[-1].find('p:txBody',NS),'a:p')
        sub(nr,'p:clrMap',bg1='lt1',tx1='dk1',bg2='lt2',tx2='dk2',**{a:a for a in ['accent1','accent2','accent3','accent4','accent5','accent6','hlink','folHlink']})
        z[name]=xml(nr)
        register(name,'notesMaster')
        rr=X.Element(tag('b:Relationships'))
        if meta['themes']:
            ntpath='ppt/theme/notesTheme.xml'
            z[ntpath]=z[next(iter(meta['themes']))]
            sub(ct,'c:Override',PartName='/'+ntpath,ContentType='application/vnd.openxmlformats-officedocument.theme+xml')
            link(rr,name,ntpath,'theme')
        z[relpath(name)]=xml(rr)
        lst=X.Element(tag('p:notesMasterIdLst'))
        pres.insert(1,lst)
        sub(lst,'p:notesMasterId').set(tag('r:id'),link(rels,P,name,'notesMaster'))
        nm=[name]
    cfg['notes_idx']=next((v['idx'] for v in phs(z,nm[0]) if v['type']=='body'),1)
    results=[]
    for i,s in enumerate(pages,1):
        path='ppt/slides/slide%d.xml'%i
        note='ppt/notesSlides/notesSlide%d.xml'%i
        root,rr,nr,rec=compose(z,meta,path,s,i,cfg,base,old)
        results.append(rec)
        sub(ids,'p:sldId',id=255+i).set(tag('r:id'),link(rels,P,path,'slide'))
        register(path,'slide')
        register(note,'notesSlide')
        link(rr,path,note,'notesSlide')
        nrels=X.Element(tag('b:Relationships'))
        link(nrels,note,path,'slide')
        link(nrels,note,nm[0],'notesMaster')
        z[path],z[relpath(path)],z[note],z[relpath(note)]=map(xml,[root,rr,nr,nrels])
    ct[:]=sorted(ct,key=lambda c:c.tag!=tag('c:Default'))
    z[P],z[relpath(P)]=xml(pres),xml(rels)
    # Reachability pruning avoids leaking stale sample slides, thumbnails, notes and media.
    rr=X.fromstring(z['_rels/.rels'])
    for e in list(rr):
        if e.get('Type').endswith('/thumbnail'): rr.remove(e)
    z['_rels/.rels']=xml(rr)
    keep=set()
    todo=['']
    while todo:
        p=todo.pop()
        if p in keep: continue
        if p and p not in z: raise ValueError('broken internal relationship '+p)
        keep.add(p)
        if relpath(p) in z: keep.add(relpath(p))
        todo.extend(t for k,t in links(z,p).values())
    for e in list(ct):
        if e.get('PartName') and unquote(e.get('PartName')).lstrip('/') not in keep: ct.remove(e)
    z[CT]=xml(ct)
    dest=out/'deck.pptx'
    with zipfile.ZipFile(dest.with_suffix('.tmp'),'w',zipfile.ZIP_DEFLATED) as f:
        for k in sorted((keep-{''})|{CT}): f.writestr(k,z[k])
    dest.with_suffix('.tmp').replace(dest)
    a=pkg(dest)
    assert len(slides(a))==len(results)
    for p,r in zip(slides(a),results):
        assert related(a,p,'slideLayout')==[r['layout']] and related(a,r['layout'],'slideMaster')==[r['master']]
        for part in [r['layout'],r['master'],*related(a,r['master'],'theme')]:
            assert a[part]==z[part]
        assert r['title'] in paragraphs(X.fromstring(a[p]))
        assert related(a,related(a,p,'notesSlide')[0],'slide')==[p]
    hashes={str(q):sha((base/q).read_bytes()) for q in [plan['template'],plan.get('starting'),*plan.get('materials',[])] if q and (base/q).is_file()}
    for m in plan.get('materials',[]):
        if m not in hashes: flags.append('missing source '+m)
    report=dict(case_id=plan.get('case_id'),inputs=hashes,deck_sha256=sha(dest.read_bytes()),
           audience=plan.get('audience'),seconds=seconds,unmapped_original_pages=omitted,omissions=plan.get('omissions'),
           package_check='reopened; slide-layout-master and notes relationships checked',themes=meta['themes'],
           size_pt=meta['size_pt'],flags=flags,pages=results,version='1.0',render='pending')
    dump(out/'evidence.json',report)
    dump(out/'replay.json',plan)
    (out/'speaker.md').write_text('\n\n'.join('## '+str(r['page'])+' '+r['title']+'\n\n'+r.get('notes','')+'\n\n'+' · '.join(r.get('sources',[])) for r in results),encoding='utf8')
    print(json.dumps([flags]+[[r['page'],r['flags']] for r in results if r['flags']],ensure_ascii=False))


def render(out):
    out=Path(out).resolve()
    deck=out/'deck.pptx'
    evidence=read(out/'evidence.json')
    if sha(deck.read_bytes())!=evidence['deck_sha256']: raise ValueError('Deck changed. Rebuild from updated plan.')
    report={'status':'partial','deck_sha256':evidence['deck_sha256'],'issues':[],'pages':[]}
    def run(cmd):
        p=subprocess.run([str(a) for a in cmd],capture_output=True,timeout=90)
        if p.returncode: raise RuntimeError(str(cmd[0])+' '+p.stderr.decode(errors='replace')[:400])
        return p.stdout.decode('utf8','replace')
    def norm(text): return re.sub(r'\s+','',text).casefold()
    try:
        with tempfile.TemporaryDirectory() as d:
            temp=Path(d)
            office=shutil.which('libreoffice') or shutil.which('soffice')
            if not office: raise RuntimeError('missing office renderer')
            report['renderer']=run([office,'--version']).strip()
            report['log']=run([office,'-env:UserInstallation='+(temp/'profile').as_uri(),'--headless','--convert-to','pdf','--outdir',temp,deck])
            pdf=temp/'deck.pdf'
            report['pdf_sha256']=sha(pdf.read_bytes())
            shutil.copyfile(pdf,out/'deck.pdf')
            if shutil.which('pdffonts'): report['pdf_fonts']=run(['pdffonts',pdf])
            if shutil.which('pdftoppm'):
                run(['pdftoppm','-scale-to','1350','-png',pdf,temp/'page'])
                files=sorted(temp.glob('page-*.png'),key=lambda p:int(p.stem.split('-')[-1]))
                if len(files)!=len(evidence['pages']): report['issues'].append('export page count mismatch')
                for i,p in enumerate(files,1):
                    name='preview-%03d.png'%i
                    shutil.copyfile(p,out/name)
                    report['pages'].append(dict(page=i,preview=name,sha256=sha(p.read_bytes())))
            else: report['issues'].append('no pdftoppm: inspect PDF manually')
            if shutil.which('pdftotext'):
                text=run(['pdftotext','-layout',pdf,'-']).split('\f')
                if text and not text[-1].strip(): text.pop()
                if len(text)!=len(evidence['pages']): report['issues'].append('extracted page count mismatch')
                z=pkg(deck)
                for i,(p,txt) in enumerate(zip(slides(z),text),1):
                    missing=[s for s in paragraphs(X.fromstring(z[p])) if norm(s) not in norm(txt)]
                    if missing: report['issues'].append(dict(page=i,check_text_or_order=missing))
                    if shutil.which('pdfimages'):
                        imgs=run(['pdfimages','-f',i,'-l',i,'-list',pdf])
                        if len(re.findall(r'\simage\s',imgs))<len(evidence['pages'][i-1]['images']):
                            report['issues'].append(dict(page=i,check_images=True))
            else: report['issues'].append('no pdftotext: compare visible text manually')
            if not report['issues']: report['status']='rendered; visual review required'
    except Exception as e: report['issues'].append(str(e))
    dump(out/'render.json',report)
    evidence['render']=report['status']
    dump(out/'evidence.json',evidence)
    print(report['status'],report['issues'])
    if not report.get('pdf_sha256'): sys.exit(2)

if __name__=='__main__':
    mode,*args=sys.argv[1:]
    if mode=='inspect': dump(args[1],inspect(pkg(args[0])))
    elif mode=='build': build(*args)
    elif mode=='render': render(*args)
    else: sys.exit('inspect TEMPLATE REPORT | build PLAN OUT | render OUT')


