"""Select and concatenate passive PDF pages, retaining vector and text content."""
from contextlib import ExitStack
from hashlib import sha256
from io import BytesIO
import re
import unicodedata

from pypdf import PdfReader, PdfWriter, apply_configuration
from pypdf.errors import PdfReadError

from flowcraft.artifacts.documents import MAX_PAGES, MAX_PDF_CONTENT, pdf_limits
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied


def _pages(selection, count, field):
    if not 1 <= count <= MAX_PAGES:
        raise Denied('Source PDF exceeds the supported page count')
    selection = unicodedata.normalize('NFKC', selection).replace('、', ',').replace('–', '-').replace('—', '-')
    if selection.strip().lower() in {'all','全部','所有页'}:
        return list(range(count))
    result = []
    for item in selection.split(','):
        match = re.fullmatch(r'([1-9]\d{0,3})(?:\s*-\s*([1-9]\d{0,3}))?', item.strip())
        if not match:
            raise tagged(Denied('Choose PDF pages using one-based numbers, ranges or all'), 'PDF_PAGE_SELECTION', field=field)
        first = int(match[1])
        last = int(match[2] or first)
        if not 1 <= first <= last <= count or len(result) + last-first+1 > MAX_PAGES:
            raise tagged(Denied('Selected PDF pages are outside the document or output bound'), 'PDF_PAGE_SELECTION', field=field)
        result.extend(range(first-1, last))
    return result


def _signature(page):
    stream = page.get_contents()
    body = b'' if stream is None else stream.get_data()
    if len(body) > MAX_PDF_CONTENT:
        raise Denied('The selected PDF page content exceeds the supported bound')
    return tuple(page.mediabox), tuple(page.cropbox), page.rotation, sha256(body).digest()


def _static_page(page):
    if page.get('/AA') or page.get('/PresSteps'):
        return False
    annotations = page.get('/Annots')
    for ref in annotations.get_object() if annotations else ():
        annotation = ref.get_object()
        border = annotation.get('/Border', [0, 0, 1])
        style = annotation.get('/BS')
        width = style.get_object().get('/W', 1) if style else border[2]
        if annotation.get('/Subtype') != '/Link' or annotation.get('/AP') or width != 0:
            return False
    return True


class _BoundedPDF(BytesIO):
    def __init__(self, limit):
        super().__init__()
        self.limit = limit

    def write(self, data):
        if self.tell() + len(data) > self.limit:
            raise Denied('The merged PDF exceeds the workspace file limit')
        return super().write(data)


def select_pages(inputs, *, limit, check):
    expected = []
    try:
        with ExitStack() as stack:
            stack.enter_context(apply_configuration(**pdf_limits()))
            writer = stack.enter_context(PdfWriter())
            for source_index, (raw, selection) in enumerate(inputs):
                check()
                reader = stack.enter_context(PdfReader(BytesIO(raw), strict=True, xref_stream_maximum_entries=100_000))
                if reader.is_encrypted:
                    raise Denied('Select an unencrypted PDF')
                indexes = _pages(selection, len(reader.pages), 'second_pages' if source_index else 'pages')
                if len(expected) + len(indexes) > MAX_PAGES:
                    raise Denied('The assembled PDF exceeds the page bound')
                for index in indexes:
                    check()
                    page = reader.pages[index]
                    if not _static_page(page):
                        raise Denied('Visible annotations, form fields and page actions need a rendered or flattened source')
                    expected.append(_signature(page))
                    writer.add_page(page, excluded_keys=['/B','/Thumb','/Metadata','/PieceInfo','/Annots'])
            stream = _BoundedPDF(limit)
            writer.write(stream)
            result = stream.getvalue()
            with PdfReader(BytesIO(result), strict=True, xref_stream_maximum_entries=100_000) as verified:
                if len(verified.pages) != len(expected):
                    raise Denied('Assembled PDF page count failed readback')
                for page, original in zip(verified.pages, expected, strict=True):
                    check()
                    if _signature(page) != original:
                        raise Denied('A selected page changed during PDF readback')
            return result
    except (PdfReadError, ValueError, TypeError, KeyError, RecursionError, OSError) as error:
        raise Denied('The PDF could not be assembled and verified') from error
