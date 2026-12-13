"""Frame-bound, private-window input and local visual postconditions without a control tree."""
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
import math
import time
from typing import Annotated

from PIL import Image, ImageChops, ImageDraw
from pydantic import Field, model_validator

from flowcraft.computer.protocol import PreparedAction, PIXEL_RECEIVER_CLASSES, SCREENSHOT_KEYS, VerificationEvidence
from flowcraft.computer.shell_dialog import save_dialog_controls
from flowcraft.computer.session import ObservationChanged
from flowcraft.computer.visual_templates import VisualTemplate, locate_template
from flowcraft.computer.window_messages import PixelClickDispatch
from flowcraft.execution.file_policy import Denied, Unsupported
from flowcraft.models.schema import FrozenModel
from flowcraft.records import json_digest


Byte = Annotated[int, Field(ge=0, le=255)]
Coordinate = Annotated[int, Field(ge=0, le=8192)]


class RegionColor(FrozenModel):
    """An application/task-supplied positive color state in a physical window region."""
    bounds: tuple[Coordinate, Coordinate, Coordinate, Coordinate]
    rgb: tuple[Byte, Byte, Byte]
    tolerance: int = Field(default=18, ge=0, le=64)
    minimum_fraction: float = Field(default=.55, ge=.10, le=1)

    @model_validator(mode='after')
    def check_extent(self):
        if min(self.bounds[2:]) < 3:
            raise ValueError('A visual color region requires a measurable area')
        return self

    def coverage(self, image):
        x,y,w,h = self.bounds
        if x+w>image.width or y+h>image.height:
            return None
        patch = image.crop((x,y,x+w,y+h))
        difference = _magnitude(patch, Image.new('RGB',patch.size,self.rgb))
        return sum(difference.histogram()[:self.tolerance+1])/(w*h)


class ScreenshotProof(FrozenModel):
    landmarks: tuple[VisualTemplate,...] = Field(default=(),max_length=8)
    regions: tuple[RegionColor,...] = Field(default=(),max_length=8)


def _pixels(png):
    with Image.open(BytesIO(png),formats=('PNG',)) as image:
        return image.convert('RGB')


def _magnitude(first, second):
    red,green,blue = ImageChops.difference(first,second).split()
    return ImageChops.lighter(ImageChops.lighter(red,green),blue)


def _intersection(first, second):
    l,t = max(first[0],second[0]),max(first[1],second[1])
    r,b = min(first[2],second[2]),min(first[3],second[3])
    return (l,t,r,b) if l<r and t<b else None


def _region(action, capture):
    x,y = action.x,action.y
    if not (0<=x<capture.width and 0<=y<capture.height):
        raise Denied('Selected pixel is outside the verified frame')
    frame = (0,0,capture.width,capture.height)
    # Generic navigation evidence must be local to the pointer. A remote status
    # region is meaningful only with a registered positive landmark or color.
    radius = max(48,min(160,round(88*(capture.dpi or 96)/96)))
    near = _intersection(frame,(x-radius,y-radius,x+radius+1,y+radius+1))
    if action.effect_region is None:
        return near
    left,top,w,h = action.effect_region
    box = (left,top,left+w,top+h)
    if _intersection(frame,box)!=box or not (nearby:=_intersection(near,box)):
        raise Denied('Visual effect region is outside the owned frame or its click neighborhood')
    return nearby


def _stable_transition(original, previous, current, box, point, dpi):
    # Use recurring changed pixels that actually settled across two independent
    # after-captures. Animations and changes confined to the pointer do not qualify.
    initial, prior, latest = (image.crop(box) for image in (original,previous,current))
    first = _magnitude(initial,prior).point(lambda v: 255 if v>=28 else 0)
    again = _magnitude(initial,latest).point(lambda v: 255 if v>=28 else 0)
    stable = _magnitude(prior,latest).point(lambda v: 255 if v<=12 else 0)
    mask = ImageChops.darker(ImageChops.darker(first,again),stable)
    radius = max(12, min(26, round(16*(dpi or 96)/96)))
    x,y = point[0]-box[0],point[1]-box[1]
    ImageDraw.Draw(mask).rectangle((x-radius,y-radius,x+radius,y+radius),fill=0)
    extent = mask.getbbox()
    threshold = max(72,min(280,math.ceil(mask.width*mask.height*.025)))
    return bool(extent and min(extent[2]-extent[0],extent[3]-extent[1])>=7
                and mask.histogram()[255]>=threshold)


