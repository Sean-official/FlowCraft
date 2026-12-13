"""Build and read back a Word document containing admitted text, a table and an inline image."""

import base64
from io import BytesIO
from pathlib import Path
from posixpath import normpath
import xml.etree.ElementTree as ET

from PIL import Image, ImageOps
from pydantic import Field, StrictStr, ValidationError

from flowcraft.applications.office.capabilities import MAX_OFFICE_SOURCE_BYTES, WORD_MATERIAL_SUFFIXES, WORD_SOURCE_SUFFIXES
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.artifacts.formats import format_from_path, image_format
from flowcraft.artifacts.office_package import P, R, W, open_office_package
from flowcraft.artifacts.word_document import open_literal_word_document, paragraph_text
from flowcraft.execution.failures import tagged
from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.tabular_records import read_tabular_records
from flowcraft.artifacts.tables import read_table
from flowcraft.models.schema import FrozenModel


_MAX_TEXT = 65536
_MAX_CELLS = 1024
_NS = '{' + W + '}'
_DRAWING = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
_WORD_DRAWING = '{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}'


class DocumentRequest(FrozenModel):
    paragraphs: tuple[StrictStr, ...] = Field(min_length=1, max_length=2048)
    table: tuple[tuple[StrictStr, ...], ...] = ()
    image: StrictStr | None = Field(default=None, max_length=MAX_OFFICE_SOURCE_BYTES,
                                    exclude_if=lambda value: value is None)


def _literal(text, field):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    if len(text) > _MAX_TEXT or any(ord(char) < 32 and char not in '\n\t' for char in text):
        raise tagged(Denied('Document text contains unsupported characters or exceeds its bound'),
                     'INPUT_FORMAT', field=field)
    return text


def _normalized_image(path, raw):
    try:
        actual = image_format(raw)
        if actual not in {'png', 'jpeg'} or actual != format_from_path(path):
            raise OutputFormatError('Image contents do not match the selected PNG or JPEG type')
        with Image.open(BytesIO(raw)) as original:
            if getattr(original, 'n_frames', 1) != 1:
                raise OutputFormatError('Word requires a static image')
            oriented = ImageOps.exif_transpose(original)
            mode = 'RGBA' if 'A' in oriented.getbands() or 'transparency' in oriented.info else 'RGB'
            # Copy pixels into a metadata-free PNG so Office receives a fixed representation.
            image = Image.frombytes(mode, oriented.size, oriented.convert(mode).tobytes())
            output = BytesIO()
            image.save(output, 'PNG')
            return base64.b64encode(output.getbuffer()).decode('ascii')
    except (OSError, ValueError) as error:
        raise tagged(Denied('Select a readable, static PNG or JPEG for the Word document'),
                     'IMAGE_INPUT_INVALID', field='image') from error


