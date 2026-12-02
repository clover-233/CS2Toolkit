"""Source-derived icon motion from KillConfirm 5.0 (db0b8dbe).

Only data available to this tool is drawn: no invented victim, weapon or money.
All rasterization is on a worker. Coordinates here describe a compact icon
viewport, independent of the Game Bar host and its positioning code.
"""
import hashlib
import json
import math
from pathlib import Path

from PySide6.QtCore import QBuffer, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QImage, QImageReader, QPainter, QPen

from . import builtin_media

LIFETIMES = {'deltaforce':3550, 'battlefield5':3550, 'battlefield2042':3170,
             'battlefield1':4700, 'battlefield4':4800, 'pubg':5500,
             'apex':820, 'modernwarfare2019':940, 'overwatch':868, 'dagoujiao':2150}
LIMITS = {'deltaforce':7, 'battlefield5':7, 'battlefield2042':10,
          'battlefield4':5, 'pubg':5}


def lifetime_ms(profile):
    if profile not in LIFETIMES:
        raise ValueError('Unknown native animation profile')
    return LIFETIMES[profile]


def concurrency_limit(profile):
    lifetime_ms(profile)
    return LIMITS.get(profile, 1)


def _clamp(x): return max(0., min(1., x))
def _ease(x): return 1-(1-_clamp(x))**3
def _mix(a,b,t): return a+(b-a)*t


def _curve(keys, elapsed):
    # Original BF2042 CurveKey stores a cubic polynomial in segment seconds.
    key=keys[0]
    for candidate in keys:
        if elapsed < candidate[0]: break
        key=candidate
    t=max(0,elapsed-key[0])/1000
    return ((key[1]*t+key[2])*t+key[3])*t+key[4]


BF2042_ALPHA=((0,0,0,0,0),(50,-129599.9375,3239.999023,0,0),
 (66.6667,0,0,0,.3),(166.6667,0,0,0,.3),(266.6667,16200.00293,-810.000061,0,.3),
 (300,0,0,0,0),(450,0,0,0,0))
BF2042_SIZE=((0,0,0,0,50),(50,0,0,0,50),(66.6667,0,0,0,50),
 (150,11851.850586,-2666.666504,0,50),(300,0,0,0,30),(450,0,0,0,30))
BF2042_X=((0,0,0,0,2.94),(150,0,0,-54.60001,2.94),(166.6667,0,0,-97.199997,2.03),
 (216.6667,0,.000191,76.399979,-2.83),(266.6667,0,0,-29.700003,.99),
 (300,0,0,1.767213,0),(450,0,0,0,.265082))


def _events(document, profile, events):
    values=events or ({'image_id':document.get('image_id'),'age_ms':0},)
    if len(values)>30: raise ValueError('Too many native events')
    result=[]
    for item in values:
        age=item.get('age_ms')
        if isinstance(age,bool) or not isinstance(age,(int,float)) or not math.isfinite(age) or age<0:
            raise ValueError('Invalid native event age')
        identity=item.get('image_id')
        if not isinstance(identity,str): raise ValueError('Invalid native image')
        if age<lifetime_ms(profile): result.append((identity,int(age)))
    return result[-concurrency_limit(profile):]