class ScreenshotAccess:
    """Created once by a registered host for this task, never from a frame or model reply."""
    def __init__(self, proof: ScreenshotProof | None = None, *, keys=()):
        if not isinstance(keys,(tuple,list)) or len(keys)!=len(set(keys)) or set(keys)-SCREENSHOT_KEYS:
            raise ValueError('Unsupported or repeated screenshot shortcut')
        self.keys = tuple(keys)
        self.proof = proof or ScreenshotProof()
        self.templates = tuple(item.decode() for item in self.proof.landmarks)
        self.proof_digest = json_digest(self.proof.model_dump(mode='json'))

    def _window(self, backend, before):
        active=backend._context()
        active.check()
        if (active.screenshot_access is not self or asdict(active.binding)!=before.binding
                or active.scope!=before.scope or tuple(active.native.geometry())!=before.geometry
                or active.native.dpi()!=before.dpi or active.native.private_shell_namespace()):
            raise ObservationChanged('Screenshot surface or geometry changed')
        active.native.check()
        return active

    def _prepare_key(self, action, before, backend):
        if action.key not in self.keys or action.target is not None:
            raise Denied('The screenshot window has no grant for this shortcut')
        context=self._window(backend,before)
        receiver=context.native.screenshot_focus()
        def perform():
            active=self._window(backend,before)
            if active.native.screenshot_focus()!=receiver:
                raise ObservationChanged('Private keyboard receiver changed before dispatch')
            active.native.screenshot_key(receiver,action.key)
        def verify(after):
            if not backend._after(before,after) or after.private.get('screenshot_access') is not self:
                return False
            if after.binding==before.binding and after.scope==before.scope:
                if context.click_verifier and context.click_verifier(before,None,after) is True:
                    return VerificationEvidence.HOST_PREDICATE
                return False
            active=backend._context()
            if (asdict(active.binding)==after.binding and active.scope==after.scope
                    and before.binding['hwnd'] in active.native.popup_owners() and save_dialog_controls(after)):
                return VerificationEvidence.SAVE_DIALOG
            return False
        return PreparedAction('screenshot_key','unknown',None,perform,verify,{
            'method':'owned_focused_window_key','key':action.key,'receiver':receiver})

    def prepare(self, action, before, backend):
        if action.action=='press_key':
            return self._prepare_key(action,before,backend)
        if action.action!='click' or action.target is not None or action.x is None or action.y is None:
            raise Unsupported('This screenshot surface accepts a frame-bound point click')
        point = (action.x,action.y)
        region = _region(action,before)
        context = self._window(backend,before)
        receiver = context.native.screenshot_hit(*point)
        hwnd,client = receiver
        mouse_button = action.mouse_button or 'left'
        context.native.check(hwnd)
        dispatch = None
        if callable(getattr(context.native,'post_pixel_click',None)):
            dispatch = PixelClickDispatch(mouse_button,point,client,
                'root' if hwnd==context.binding.hwnd else 'child','unavailable')
        popup_owners = context.native.popup_owners()
        original = _pixels(before.png)
        sample = _intersection((0,0,before.width,before.height),
                               (point[0]-24,point[1]-24,point[0]+25,point[1]+25))
        anchor = sha256(original.crop(sample).tobytes()).hexdigest()
        def rebind():
            fresh = backend.capture()
            active = self._window(backend,before)
            if (fresh.private.get('screenshot_access') is not self or not fresh.private.get('screenshot_only')
                    or fresh.binding!=before.binding or fresh.scope!=before.scope or fresh.dpi!=before.dpi
                    or fresh.geometry!=before.geometry or sha256(_pixels(fresh.png).crop(sample).tobytes()).hexdigest()!=anchor
                    or active.native.screenshot_hit(*point)!=receiver):
                raise ObservationChanged('Screenshot target or receiver changed before input')
            active.native.check(hwnd)
            return active
        def perform():
            active = rebind()
            if dispatch is None:
                active.native.click(hwnd,client,'pixel_right' if mouse_button=='right' else 'pixel_left')
            else:
                try:
                    family = active.native.pixel_receiver_class(hwnd)
                except Exception:
                    # This read describes the freshly rebound receiver. Audit
                    # failures do not affect the native ownership checks or input.
                    family = 'unavailable'
                if type(family) is str and family in PIXEL_RECEIVER_CLASSES:
                    dispatch.receiver_class = family
                active.native.post_pixel_click(hwnd,client,mouse_button,dispatch)

        # A crowded search is indeterminate, distinct from an observed absence.
        crowded = object()
        new_templates = [t for t in self.templates if locate_template(original,t,crowded=crowded)==[]]
        color_checks = [r for r in self.proof.regions if (frac:=r.coverage(original)) is not None
                        and frac <= r.minimum_fraction-.10]
        previous = None
        previous_capture = None
        previous_at = 0.
        def verify(after):
            nonlocal previous,previous_capture,previous_at
            if not backend._after(before,after) or after.private.get('screenshot_access') is not self:
                return False
            if after.binding!=before.binding or after.scope!=before.scope:
                active = backend._context()
                if asdict(active.binding)!=after.binding or active.scope!=after.scope:
                    return False
                if (before.binding['hwnd'] in active.native.popup_owners()
                        and (after.private.get('private_shell_namespace') or active.native.is_system_menu())):
                    return VerificationEvidence.OWNED_SCOPE_CHANGED
                if (after.binding['hwnd'] in popup_owners and context.click_verifier
                        and context.click_verifier(before,None,after) is True):
                    return VerificationEvidence.HOST_PREDICATE
                return False
            if (not after.private.get('screenshot_only') or after.dpi!=before.dpi or after.geometry!=before.geometry):
                return False
            if context.click_verifier and context.click_verifier(before,None,after) is True:
                return VerificationEvidence.HOST_PREDICATE
            now = time.monotonic()
            if previous is not None and (previous_capture is after or now-previous_at<.12):
                return False
            current = _pixels(after.png)
            prior = previous
            previous,previous_capture,previous_at = current,after,now
            if prior is None:
                return False
            for template in new_templates:
                hit = locate_template(current,template,crowded=crowded)
                if hit is not crowded and len(hit)==1 and locate_template(prior,template,crowded=crowded)==hit:
                    return VerificationEvidence.VISUAL_LANDMARK
            if any(min(rule.coverage(prior),rule.coverage(current))>=rule.minimum_fraction for rule in color_checks):
                return VerificationEvidence.VISUAL_REGION
            if (self.templates or self.proof.regions) and action.effect_region is None:
                return False
            if _stable_transition(original,prior,current,region,point,before.dpi):
                return VerificationEvidence.VISUAL_REGION
            return False
        return PreparedAction('screenshot_click','unknown',None,perform,verify,{
            'method':'owned_window_pixel_click','mouse_button':mouse_button,'point':list(point),'client':list(client),
            'receiver':hwnd,'pixel_anchor':anchor,'effect_region':list(region),'proof':self.proof_digest},
            dispatch_receipt=dispatch.snapshot if dispatch is not None else None)
