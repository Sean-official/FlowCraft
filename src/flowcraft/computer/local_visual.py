"""Locally observed text on an explicitly registered, self-drawn application surface."""
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
import json
import unicodedata
from typing import Annotated

from PIL import Image, ImageChops
from pydantic import Field, StrictBool, StrictStr, model_validator

from flowcraft.artifacts.document_vision import document_vision
from flowcraft.computer.protocol import Control, PreparedAction, VerificationEvidence
from flowcraft.computer.session import ObservationChanged
from flowcraft.computer.visual_templates import VisualTemplate, locate_template
from flowcraft.execution.file_policy import Denied, Unsupported
from flowcraft.models.schema import FrozenModel
from flowcraft.records import json_digest


Caption = Annotated[StrictStr, Field(min_length=1, max_length=96)]


def normalize(text):
    return ' '.join(unicodedata.normalize('NFKC', text).casefold().split()).rstrip('.').strip()


class VisualClick(FrozenModel):
    label: Caption
    aliases: tuple[Caption, ...] = Field(default=(), max_length=6)
    near: Caption | None = None
    reveals: tuple[Caption, ...] = Field(default=(), max_length=8)
    produces_artifact: StrictBool = False

    @model_validator(mode='after')
    def check_transition(self):
        if not normalize(self.label) or not (self.reveals or self.produces_artifact):
            raise ValueError('A visual action needs a target and a verifiable outcome')
        if any(not normalize(label) or normalize(label) == normalize(self.label) for label in self.reveals):
            raise ValueError('Expected new visible text must identify another landmark')
        return self


class LocalVisualTask(FrozenModel):
    language: Annotated[StrictStr, Field(pattern=r'^[a-z]{3}(?:\+[a-z]{3}){0,2}$')] = 'eng'
    clicks: tuple[VisualClick, ...] = Field(default=(), max_length=32)
    observe: tuple[Caption, ...] = Field(default=(), max_length=32)
    templates: tuple[VisualTemplate, ...] = Field(default=(), max_length=8)

    @model_validator(mode='after')
    def check_targets(self):
        names = [normalize(rule.label) for rule in self.clicks]
        icons = [normalize(spec.label) for spec in self.templates]
        if len(set(icons)) != len(icons) or any(not s for s in icons):
            raise ValueError('Name each visual template distinctly')
        if len(names) != len(set(names)) or not (self.clicks or self.observe or self.templates) or any(not normalize(s) for s in self.observe):
            raise ValueError('Register distinct visual actions or observation landmarks')
        return self


def _locations(words, labels):
    """Match visible phrases across nearby OCR words on one line, preserving ambiguity."""
    lines = defaultdict(list)
    for word in words:
        if normalize(word['text']):
            lines[tuple(word['line'])].append(word)
    result = {label: [] for label in labels}
    longest = max(map(len, result), default=0)
    for line in lines.values():
        line.sort(key=lambda word: word['box'][0])
        for i, word in enumerate(line):
            left, top, w, h = word['box']
            right, bottom = left+w, top+h
            phrase = ''
            confidence = 100
            for item in line[i:]:
                x, y, width, height = item['box']
                if x-right > 1.8*max(height, h):
                    break
                phrase = (phrase + ' ' + item['text']).strip()
                name = normalize(phrase)
                if len(name) > longest:
                    break
                top, right, bottom = min(top,y), max(right,x+width), max(bottom,y+height)
                confidence = min(confidence,item['confidence'])
                if name in result:
                    result[name].append(((left,top,right-left,bottom-top),confidence))
    return result


def _appeared_in_window(before, after, control):
    if before.binding.get('hwnd') != after.binding.get('hwnd'):
        # The backend already attested both windows and the new task dialog.
        return before.scope != after.scope
    if (before.width,before.height,before.dpi) != (after.width,after.height,after.dpi):
        return False
    x,y,w,h = control.bounds
    box = (x,y,x+w,y+h)
    with Image.open(BytesIO(before.png),formats=('PNG',)) as old, Image.open(BytesIO(after.png),formats=('PNG',)) as new:
        difference = ImageChops.difference(old.crop(box).convert('RGB'),new.crop(box).convert('RGB'))
        # Require changed strokes inside the newly recognized landmark, even if unrelated
        # regions differ or a later OCR pass splits identical pixels into different words.
        channels = difference.split()
        magnitudes = ImageChops.lighter(ImageChops.lighter(channels[0],channels[1]),channels[2])
        return sum(magnitudes.histogram()[16:]) >= 4


