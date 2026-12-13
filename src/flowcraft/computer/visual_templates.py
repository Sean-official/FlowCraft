"""Locate small, declared UI landmarks in local window pixels without guessing a coordinate."""
import base64
from io import BytesIO
from typing import Annotated

from PIL import Image, ImageChops, UnidentifiedImageError
from pydantic import Field, StrictStr, model_validator

from flowcraft.models.schema import FrozenModel


class VisualTemplate(FrozenModel):
    label: Annotated[StrictStr,Field(min_length=1,max_length=96)]
    png_base64: Annotated[StrictStr,Field(min_length=32,max_length=16384)]

    def decode(self):
        raw = base64.b64decode(self.png_base64,validate=True)
        try:
            with Image.open(BytesIO(raw),formats=('PNG',)) as source:
                if not (8 <= source.width <= 96 and 8 <= source.height <= 96 and source.n_frames == 1):
                    raise ValueError('A visual template must be a small, single-frame UI landmark')
                rgba = source.convert('RGBA')
                if rgba.getchannel('A').getextrema() != (255,255):
                    raise ValueError('A visual template must be a crop of opaque observed pixels')
                image = rgba.convert('RGB')
                if max(hi-lo for lo,hi in image.getextrema()) < 40:
                    raise ValueError('A flat swatch cannot identify a UI landmark')
                return image
        except (UnidentifiedImageError,OSError,Image.DecompressionBombError) as error:
            raise ValueError('Invalid local visual PNG template') from error

    @model_validator(mode='after')
    def validate_pixels(self):
        self.decode()
        return self


def _probes(template):
    # Color contrast eliminates uniform backgrounds before comparing complete patches.
    pixels=template.load()
    points=[(x,y) for y in range(template.height) for x in range(template.width)]
    center=(template.width//2,template.height//2)
    selected=[center]
    for _ in range(3):
        def separation(point):
            return min(sum((a-b)**2 for a,b in zip(pixels[point],pixels[other]))+
                       (point[0]-other[0])**2+(point[1]-other[1])**2 for other in selected)
        selected.append(max(points,key=separation))
    return [(x,y,pixels[x,y]) for x,y in selected]


def locate_template(image,template,*,crowded=None):
    """Return every plausible match. A crowded candidate field stays unresolved."""
    width,height=template.size
    area=(image.width-width+1,image.height-height+1)
    if min(area)<=0:
        return []
    channels=image.convert('RGB').split()
    candidates=Image.new('L',area,255)
    for x,y,color in _probes(template):
        for channel,c in zip(channels,color):
            region=channel.crop((x,y,x+area[0],y+area[1])).point([255 if abs(v-c)<=9 else 0 for v in range(256)])
            candidates=ImageChops.multiply(candidates,region)
    binary=candidates.tobytes()
    offsets=[]
    start=0
    while (index:=binary.find(b'\xff',start))>=0:
        offsets.append(index)
        if len(offsets)>256:
            return [] if crowded is None else crowded
        start=index+1
    boxes=[]
    for offset in offsets:
        x,y=offset%area[0],offset//area[0]
        patch=image.crop((x,y,x+width,y+height)).convert('RGB')
        diff=ImageChops.difference(patch,template)
        channels=diff.split()
        worst=ImageChops.lighter(ImageChops.lighter(channels[0],channels[1]),channels[2])
        if sum(worst.histogram()[10:]) <= width*height*.015:
            boxes.append(((x,y,width,height),100))
    return boxes
