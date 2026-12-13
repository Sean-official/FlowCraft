"""Local independent comparison of observed document-window pixels with a registered decoded frame."""

import base64
import binascii
from contextlib import closing
from functools import cached_property
from hashlib import sha256
from io import BytesIO
import json
import sqlite3
from typing import Annotated

from PIL import Image, ImageChops, ImageStat, UnidentifiedImageError
from pydantic import Field, StrictStr, model_validator

from flowcraft.artifacts.preview_frames import MAX_BYTES, _png
from flowcraft.computer.protocol import canonical_uuid
from flowcraft.computer.session import safe
from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.models.schema import FrozenModel
from flowcraft.records import json_digest


Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
SourceDimension = Annotated[int, Field(ge=1, le=2**31 - 1, strict=True)]


class VideoFrameCheck(FrozenModel):
    """Operator-registered sampling point and relative document-window viewport."""

    at_ms: Annotated[int, Field(ge=0, le=9_999_999_999, strict=True)]
    viewport: tuple[Fraction, Fraction, Fraction, Fraction] = (0.0, 0.0, 1.0, 1.0)
    tolerance: Annotated[int, Field(ge=0, le=32, strict=True)] = 8

    @model_validator(mode='after')
    def check_viewport(self):
        l, t, r, b = self.viewport
        if l >= r or t >= b:
            raise ValueError('The video viewport must have positive extent')
        return self

    @cached_property
    def digest(self):
        return json_digest(self.model_dump(mode='json'))

    def decode(self, raw, *, directory, limit, check):
        from flowcraft.execution.media_backends import extract_frame

        try:
            png = extract_frame(raw, self.at_ms, directory=directory, limit=limit, check=check)
            with Image.open(BytesIO(png), formats=('PNG',)) as source:
                if not _opaque(source):
                    return None
                source_size = source.size
                image = source.convert('RGB')
                # Use the same area grid as the final pass on the observed pixels.
                # Pillow's default preliminary integer reduction uses a different pixel grid.
                image.thumbnail((64, 64), Image.Resampling.BOX, reducing_gap=None)
            buffer = BytesIO()
            image.save(buffer, format='PNG')
            return DecodedVideoReference(
                check=self,
                source_sha256=sha256(raw).hexdigest(),
                png_base64=base64.b64encode(buffer.getvalue()).decode('ascii'),
                source_size_v1=source_size,
            )
        except (Conflict, Denied, Unsupported, OSError, ValueError):
            return None


def _similar(observed, expected, tolerance):
    r, g, b = ImageChops.difference(observed, expected).split()
    histogram = ImageChops.lighter(r, ImageChops.lighter(g, b)).histogram()
    pixels = observed.width * observed.height
    return (
        sum(histogram[tolerance + 1 :]) <= pixels * 0.03
        and sum(level * n for level, n in enumerate(histogram)) <= pixels * tolerance
    )


def _opaque(image):
    if 'A' not in image.getbands() and 'transparency' not in image.info:
        return True
    return image.convert('RGBA').getchannel('A').getextrema() == (255, 255)