def _schedule(profile, events, duration, capacity):
    boundaries={0,duration}
    dense=[]
    windows={'deltaforce':[(0,300),(3250,3550)],'battlefield5':[(0,400),(3250,3550)],
             'battlefield2042':[(0,467),(2890,3170)],'battlefield1':[(0,335),(4500,4700)],
             'battlefield4':[(0,350),(800,1150),(4500,4800)],'pubg':[(0,600),(5000,5500)],
             'apex':[(0,195),(620,820)],'modernwarfare2019':[(0,520),(640,940)],
             'overwatch':[(0,868)],'dagoujiao':[(0,520),(1462,2150)]}[profile]
    if profile=='apex': boundaries.update((55,130,195,620))
    for _,age in events:
        for start,end in windows:
            low,high=max(0,start-age),min(duration,end-age)
            if high<=low:continue
            boundaries.update((low,high))
            step=1000/(30000/1001) if profile=='overwatch' else 1000/60
            dense.extend(round(low+i*step) for i in range(math.ceil((high-low)/step)))
        boundaries.add(max(0,lifetime_ms(profile)-age))
    selected=set(t for t in boundaries if 0<=t<=duration)
    candidates=sorted(set(dense)-selected)
    available=max(0,capacity+1-len(selected))
    if len(candidates)>available:
        candidates=[candidates[round(i*(len(candidates)-1)/max(1,available-1))] for i in range(available)]
    selected.update(candidates)
    times=sorted(selected)
    if len(times)>capacity+1:
        times=[times[round(i*(len(times)-1)/capacity)] for i in range(capacity+1)]
    return times


def _load(identity, root):
    from .builtin_effects import _read_bounded, _stat
    entry=builtin_media.find_entry('icon',identity,root)
    if entry is None or Path(entry.get('file','')).suffix.lower() not in {'.png','.jpg','.jpeg','.webp','.bmp'}:
        raise ValueError('Native effect requires catalog-owned raw image')
    path=builtin_media.media_path(entry,root)
    encoded=_read_bounded(path,32*1024*1024)
    data=QBuffer();data.setData(encoded);data.open(QIODevice.ReadOnly)
    reader=QImageReader(data);reader.setAutoTransform(True)
    size=reader.size()
    if not size.isValid() or size.width()*size.height()>32*1024*1024:
        raise ValueError('Native source exceeds pixel budget')
    image=reader.read()
    if image.isNull():raise ValueError('Cannot decode native source')
    return image,path,_stat(path),encoded


def _image(painter,image,x,y,size,opacity=1,angle=0,source=None):
    if opacity<=0 or size<=0:return
    source=source or QRectF(image.rect())
    fit=size/max(source.width(),source.height())
    painter.save();painter.setOpacity(_clamp(opacity));painter.translate(x,y);painter.rotate(angle)
    painter.drawImage(QRectF(-source.width()*fit/2,-source.height()*fit/2,source.width()*fit,source.height()*fit),image,source)
    painter.restore()


def _text(painter,text,x,y,scale,color):
    painter.save();painter.setFont(QFont('Segoe UI',max(6,round(scale)),QFont.Bold))
    painter.setPen(QColor(0,0,0,160));painter.drawText(QRectF(x-180,y+1,360,40),Qt.AlignHCenter,text)
    painter.setPen(QColor(color));painter.drawText(QRectF(x-181,y,360,40),Qt.AlignHCenter,text);painter.restore()