def prepare_document_request(path, raw, arguments, *, materials=None):
    title = _literal(arguments['title'], 'title')
    if not title.strip() or '\n' in title:
        raise tagged(Denied('Document title must be a nonempty single line'), 'INPUT_FORMAT', field='title')
    intro = _literal(arguments.get('intro') or '', 'intro').removesuffix('\n')
    paragraphs = [title, *intro.split('\n')] if intro else [title]
    selected = dict(materials or {})
    if path is not None:
        suffix = path.suffix.casefold()
        kind = 'text' if suffix in WORD_MATERIAL_SUFFIXES['text'] else 'table'
        if suffix not in WORD_SOURCE_SUFFIXES or kind in selected:
            raise tagged(Denied('Choose a single source for each Word material'), 'INPUT_FORMAT', field='source')
        selected[kind] = (path, raw)
    if not selected:
        raise tagged(Denied('Choose text, a table, or an image for the Word document'), 'INPUT_FORMAT', field='text')
    if any(file_path.suffix.casefold() not in WORD_MATERIAL_SUFFIXES[kind]
           for kind, (file_path, _) in selected.items()):
        raise tagged(Denied('Word material type disagrees with the selected file'), 'INPUT_FORMAT', field='source')
    table = ()
    if 'text' in selected:
        try:
            body = _literal(selected['text'][1].decode('utf-8-sig'), 'text').removesuffix('\n')
        except UnicodeError:
            raise tagged(Denied('Document text must be UTF-8'), 'INPUT_FORMAT', field='text') from None
        if body:
            paragraphs.extend(body.split('\n'))
    if 'table' in selected:
        table_path, table_raw = selected['table']
        try:
            format = table_path.suffix.casefold().lstrip('.')
            source = read_tabular_records(table_raw) if format == 'json' else read_table(table_raw, format)
        except (Denied, OutputFormatError) as error:
            raise tagged(Denied('Document source must be a bounded CSV, XLSX or structured JSON table'),
                         'INPUT_FORMAT', field='table') from error
        if len(source.columns) > 12 or len(source.columns) * (len(source.rows) + 1) > _MAX_CELLS:
            raise tagged(Denied('This table exceeds the Word document cell bound'), 'INPUT_TOO_LARGE', field='table')
        table = tuple(tuple(_literal('' if value is None else str(value), 'table') for value in row)
                      for row in (source.columns, *source.rows))
    if len(paragraphs) > 2048 or sum(len(value) for row in table for value in row) > _MAX_TEXT:
        raise tagged(Denied('Document content exceeds its bound'), 'INPUT_TOO_LARGE', field='source')
    image = _normalized_image(*selected['image']) if 'image' in selected else None
    if image is not None and len(image) > MAX_OFFICE_SOURCE_BYTES:
        raise tagged(Denied('Word image exceeds its private input bound'), 'INPUT_TOO_LARGE', field='image')
    return DocumentRequest(paragraphs=paragraphs, table=table, image=image).model_dump_json().encode('utf-8')


def read_document_request(path):
    try:
        request = DocumentRequest.model_validate_json(Path(path).read_bytes())
    except ValidationError:
        raise Denied('Invalid private Word document request') from None
    if request.table:
        width = len(request.table[0])
        if not 1 <= width <= 12 or width * len(request.table) > _MAX_CELLS or any(
                len(row) != width for row in request.table):
            raise Denied('Private Word table is not rectangular within its bounds')
    if request.image is not None:
        try:
            if image_format(base64.b64decode(request.image, validate=True)) != 'png':
                raise OutputFormatError('Private Word image must be PNG')
        except ValueError as error:
            raise Denied('Invalid private Word image') from error
    return request


def validate_pdf_source(path):
    document = open_literal_word_document(path)
    if document.tag != _NS + 'document' or document.find(_NS + 'body') is None:
        raise Denied('PDF export requires a checked, literal Word document')


def compose_word(app, bind_document, source, output, check, progress):
    request = read_document_request(source)
    document = bind_document(app.Documents.Add())
    progress(3, '在 Word 中组合已选材料')
    paragraphs = request.paragraphs + ('',) if request.image is not None and not request.table else request.paragraphs
    document.Content.Text = '\r'.join(paragraphs)
    heading = document.Paragraphs(1).Range
    heading.Font.Bold = True
    heading.Font.Size = 18
    if request.table:
        position = document.Content.End - 1
        table = document.Tables.Add(document.Range(position, position), len(request.table), len(request.table[0]))
        for row_index, row in enumerate(request.table, 1):
            check()
            for col_index, value in enumerate(row, 1):
                table.Cell(row_index, col_index).Range.Text = value.replace('\n', '\v')
    check()
    progress(4, '保存并核验通用 Word 文档')
    if request.image is None:
        document.SaveAs2(str(output), FileFormat=16)
        return
    image_path = Path(output).parent / 'word-inline.png'
    with image_path.open('xb') as image_file:
        image_file.write(base64.b64decode(request.image, validate=True))
    try:
        position = document.Content.End - 1
        shape = document.InlineShapes.AddPicture(str(image_path), False, True, document.Range(position, position))
        shape.LockAspectRatio = -1
        page = document.PageSetup
        factor = min(1, (page.PageWidth - page.LeftMargin - page.RightMargin) / shape.Width,
                     (page.PageHeight - page.TopMargin - page.BottomMargin) / shape.Height)
        if factor < 1:
            shape.Width *= factor
        check()
        document.SaveAs2(str(output), FileFormat=16)
    finally:
        image_path.unlink()


