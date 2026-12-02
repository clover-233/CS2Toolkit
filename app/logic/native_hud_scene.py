"""Bounded, independently positioned HUD parts derived from KillConfirm 5.0.

Small transparent parts are prepared on a worker. Empty screen-sized images
are never retained. Qt and Game Bar consume the same frames and event ages.
Source: eachkinji/KillConfirmGameBar db0b8dbe (GPL-3.0).
"""
from dataclasses import dataclass
import hashlib
import json
import math
from collections import OrderedDict
from threading import RLock

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPen

from .builtin_effects import PreparedEffect
from .native_effect_profiles import (_clamp, _ease, _image, _load, _mix, _draw,
                                     BF2042_ALPHA, BF2042_SIZE, BF2042_X, _curve)
from . import builtin_media

LIFETIMES = {'deltaforce':3550, 'battlefield5':3550, 'battlefield2042':3170,
             'battlefield1':4700, 'battlefield4':4800, 'pubg':5500,
             'apex':3780, 'modernwarfare2019':1500, 'overwatch':3200, 'dagoujiao':30000}
LIMITS = {'deltaforce':7, 'battlefield5':7, 'battlefield2042':10,
          'battlefield1':5, 'battlefield4':5, 'pubg':5, 'apex':4,
          'modernwarfare2019':6, 'overwatch':5, 'dagoujiao':1}

_sources = OrderedDict()
_source_lock = RLock()
_source_bytes = 0


def _cached_source(identity, root):
    """Bounded source reuse; stat invalidation also supports resource updates."""
    global _source_bytes
    from .builtin_effects import _stat
    entry = builtin_media.find_entry('icon', identity, root)
    if entry is None: raise ValueError('Unknown HUD image')
    path = builtin_media.media_path(entry, root)
    key = (str(path), _stat(path))
    with _source_lock:
        cached = _sources.get(key)
        if cached is not None:
            _sources.move_to_end(key)
            return cached[0]
    result = _load(identity, root)
    cost = result[0].sizeInBytes() + len(result[3])
    with _source_lock:
        if key not in _sources and cost <= 32*1024*1024:
            while _sources and _source_bytes + cost > 32*1024*1024:
                _, (_, old_cost) = _sources.popitem(last=False); _source_bytes -= old_cost
            _sources[key] = (result, cost); _source_bytes += cost
    return result


@dataclass(frozen=True)
class ScenePart:
    name: str
    effect: PreparedEffect
    anchor: str
    offset: tuple
    size: tuple


@dataclass(frozen=True)
class PreparedScene:
    profile: str
    parts: tuple
    duration_ms: int

    @property
    def byte_count(self): return sum(part.effect.byte_count for part in self.parts)


def scene_geometries(scene, canvas, configured):
    width,height=canvas; x,y,w,h=configured
    factor=min(w/320.,h/320.)
    dx=x+w/2-width/2
    dy=y+h/2-(height-h/2-100)
    result=[]
    for part in scene.parts:
        cx,cy=(x+w/2,y+h/2) if part.anchor=='configured' else (width/2+dx,height/2+dy)
        pw,ph=(max(1,round(n*factor)) for n in part.size)
        px=round(cx+part.offset[0]*factor-pw/2)
        py=round(cy+part.offset[1]*factor-ph/2)
        result.append((max(0,min(max(0,width-pw),px)),
                       max(0,min(max(0,height-ph),py)),pw,ph))
    return result


def _font(size):
    font=QFont('Microsoft YaHei UI');font.setPixelSize(max(5,round(size)));font.setWeight(QFont.Bold)
    return font


def _text(p,text,x,y,size=11,color='white',align='center',opacity=1):
    p.save();p.setOpacity(_clamp(opacity));p.setFont(_font(size))
    text=str(text)[:80]
    bounds=QFontMetricsF(p.font()).boundingRect(text)
    left=x-bounds.width()/2 if align=='center' else x-bounds.width() if align=='right' else x
    p.setPen(QColor(0,0,0,150));p.drawText(QPointF(left+1,y+size+1),text)
    p.setPen(QColor(color));p.drawText(QPointF(left,y+size),text);p.restore()


def _safe_feedback(value):
    value=value if isinstance(value,dict) else {}
    result={key:str(value.get(key,''))[:40] for key in ('weapon','target')}
    for key in ('reward','score','count'):
        number=value.get(key,0)
        result[key]=max(0,min(10_000_000,number)) if type(number) is int else 0
    result['headshot']=value.get('headshot') is True
    return result