class DecodedVideoReference(FrozenModel):
    """Private parent receipt material produced by independently decoding the actual bound bytes."""

    check: VideoFrameCheck
    source_sha256: Annotated[StrictStr, Field(pattern=r'^[0-9a-f]{64}$')]
    png_base64: Annotated[StrictStr, Field(min_length=32, max_length=48000)]
    # Records created before source-size sampling omit this field.
    source_size_v1: tuple[SourceDimension, SourceDimension] | None = None

    @cached_property
    def _image(self):
        try:
            with Image.open(
                BytesIO(base64.b64decode(self.png_base64, validate=True)), formats=('PNG',)
            ) as image:
                if (
                    image.n_frames != 1
                    or not (8 <= image.width <= 128 and 8 <= image.height <= 128)
                    or not _opaque(image)
                ):
                    raise ValueError('Expected a small opaque single-frame decoded reference')
                return image.convert('RGB')
        except (binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
            raise ValueError('Invalid decoded reference PNG') from error

    @model_validator(mode='after')
    def usable_reference(self):
        # A uniform fill may be renderer backing. It cannot independently identify a video frame.
        solid = Image.new('RGB', self._image.size, tuple(ImageStat.Stat(self._image).median))
        if _similar(solid, self._image, self.check.tolerance):
            raise ValueError('Decoded reference must distinguish image content at the chosen tolerance')
        return self

    @cached_property
    def digest(self):
        return json_digest(self.model_dump(mode='json', exclude_none=True))

    def matches(self, png):
        with Image.open(BytesIO(png), formats=('PNG',)) as image:
            l, t, r, b = (
                round(n * f)
                for n, f in zip((image.width, image.height, image.width, image.height), self.check.viewport)
            )
            if r - l < self._image.width or b - t < self._image.height or image.n_frames != 1:
                return False
            region = image.crop((l, t, r, b))
            if not _opaque(region):
                return False
            observed = region.convert('RGB')
            # An unscaled reference already uses the source pixel grid.
            if self.source_size_v1 is not None and self.source_size_v1 != self._image.size:
                width, height = observed.size
                source_width, source_height = self.source_size_v1
                # A single enlargement can round each axis by up to half a physical pixel.
                if (
                    width > source_width
                    and height > source_height
                    and 2 * abs(width * source_height - height * source_width) <= source_width + source_height
                ):
                    observed = observed.resize(self.source_size_v1, Image.Resampling.BILINEAR)
            observed = observed.resize(self._image.size, Image.Resampling.BOX)
        return _similar(observed, self._image, self.check.tolerance)


def _record(path, limit=1_048_576):
    with safe(path).open('rb') as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError('Observation record exceeds its bound')
    return json.loads(raw)


def _observed_png(session, sid, frame, owner, seen):
    manifest = _record(session / 'frames' / (frame + '.json'))
    if (
        manifest['session_id'] != sid
        or manifest['frame_id'] != frame
        or manifest['binding_digest'] != owner
        or manifest['sha256'] in seen
    ):
        return None
    with safe(session / 'frames' / (frame + '.png')).open('rb') as stream:
        png = stream.read(MAX_BYTES + 1)
    if _png(png) != (manifest['width'], manifest['height']) or sha256(png).hexdigest() != manifest['sha256']:
        return None
    return png, manifest['sha256']


def match_recorded_video(child, source_sha, reference, check, *, receipt=None):
    """Return only a digest-bound witness from the original child's actual observation ledger."""
    if reference is None or reference.source_sha256 != source_sha:
        return None
    try:
        binding = _record(child / 'application-window.json')
        if binding['document']['sha256'] != source_sha or binding.get('evidence') not in (
            'staged_input_caption',
            'staged_input_text',
            'staged_input_mdi_caption',
        ):
            return None
        owner = json_digest({key: binding[key] for key in ('hwnd', 'pid', 'created', 'desktop')})
        session = safe(child.parent.parent / 'sessions' / canonical_uuid(child.name))
        session_record = _record(session / 'session.json')
        handoff = _record(child / 'request.json')['artifact_handoff']
        if (
            handoff['child_run_id'] != child.name
            or handoff['source_sha256'] != source_sha
            or handoff['resource_key'] != session_record['resource_key']
        ):
            return None
        sid = canonical_uuid(session_record['session_id'])
        query = "SELECT json_extract(record,'$.frame_id') FROM events WHERE kind='observed'"
        params = ()
        if receipt is not None:
            query += " AND json_extract(record,'$.frame_id')=?"
            params = (canonical_uuid(receipt['frame_id']),)
        seen = set()
        with closing(
            sqlite3.connect(safe(session / 'computer.sqlite3').as_uri() + '?mode=ro', uri=True)
        ) as db:
            for (frame_id,) in db.execute(query + ' ORDER BY id DESC', params):
                check()
                try:
                    frame = canonical_uuid(frame_id)
                    observed = _observed_png(session, sid, frame, owner, seen)
                    if observed is None:
                        continue
                    png, image_sha = observed
                    seen.add(image_sha)
                    proof = {
                        'method': 'decoded_frame_reference',
                        'frame_id': frame,
                        'frame_sha256': image_sha,
                        'source_sha256': source_sha,
                        'reference_sha256': reference.digest,
                        'at_ms': reference.check.at_ms,
                    }
                    if (receipt is None or receipt == proof) and reference.matches(png):
                        return proof
                except (OSError, ValueError, KeyError, TypeError, Image.DecompressionBombError):
                    continue
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, Image.DecompressionBombError):
        return None
    return None
