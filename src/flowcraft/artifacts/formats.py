"""Bounded artifact format recognition and validation."""
from io import BytesIO
import json
from pathlib import Path
import re
from typing import Literal
import zipfile
import xml.etree.ElementTree as ET

from flowcraft.artifacts.content import OutputFormatError, decode_text
from flowcraft.artifacts.office_package import open_office_package
from flowcraft.artifacts.tables import read_table


ContentKind = Literal['text', 'table', 'image', 'json', 'file']

OUTPUT_FORMATS = {

    'text': frozenset({'txt', 'md'}), 'table': frozenset({'csv', 'xlsx'}),

    'image': frozenset({'png', 'jpeg', 'webp', 'gif', 'bmp'}), 'json': frozenset({'json'}),

}

FILE_FORMATS = frozenset({'pdf', 'zip', 'docx', 'pptx', 'bin'}).union(*OUTPUT_FORMATS.values())
IMAGE_FORMATS = OUTPUT_FORMATS['image']
MAX_IMAGE_PIXELS = 16_000_000


def _json(raw):
    value = json.loads(decode_text(raw))
    json.dumps(value, allow_nan=False)
    return value


def image_metadata(raw, *, allow_animated=True):
    from PIL import Image

    try:
        with Image.open(BytesIO(raw)) as image:
            format = (image.format or '').lower()
            width, height = image.size
            if format not in IMAGE_FORMATS or width * height > MAX_IMAGE_PIXELS:
                raise OutputFormatError('The image format or dimensions are unsupported')
            image.verify()
        with Image.open(BytesIO(raw)) as image:
            frame_count = getattr(image, 'n_frames', 1)
            if not allow_animated and frame_count != 1:
                raise OutputFormatError('The image must have a single frame')
            if frame_count * image.width * image.height > MAX_IMAGE_PIXELS or frame_count > 64:
                raise OutputFormatError('The decoded image exceeds its frame or pixel limit')
            for index in range(frame_count):
                image.seek(index)
                image.load()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as error:
        if isinstance(error, OutputFormatError):
            raise
        raise OutputFormatError('The file is not a readable image') from None
    return format, width, height


def image_format(raw):
    return image_metadata(raw)[0]


def format_from_path(path):
    suffix = Path(path).suffix.lower().removeprefix('.')
    suffix = 'jpeg' if suffix == 'jpg' else suffix
    return suffix if suffix in FILE_FORMATS else None


def infer_file_format(raw):
    if raw.startswith((b'\x89PNG', b'\xff\xd8', b'GIF87a', b'GIF89a', b'BM')) or raw[8:12] == b'WEBP':
        return image_format(raw)
    if raw.startswith(b'%PDF-'):
        return 'pdf'
    if zipfile.is_zipfile(BytesIO(raw)):
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            names = set(archive.namelist())
        for name, format in (('xl/workbook.xml', 'xlsx'), ('word/document.xml', 'docx'), ('ppt/presentation.xml', 'pptx')):
            if name in names:
                return format
        return 'zip'
    try:
        decode_text(raw)
    except (UnicodeError, OutputFormatError):
        return 'bin'
    return 'txt'


def verify_format(raw, format):
    if format in IMAGE_FORMATS:
        if image_format(raw) != format:
            raise OutputFormatError('The decoded image differs from the requested format')
    elif format in {'txt', 'md'}:
        decode_text(raw)
    elif format == 'json':
        _json(raw)
    elif format in {'csv', 'xlsx'}:
        return read_table(raw, format)
    elif format == 'pdf':
        if (not raw.startswith(b'%PDF-') or b'%%EOF' not in raw[-2048:]
                or not re.search(rb'/Type\s*/Page\b', raw)):
            raise OutputFormatError('The file is not a readable PDF structure')
    elif format in {'zip', 'docx', 'pptx'}:
        with open_office_package(raw) as archive:
            package_parts = {
                'docx': ('word/document.xml', 'http://schemas.openxmlformats.org/wordprocessingml/2006/main', 'document'),
                'pptx': ('ppt/presentation.xml', 'http://schemas.openxmlformats.org/presentationml/2006/main', 'presentation'),
            }
            if format in package_parts:
                required, namespace, root = package_parts[format]
                document = ET.fromstring(archive.read(required))
                if document.tag != f'{{{namespace}}}{root}' or '[Content_Types].xml' not in archive.namelist():
                    raise OutputFormatError('The Office package has the wrong representation')
            if archive.testzip() is not None:
                raise OutputFormatError('The archive contains an unreadable member')
    return None