def _draw(profile,painter,images,events,elapsed,width,height,extras):
    center_x,center_y=width/2,height/2
    if profile in ('deltaforce','battlefield5','battlefield2042'):
        spacing={'deltaforce':21.48,'battlefield5':23.4,'battlefield2042':31.25}[profile]
        base={'deltaforce':20.48,'battlefield5':22.4,'battlefield2042':30}[profile]
        # Reserve the initial oversize impact plus all seven/ten slots.
        logical_width=max(190,spacing*len(events)+90)
        factor=min(width/logical_width,height/100)
        live=[(identity,age+elapsed) for identity,age in events if age+elapsed<lifetime_ms(profile)]
        for index,(identity,age) in enumerate(live):
            direction=1 if profile=='battlefield2042' else -1
            target=(index-(len(live)-1)/2)*spacing
            # Existing icons shift from their previous centered slots over 300ms.
            shift=0
            if elapsed<300 and len(live)>1 and index<len(live)-1:
                shift=spacing/2*(1-_ease(elapsed/300))
            x=center_x+direction*(target+shift)*factor
            alpha=_ease(age/300)*_clamp((lifetime_ms(profile)-age)/300)
            if profile=='battlefield2042':
                alpha=_clamp((3170-age)/280)
                _image(painter,images[identity],x,center_y,base*factor,alpha)
                if age<=467:
                    _image(painter,images[identity],x+_curve(BF2042_X,age)*factor,center_y,
                           _curve(BF2042_SIZE,age)*factor,_clamp(_curve(BF2042_ALPHA,age))*alpha)
                    glitch=0 if age<183.3333 else 1 if age<250 else 2 if age<266.6667 else 3 if age<316.6667 else 4
                    if age>=166.6667 and age<350 and glitch in extras:
                        painter.save();painter.setClipRect(QRectF(x-19*factor,center_y-15.4*factor,38*factor,30.8*factor))
                        _image(painter,extras[glitch],x,center_y,80.3719*factor,.27058825*alpha);painter.restore()
            else:
                size=base*_mix(4 if profile=='deltaforce' else 5,1,_ease(age/300))*factor
                _image(painter,images[identity],x,center_y,size,alpha)
                if 'headshot' in identity.lower() and 100<=age<=400:
                    progress=(age-100)/300
                    painter.save();painter.setOpacity((1-progress)**2)
                    painter.setPen(QPen(QColor('#ffae4b'),max(.1,3*(1-progress)*factor)))
                    radius=_mix(10,42,_ease(progress))*factor
                    painter.drawEllipse(QPointF(x,center_y),radius,radius);painter.restore()
        return
    identity,initial_age=events[-1];age=elapsed+initial_age;image=images[identity]
    if profile=='apex':
        if age<55:scale=_mix(1,.62,_clamp(age/55))
        elif age<130:scale=_mix(.62,1.2,_clamp((age-55)/75))
        elif age<195:scale=_mix(1.2,1,_clamp((age-130)/65))
        elif age<620:scale=1
        else:scale=_mix(1,.12,_clamp((age-620)/200))
        _image(painter,image,center_x,center_y,min(width,height)*.7*scale,_clamp((820-age)/200))
    elif profile=='modernwarfare2019':
        if age<125:scale=_mix(1.72,.88,_ease(age/125))
        elif age<245:scale=_mix(.88,1.19,_ease((age-125)/120))
        elif age<385:scale=_mix(1.19,.96,_ease((age-245)/140))
        else:scale=_mix(.96,1,_ease((age-385)/135))
        fade=_clamp((940-age)/300);fade=fade*fade*(3-2*fade)
        painter.save();painter.translate(center_x,center_y);painter.scale(scale,scale)
        unit=min(width,height)/210
        painter.setPen(QPen(QColor(244,36,29,round(255*fade)),5.5*unit,Qt.SolidLine,Qt.FlatCap))
        for sx in (-1,1):
            for sy in (-1,1):painter.drawLine(QPointF(sx*31*unit,sy*31*unit),QPointF(sx*65*unit,sy*65*unit))
        painter.restore()
    elif profile=='overwatch':
        cell=math.floor(age*30000/1001/1000)
        if cell>=21:return
        if image.width()>=7*320 and image.height()>=3*320:
            source=QRectF((cell%7)*320,(cell//7)*320,320,320)
        else:source=QRectF(image.rect())
        _image(painter,image,center_x,center_y,min(width,height),source=source)
    elif profile=='dagoujiao':
        scale=_mix(.08,1.18,_ease(age/250)) if age<=250 else _mix(1.18,1,_ease((age-250)/270))
        fade=1-_ease((age-1462)/(2150-1462));scale*=_mix(1,1.05,1-fade)
        shake=max(0,1-age/390);factor=min(width/420,height/420)
        _image(painter,image,center_x+math.sin(age*.12)*9*shake*factor,
               center_y+math.cos(age*.16)*6*shake*factor,min(width,height)*.8*scale,_clamp(age/70)*fade)
    elif profile=='battlefield1':
        fold=_ease(age/220);fade=_clamp(age/200)*_clamp((4700-age)/200)
        panel_width=width*.94*fold;panel_height=min(height*.56,68)
        painter.fillRect(QRectF(center_x-panel_width/2,center_y-panel_height/2,panel_width,panel_height),QColor(28,28,28,round(160*fade)))
        painter.setPen(QPen(QColor(255,255,255,round(80*fade)),1))
        painter.drawRect(QRectF(center_x-panel_width/2,center_y-panel_height/2,panel_width,panel_height))
        reveal=_clamp((age-220)/115)*fade
        _image(painter,image,center_x,center_y,min(width*.24,height*.44),reveal)
    elif profile in ('pubg','battlefield4'):
        # The original styles are text HUDs. Do not enlarge a source icon that
        # the original renderer never draws; only show facts this stream knows.
        fade=_clamp(age/200)*_clamp((lifetime_ms(profile)-age)/(500 if profile=='pubg' else 300))
        painter.save();painter.setOpacity(fade)
        if profile=='pubg':
            _text(painter,'助攻' if 'assist' in identity.lower() else '淘汰',center_x,center_y-12,min(width/12,24),'#ff3500')
            if age<600:
                scan=_clamp(age/400);painter.fillRect(QRectF(center_x-width*.25,center_y-20+scan*30,width*.5,2),QColor(255,255,255,round(180*_clamp((600-age)/200))))
        else:
            text='爆头击杀' if 'headshot' in identity.lower() else '敌人被击杀'
            _text(painter,text,center_x,center_y-12,min(width/14,20),'white')
        painter.restore()


def render_native(document, description, size, root, events=()):
    from .builtin_effects import PreparedEffect, _size
    profile=document.get('animation',{}).get('profile')
    total=lifetime_ms(profile)
    records=_events(document,profile,events)
    if not records:raise ValueError('No live native events')
    width,height=_size(size)
    # Compact prepared frames are scaled by the caller; retain dense motion
    # rather than retaining 90 full 512x512 images for a tiny HUD marker.
    ratio=min(1,384/max(width,height));width=max(1,round(width*ratio));height=max(1,round(height*ratio))
    images,dependencies,extras={},{},{}
    digest=hashlib.sha256(description+json.dumps(records).encode()+str((width,height)).encode())
    decoded=encoded_size=0
    def load(identity):
        nonlocal decoded,encoded_size
        if identity in images:return images[identity]
        image,path,stamp,encoded=_load(identity,root)
        decoded+=image.sizeInBytes();encoded_size+=len(encoded)
        if decoded>96*1024*1024 or encoded_size>48*1024*1024:raise ValueError('Native source budget exceeded')
        images[identity]=image;dependencies[path]=stamp;digest.update(str(path).encode());digest.update(encoded)
        return image
    for identity,_ in records:load(identity)
    if profile=='battlefield2042':
        for index in range(5):
            identity=f'icon:battlefield2042__killconfirm__textures__Glitch{index}.png'
            if builtin_media.find_entry('icon',identity,root):extras[index]=load(identity)
    duration=max(total-age for _,age in records)
    capacity=min(90,max(2,(24*1024*1024)//(width*height*4)))
    times=_schedule(profile,records,duration,capacity)
    frames=[];delays=[]
    for start,end in zip(times,times[1:]):
        if end<=start:continue
        frame=QImage(width,height,QImage.Format_ARGB32_Premultiplied);frame.fill(Qt.transparent)
        painter=QPainter(frame);painter.setRenderHint(QPainter.SmoothPixmapTransform);painter.setRenderHint(QPainter.Antialiasing)
        try:_draw(profile,painter,images,records,start,width,height,extras)
        finally:painter.end()
        if frames and frames[-1]==frame:delays[-1]+=end-start
        else:frames.append(frame);delays.append(end-start)
    sources=list(dependencies.items())
    return PreparedEffect(digest.hexdigest(),tuple(frames),duration,sources[0][0],sources[0][1],
                          tuple(sources[1:]),tuple(delays))