def prepare_scene(document, description, size, root, events=()):
    profile=document.get('animation',{}).get('profile')
    if profile not in LIFETIMES: raise ValueError('Unknown HUD profile')
    raw=events or ({'image_id':document.get('image_id'),'age_ms':0,
                    'feedback':{'count':1,'reward':300,'score':300,'target':'敌方玩家'}},)
    if len(raw)>30: raise ValueError('Too many HUD events')
    records=[]
    for item in raw:
        age=item.get('age_ms')
        if isinstance(age,bool) or not isinstance(age,(int,float)) or not math.isfinite(age) or age<0:
            raise ValueError('Invalid HUD age')
        identity=item.get('image_id')
        if not isinstance(identity,str):raise ValueError('Invalid HUD image')
        if age<LIFETIMES[profile]:records.append((identity,round(age),_safe_feedback(item.get('feedback'))))
    records=records[-LIMITS[profile]:]
    if not records:raise ValueError('No live HUD events')
    images={};dependencies=[];encoded_size=decoded_size=0
    digest=hashlib.sha256(description+json.dumps(records,sort_keys=True).encode())
    def load(identity,required=True):
        nonlocal encoded_size,decoded_size
        if identity in images:return images[identity]
        if not required and builtin_media.find_entry('icon',identity,root) is None:return None
        image,path,stamp,encoded=_cached_source(identity,root)
        encoded_size+=len(encoded);decoded_size+=image.sizeInBytes()
        if encoded_size>48*1024*1024 or decoded_size>96*1024*1024:
            raise ValueError('HUD source budget exceeded')
        images[identity]=image;dependencies.append((path,stamp));digest.update(encoded)
        return image
    for identity,_,_ in records:load(identity)
    extras={}
    if profile=='battlefield2042':
        for i in range(5):
            image=load(f'icon:battlefield2042__killconfirm__textures__Glitch{i}.png',False)
            if image is not None:extras[i]=image
    white=load('icon:overwatch__killconfirm__textures__kill_icon_white.png',False) if profile=='overwatch' else None
    upper_icon=load('icon:modernwarfare2019__killconfirm__textures__killcon.png',False) if profile=='modernwarfare2019' else None
    latest=records[-1][2]
    duration=max(LIFETIMES[profile]-age for _,age,_ in records)
    if profile=='dagoujiao':
        count=max(1,latest['count']);rate=.5+.5*(count-1) if count<5 else 1.
        source=11205 if 'animals' in records[-1][0] else 4110 if count>=5 else 437
        duration=max(100,min(30000,round(source/rate)))
    specs=[]
    def part(name,logical_size,anchor,offset,life,draw):
        specs.append((name,logical_size,anchor,offset,max(1,round(life)),draw))

    def age_records(t,life=None):
        return [(identity,age+t,feedback) for identity,age,feedback in records
                if age+t<(life or LIFETIMES[profile])]

    def marker(p,t):
        identity,age,feedback=records[-1];age+=t
        # Reuse the source-derived short marker clock; the lower HUD runs longer.
        marker_life={'apex':820,'modernwarfare2019':940,'overwatch':868}[profile]
        if age>=marker_life:return
        span=104/.7 if profile=='apex' else 210 if profile=='modernwarfare2019' else 320
        p.save();p.translate((320-span)/2,(320-span)/2)
        _draw(profile,p,images,[(identity,age)],0,span,span,{})
        p.restore()
        if profile=='modernwarfare2019' and feedback['headshot']:
            alpha=_clamp((940-age)/300)
            p.save();p.setPen(QPen(QColor(244,36,29,round(255*alpha)),4.2,Qt.SolidLine,Qt.FlatCap))
            for sx in (-1,1):
                for sy in (-1,1):p.drawLine(QPointF(160+sx*74,160+sy*74),QPointF(160+sx*91,160+sy*91))
            p.restore()
        if profile=='apex':
            _text(p,f"${feedback['reward']:,}",230,65-min(22,max(0,(age-620)/200*22)),21,
                  '#ffc62a' if feedback['headshot'] else 'white',align='left',opacity=_clamp((820-age)/200))

    def stacked(p,t):
        live=age_records(t)
        for index,(_,age,feedback) in enumerate(live[-4:]):
            y=10+(len(live[-4:])-1-index)*44
            alpha=_clamp(age/150)*_clamp((LIFETIMES[profile]-age)/300)
            _text(p,'消灭了',170,y,16,opacity=alpha,align='right')
            _text(p,feedback['target'] or '敌方玩家',178,y,16,'#ee4848',align='left',opacity=alpha)
            _text(p,f"得到 ${feedback['reward']:,} 金钱",180,y+21,11,opacity=alpha)

    def ow_cards(p,t):
        live=age_records(t,3200)
        for index,(_,age,feedback) in enumerate(live):
            cy=280-(len(live)-1-index)*52
            label=feedback['target'] or '敌方玩家'
            font=_font(20);tw=QFontMetricsF(font).horizontalAdvance(label);cw=54+tw
            opacity=0.;color=QColor(246,218,224,235)
            if age<90:sw,sh=520*_ease(age/90),2
            elif age<210:sw,sh=520,_mix(2,44,_ease((age-90)/120));color=QColor(229,112,134,238)
            elif age<380:sw,sh=_mix(520,cw,_ease((age-210)/170)),44;color=QColor(229,112,134,238)
            elif age<2760:sw,sh=cw,44;opacity=_ease((age-380)/180);color=QColor(215,49,76,242)
            elif age<2940:sw,sh=cw,_mix(44,2,_ease((age-2760)/180));opacity=1-_ease((age-2760)/100);color=QColor(215,49,76,242)
            else:sw,sh=cw*(1-_ease((age-2940)/260)),2
            p.setPen(Qt.NoPen);p.setBrush(color);p.drawRoundedRect(QRectF(275-sw/2,cy-sh/2,sw,sh),min(2.5,sh/2),min(2.5,sh/2))
            if opacity>0:
                if white is not None:_image(p,white,275-cw/2+22.5,cy,27,opacity)
                _text(p,label,275-cw/2+43,cy-12,20,opacity=opacity,align='left')

    def hud(p,t):
        live=age_records(t)
        if not live:return
        newest=live[-1][2]
        if profile in ('deltaforce','battlefield5','battlefield2042'):
            spacing={'deltaforce':21.48,'battlefield5':23.4,'battlefield2042':31.25}[profile]
            base={'deltaforce':20.48,'battlefield5':22.4,'battlefield2042':30}[profile]
            cy=50
            for index,(identity,age,feedback) in enumerate(live):
                target=(index-(len(live)-1)/2)*spacing
                direction=1 if profile=='battlefield2042' else -1
                if index<len(live)-1:
                    target+=spacing/2*(1-_ease((t+records[-1][1])/300))
                x=180+direction*target
                alpha=_clamp((LIFETIMES[profile]-age)/300)
                if profile=='battlefield2042':
                    _image(p,images[identity],x,cy,base,alpha)
                    if age<=467:
                        _image(p,images[identity],x+_curve(BF2042_X,age),cy,_curve(BF2042_SIZE,age),_clamp(_curve(BF2042_ALPHA,age))*alpha)
                        glitch=0 if age<183 else 1 if age<250 else 2 if age<267 else 3 if age<317 else 4
                        if 167<=age<350 and glitch in extras:_image(p,extras[glitch],x,cy,38,.27*alpha)
                else:
                    _image(p,images[identity],x,cy,base*_mix(4 if profile=='deltaforce' else 5,1,_ease(age/300)),alpha*_ease(age/100))
                    if feedback['headshot'] and 100<=age<=400:
                        progress=(age-100)/300
                        p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor(255,174,75,round(255*(1-progress)**2)),max(.1,3*(1-progress))))
                        radius=_mix(10,42,_ease(progress));p.drawEllipse(QPointF(x,cy),radius,radius)
            number=round(_mix(max(0,newest['score']-newest['reward']),newest['score'],_ease((t+records[-1][1])/500)))
            if profile=='battlefield2042':_text(p,f'累计 ${number:,}',265,76,15,align='left')
            else:_text(p,f'${number:,}',180,80,19,'#ffb329' if profile=='deltaforce' and number>=1000 else 'white')
            for index,(_,age,feedback) in enumerate(live[-4:]):
                y=106+(len(live[-4:])-1-index)*15
                alpha=_clamp(age/150)*_clamp((LIFETIMES[profile]-age)/300)
                label='爆头击杀' if feedback['headshot'] else '击杀'
                weapon=f" [{feedback['weapon']}]" if feedback['weapon'] else ''
                target=f" {feedback['target']}" if profile=='battlefield2042' and feedback['target'] else ''
                _text(p,f"{label}{weapon}{target} +${feedback['reward']:,}",180,y,10,
                      '#ffb329' if profile=='deltaforce' else 'white',opacity=alpha)
        elif profile=='battlefield1':
            identity,age,feedback=live[-1]
            alpha=_clamp(age/200)*_clamp((4700-age)/200);fold=_ease(age/220)
            p.fillRect(QRectF(40,36,280*fold,48),QColor(28,28,28,round(165*alpha)))
            reveal=_clamp((age-220)/115)*alpha
            _image(p,images[identity],62,60,27,reveal)
            _text(p,feedback['target'] or '敌方玩家',175,40,13,'#ff3030',opacity=reveal)
            _text(p,feedback['weapon'],175,60,10,opacity=reveal)
            _text(p,feedback['count'] or 1,299,47,17,opacity=reveal)
            for index,(_,age,item) in enumerate(live[-4:]):
                _text(p,('精准击败' if item['headshot'] else '击杀')+f" +${item['reward']:,}",170,96+index*13,10,opacity=_clamp((4700-age)/300))
            _text(p,f"${round(_mix(max(0,feedback['score']-feedback['reward']),feedback['score'],_ease(t/500))):,}",265,98,18,align='left',opacity=alpha)
        elif profile=='battlefield4':
            for index,(_,age,item) in enumerate(live[-5:]):
                y=40+(len(live[-5:])-1-index)*18
                alpha=_clamp((4800-age)/300)*(1-index*.12)
                reveal=_clamp(age/350)
                label='精准击败' if item['headshot'] else '敌人被击杀'
                weapon=f"[{item['weapon']}] " if item['weapon'] else ''
                killtext=weapon+(item['target'] or '敌方玩家')
                p.save();p.setClipRect(QRectF(15+240*(1-reveal),y-5,240*reveal,30))
                _text(p,(label if age<800 else killtext)+f" +${item['reward']:,}",250,y,11,align='right',opacity=alpha);p.restore()
            _text(p,f"${round(_mix(max(0,newest['score']-newest['reward']),newest['score'],_ease(t/500))):,}",260,40,20,align='left')
        elif profile=='pubg':
            for index,(_,age,item) in enumerate(live[-4:]):
                weapon=f"你用 {item['weapon']} " if item['weapon'] else ''
                label=weapon+('命中头部' if item['headshot'] else '')+'淘汰了 '+(item['target'] or '敌方玩家')
                alpha=_clamp(age/100)*_clamp((5500-age)/500)
                _text(p,label,180,20+index*21,12,opacity=alpha)
            _text(p,f"{newest['count'] or 1} 淘汰敌人",180,120,20,'#ff3500')

    if profile in ('apex','modernwarfare2019','overwatch'):
        part('marker',(320,320),'configured',(0,0),{'apex':820,'modernwarfare2019':940,'overwatch':868}[profile],marker)
        if profile=='overwatch':part('cards',(550,320),'configured',(340,0),duration,ow_cards)
        elif profile=='apex':part('cards',(360,200),'configured',(260,0),duration,stacked)
        else:
            def mw_feed(p,t):
                for index,(_,age,item) in enumerate(age_records(t)[-6:]):
                    alpha=_clamp((1500-age)/380)
                    _text(p,f"+${item['reward']:,}  "+('爆头' if item['headshot'] else '击杀'),10,10+index*21,18,'#ffd54d',align='left',opacity=alpha)
            def mw_upper(p,t):
                if t>=1450:return
                fade=_clamp(t/70)*_clamp((1450-t)/400)
                pop=_mix(2.25,1,_ease(t/180))
                if upper_icon is not None:_image(p,upper_icon,180,66,98*pop,fade)
                p.fillRect(QRectF(50,148,260,38),QColor(170,135,43,round(150*fade)))
                _text(p,f"{latest['count'] or 1} 连杀",180,154,22,opacity=fade)
            def mw_lower(p,t):
                if t>=1320:return
                fade=_clamp(t/100)*_clamp((1320-t)/390)
                pop=_mix(.48,1.24,_ease(t/82)) if t<82 else _mix(1.24,1,_ease((t-82)/114))
                label=f"第{latest['count'] or 1}杀"
                p.save();p.translate(180,60);p.scale(pop,pop)
                width=QFontMetricsF(_font(25)).horizontalAdvance(label)+18
                p.fillRect(QRectF(-width/2,-23,width,46),QColor(3,4,4,round(172*fade)))
                p.setPen(QPen(QColor(235,61,58,round(238*fade)),1.35));p.setBrush(Qt.NoBrush)
                p.drawRect(QRectF(-width/2,-23,width,46))
                _text(p,label,0,-17,25,'#ff5b58',opacity=fade);p.restore()
            part('feed',(330,170),'configured',(300,0),1500,mw_feed)
            part('upper',(360,210),'configured',(0,-200),1450,mw_upper)
            part('cards',(360,120),'configured',(0,135),1320,mw_lower)
    elif profile=='dagoujiao':
        identity=records[-1][0];count=max(1,latest['count'])
        scale=.5+(min(count,4)-1)*.5 if count<5 else 2.
        def dog(p,t):
            impact=min(250,duration*.24);settle=max(impact+1,min(520,duration*.46))
            pop=_mix(.08,1.18,_ease(t/impact)) if t<=impact else _mix(1.18,1,_ease((t-impact)/(settle-impact)))
            fade=1-_ease((t-duration*.68)/(duration*.32));shake=max(0,1-t/390)
            _image(p,images[identity],210+math.sin(t*.12)*9*shake,210+math.cos(t*.16)*6*shake,
                   360*pop,_clamp(t/70)*fade*.5)
        part('cards',(420*scale,420*scale),'configured',(0,0),duration,dog)
        # Painter coordinates remain420x420; target geometry supplies progression.
    else:part('cards',(360,200),'configured',(0,0),duration,hud)

    # Fixed allocation budget across all parts; long static holds merge instead
    # of storing thousands of identical transparent images.
    pixel_sizes=[]
    for _,logical,_,_,_,_ in specs:
        logical=(420,420) if profile=='dagoujiao' else logical
        scale=min(1,512/max(logical),max(.25,min(size)/320))
        pixel_sizes.append(tuple(max(1,round(n*scale)) for n in logical))
    capacity=min(90,max(8,(48*1024*1024)//sum(w*h*4 for w,h in pixel_sizes)))
    parts=[]
    for spec,(pw,ph) in zip(specs,pixel_sizes):
        name,logical,anchor,offset,life,draw=spec
        source_size=(420,420) if profile=='dagoujiao' else logical
        keys={0,life}
        for _,age,_ in records:
            for moment in (55,90,100,130,150,195,210,220,300,335,380,400,520,560,620,640,760,800,820,868,940,1120,1320,1450,1500,2760,2940,3200):
                if 0<moment-age<life:keys.add(round(moment-age))
        windows=[(0,min(600,life)),(max(0,life-600),life)]
        if profile=='dagoujiao':windows=[(0,min(520,life)),(round(life*.68),life)]
        if name in ('feed','cards') and profile not in ('dagoujiao','overwatch'):
            windows.append((0,min(1500,life)))
        samples=sorted(set(round(a+i*1000/60) for a,b in windows for i in range(math.ceil((b-a)*60/1000))) | keys)
        samples=[n for n in samples if 0<=n<=life]
        if len(samples)>capacity+1:
            samples=sorted(set(samples[round(i*(len(samples)-1)/capacity)] for i in range(capacity+1)))
        frames=[];delays=[]
        for start,end in zip(samples,samples[1:]):
            image=QImage(pw,ph,QImage.Format_ARGB32_Premultiplied);image.fill(Qt.transparent)
            p=QPainter(image);p.setRenderHint(QPainter.Antialiasing);p.setRenderHint(QPainter.SmoothPixmapTransform)
            p.scale(pw/source_size[0],ph/source_size[1])
            try:draw(p,start)
            finally:p.end()
            if frames and frames[-1]==image:delays[-1]+=end-start
            else:frames.append(image);delays.append(end-start)
        source,stamp=dependencies[0]
        key=hashlib.sha256(digest.digest()+name.encode()+str((pw,ph)).encode()).hexdigest()
        effect=PreparedEffect(key,tuple(frames),life,source,stamp,tuple(dependencies[1:]),tuple(delays))
        parts.append(ScenePart(name,effect,anchor,offset,logical))
    scene=PreparedScene(profile,tuple(parts),max(part.effect.duration_ms for part in parts))
    if scene.byte_count>48*1024*1024:raise ValueError('HUD frames exceed budget')
    return scene
