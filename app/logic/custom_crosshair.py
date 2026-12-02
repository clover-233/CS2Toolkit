"""Fixed crosshair selection; coordinates are Qt logical pixels from center."""
from pathlib import Path
from PySide6.QtGui import QImageReader

EXTENSIONS={'.png','.webp','.jpg','.jpeg','.bmp'}

def number(value,default,low,high):
    try:return max(low,min(high,int(value)))
    except (ValueError,TypeError,OverflowError):return default

def crosshair_geometry(width,height,visual):
    size=number(visual.get('crosshair_size'),64,4,512)
    w,h=min(max(1,width),size),min(max(1,height),size)
    x=round((width-w)/2)+number(visual.get('crosshair_x'),0,-8192,8192)
    y=round((height-h)/2)+number(visual.get('crosshair_y'),0,-8192,8192)
    return max(0,min(width-w,x)),max(0,min(height-h,y)),w,h

def load_crosshair(path):
    source=Path(path)
    if source.suffix.lower() not in EXTENSIONS or source.stat().st_size>32*1024*1024:
        raise ValueError('请选择不超过 32 MB 的 PNG、WebP、JPG 或 BMP 图片。')
    reader=QImageReader(str(source));reader.setAutoTransform(True)
    size=reader.size()
    if not size.isValid() or size.width()*size.height()>16*1024*1024:
        raise ValueError('图片无法读取或尺寸过大。')
    image=reader.read()
    if image.isNull():raise ValueError('图片解码失败。')
    return image