def _verify_image(output, blip, image):
    embed = blip.get('{' + R + '}embed')
    if not embed or blip.get('{' + R + '}link') is not None:
        raise Conflict('Word image is not embedded')
    try:
        with open_office_package(output) as archive:
            rels = ET.fromstring(archive.read('word/_rels/document.xml.rels'))
            images = [rel for rel in rels.findall('{' + P + '}Relationship')
                      if rel.get('Id') == embed and rel.get('Type') == R + '/image']
            if len(images) != 1:
                raise Conflict('Word image does not resolve to one embedded relationship')
            target = normpath('word/' + images[0].attrib['Target'])
            if not target.startswith('word/media/'):
                raise Conflict('Word image relationship points outside the media members')
            actual = archive.read(target)
        if image_format(actual) != 'png':
            raise Conflict('Word image was not saved losslessly as PNG')
        with Image.open(BytesIO(base64.b64decode(image, validate=True))) as expected, Image.open(BytesIO(actual)) as observed:
            if observed.size != expected.size or observed.convert('RGBA').tobytes() != expected.convert('RGBA').tobytes():
                raise Conflict('Word embedded image pixels differ from the admitted image')
    except (KeyError, OSError, ValueError, ET.ParseError) as error:
        raise Conflict('Word embedded image could not be verified') from error


def verify_word_document(source, output):
    expected = read_document_request(source)
    body = open_literal_word_document(output).find(_NS + 'body')
    if body is None:
        raise Conflict('Word document body is missing')
    blocks = [block for block in body if block.tag != _NS + 'sectPr']
    drawings = list(body.iter(_NS + 'drawing'))
    legacy_images = list(body.iter(_NS + 'pict'))
    if len(drawings) != (1 if expected.image is not None else 0) or legacy_images:
        raise Conflict('Word embedded image count differs from the admitted document')
    if expected.image is not None:
        if not blocks or blocks[-1].tag != _NS + 'p' or paragraph_text(blocks[-1]):
            raise Conflict('Expected a separate final paragraph containing the Word image')
        inline = blocks[-1].find('.//' + _WORD_DRAWING + 'inline')
        blips = list(inline.iter(_DRAWING + 'blip')) if inline is not None else []
        if len(blips) != 1:
            raise Conflict('The Word image must be inline at the end of the document')
        _verify_image(output, blips[0], expected.image)
        blocks.pop()
    if expected.table:
        # Word keeps a terminal empty paragraph when the last block is a table.
        if (len(blocks) >= 2 and blocks[-2].tag == _NS + 'tbl' and blocks[-1].tag == _NS + 'p'
                and not paragraph_text(blocks[-1])):
            blocks.pop()
        if not blocks or blocks[-1].tag != _NS + 'tbl':
            raise Conflict('Expected a Word table after the title and introduction')
        word_table = blocks.pop()
        table = tuple(tuple('\n'.join(paragraph_text(paragraph) for paragraph in cell.findall(_NS + 'p'))
                            for cell in row.findall(_NS + 'tc')) for row in word_table.findall(_NS + 'tr'))
        if table != expected.table:
            raise Conflict('Word table differs from the source cells')
    if (any(block.tag != _NS + 'p' for block in blocks)
            or tuple(paragraph_text(paragraph) for paragraph in blocks) != expected.paragraphs):
        raise Conflict('Word paragraphs differ from the admitted text')