class LocalVisualReader:
    def __init__(self, grant, directory):
        self.grant = grant
        self.directory = directory
        self.rules = {normalize(rule.label):rule for rule in grant.clicks}
        self.templates = {normalize(t.label):t.decode() for t in grant.templates}
        labels = [*grant.observe, *(t.label for t in grant.templates), *(s for rule in grant.clicks for s in (rule.label, *rule.reveals))]
        self.labels = {normalize(label):label for label in labels}
        alternatives = [s for rule in grant.clicks for s in (*rule.aliases,rule.near) if s]
        self.search_labels = { *self.labels, *(normalize(label) for label in alternatives) }
        self.last_sha = None
        self.last_locations = None

    def read(self, png, check):
        identity = sha256(png).digest()
        if identity != self.last_sha:
            text_labels = self.search_labels - self.templates.keys()
            locations = {}
            if text_labels:
                raw = document_vision('ocr.read', png, {'language':self.grant.language}, directory=self.directory,
                                      limit=4*1024*1024, check=check, sparse_text=True)
                locations = _locations(json.loads(raw)['words'],text_labels)
            with Image.open(BytesIO(png),formats=('PNG',)) as image:
                for name,template in self.templates.items():
                    check()
                    locations[name] = locate_template(image,template)
            self.last_locations = locations
            self.last_sha = identity
        return self.last_locations

    def controls(self, png, scope, check):
        positions = self.read(png,check)
        controls = []
        with Image.open(BytesIO(png),formats=('PNG',)) as image:
            for label in self.labels:
                rule = self.rules.get(label)
                hits = positions[label]
                if rule:
                    hits = list(dict.fromkeys(hit for alias in (rule.label,*rule.aliases) for hit in positions[normalize(alias)]))
                    if rule.near:
                        anchors = [box for box,confidence in positions[normalize(rule.near)] if confidence >= 60]
                        hits = [(b,c) for b,c in hits if any(
                            abs(b[0]+b[2]/2-ax-aw/2) <= 12*max(b[3],ah)
                            and abs(b[1]+b[3]/2-ay-ah/2) <= 2*max(b[3],ah) for ax,ay,aw,ah in anchors)]
                if len(hits) != 1 or hits[0][1] < 60:
                    continue
                (x,y,w,h), _ = hits[0]
                box = (x,y,w,h)
                pixels = image.crop((max(x-2,0),max(y-2,0),min(x+w+2,image.width),min(y+h+2,image.height)))
                cid = 'ocr_' + json_digest([scope,label])[:40]
                signature = json_digest([cid,box,sha256(pixels.tobytes()).hexdigest()])
                role = 'visual_image' if label in self.templates else 'visual_text'
                controls.append(Control(cid,role,self.labels[label],box,
                                        capabilities=('click',) if label in self.rules else (),signature=signature))
        return tuple(controls)

    def prepare(self, action, capture, backend):
        """Revalidate the image target at dispatch and require a declared positive result."""
        original = next((c for c in capture.controls if c.id == action.target),None)
        rule = self.rules.get(normalize(original.label)) if original else None
        if action.action != 'click' or rule is None:
            raise Unsupported('Local visual input needs a registered visible click target')
        expected = {normalize(label) for label in rule.reveals}
        before = {normalize(item.label) for item in capture.controls}
        new_landmarks = expected - before
        if not new_landmarks and not rule.produces_artifact:
            raise Unsupported('This action would have no distinguishable visual postcondition')
        context = backend._context()
        def same_window(frame, active):
            return (asdict(active.binding) == frame.binding and active.scope == frame.scope
                    and tuple(active.native.geometry()) == frame.geometry and active.native.dpi() == frame.dpi)
        if not same_window(capture,context):
            raise Denied('Visual target belongs to a stale window')
        x,y,w,h = original.bounds
        point = x+w//2,y+h//2
        hwnd, client = context.native.hit(*point)
        context.native.check(hwnd)
        def current_target():
            active = backend._context()
            if not same_window(capture,active):
                raise ObservationChanged('Visual target window changed')
            fresh = backend.capture()
            matching = [item for item in fresh.controls if item.id == original.id and item.signature == original.signature]
            if not same_window(capture,active) or fresh.binding != capture.binding or len(matching) != 1:
                raise ObservationChanged('Visual target changed before the click')
            now = active.native.hit(*point)
            if now != (hwnd,client):
                raise ObservationChanged('Visual target hit route changed')
            active.native.check(hwnd)
            return active
        current_target()
        def perform():
            active = current_target()
            active.native.click(hwnd,client,'messages')
        def verify(after):
            if not backend._after(capture,after) or after.private.get('local_visual_reader') is not self:
                return False
            if any(normalize(item.label) in new_landmarks and _appeared_in_window(capture,after,item)
                   for item in after.controls):
                return VerificationEvidence.VISUAL_LANDMARK
            if rule.produces_artifact and context.click_verifier and context.click_verifier(capture,original,after):
                return VerificationEvidence.HOST_PREDICATE
            return False
        return PreparedAction('local_visual_click','unknown',original,perform,verify,
                              {'method':'owned_window_ocr','target_id':original.id,'window_point':list(point)})
