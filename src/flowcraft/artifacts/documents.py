"""Extract literal DOCX body blocks and PDF text layers in process."""
from io import BytesIO
import json
import xml.etree.ElementTree as ET
from zipfile import BadZipFile

from flowcraft.artifacts.office_package import MAX_DOCUMENT, W
from flowcraft.artifacts.word_document import open_literal_word_document, paragraph_text
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied


DOCUMENT_FORMATS = {'document.extract_text': '.txt', 'document.extract_structure': '.json'}
DOCUMENT_INPUTS = frozenset({'.docx', '.pdf'})
MAX_TEXT_BYTES = 128 * 1024
MAX_BLOCKS = 4096
MAX_PAGES = 128
MAX_PDF_CONTENT = 4 * 1024 * 1024
_W = '{' + W + '}'


def _docx(raw, check):
    doc = open_literal_word_document(raw)
    body = doc.find(_W + 'body')
    if doc.tag != _W + 'document' or body is None:
        raise Denied('The Word document body is missing')
    blocks = []
    count = 0
    for block in body:
        check()
        if block.tag == _W + 'p':
            blocks.append({'kind': 'paragraph', 'text': paragraph_text(block)})
            count += 1
        elif block.tag == _W + 'tbl':
            if any(child.tag not in {_W + 'tblPr', _W + 'tblGrid', _W + 'tr'} for child in block):
                raise Denied('The Word table contains an unsupported block')
            rows = []
            for row in block.findall(_W + 'tr'):
                if any(child.tag not in {_W + 'tblPrEx', _W + 'trPr', _W + 'tc'} for child in row):
                    raise Denied('The Word table row contains an unsupported block')
                cells = []
                for cell in row.findall(_W + 'tc'):
                    if any(child.tag not in {_W + 'tcPr', _W + 'p'} for child in cell):
                        raise Denied('Word table cells must contain ordinary paragraphs')
                    cells.append('\n'.join(paragraph_text(p) for p in cell.findall(_W + 'p')))
                rows.append(cells)
                count += len(cells) + 1
                if count > MAX_BLOCKS:
                    break
            blocks.append({'kind': 'table', 'rows': rows})
            count += 1
        elif block.tag not in {_W + 'sectPr', _W + 'bookmarkStart', _W + 'bookmarkEnd', _W + 'proofErr'}:
            raise Denied('The Word body contains an unsupported block')
        if count > MAX_BLOCKS:
            raise tagged(Denied('Word paragraphs and table cells exceed the extraction bound'),
                         'INPUT_TOO_LARGE', field='source')
    return {'format': 'docx', 'blocks': blocks}


def pdf_limits():
    return {
        'maximum_declared_stream_length': MAX_DOCUMENT,
        'array_based_stream_maximum_output_length': MAX_PDF_CONTENT,
        'brotli_maximum_output_length': MAX_PDF_CONTENT,
        'lzw_maximum_output_length': MAX_PDF_CONTENT,
        'run_length_maximum_output_length': MAX_PDF_CONTENT,
        'zlib_maximum_output_length': MAX_PDF_CONTENT,
        'image_maximum_buffer_size': MAX_PDF_CONTENT,
        'stream_decoding_work_maximum_length': MAX_PDF_CONTENT * 2,
        'stream_parsing_work_maximum_count': 100_000,
        'page_tree_maximum_entries': MAX_PAGES * 2,
        'xform_maximum_invocations_per_extraction': 32,
        'jbig2dec_binary': None,
    }


def _pdf(raw, check):
    from pypdf import PdfReader, apply_configuration
    from pypdf.errors import PdfReadError

    try:
        with apply_configuration(**pdf_limits()), PdfReader(
            BytesIO(raw), strict=True, xref_stream_maximum_entries=100_000,
        ) as reader:
            if reader.is_encrypted:
                raise Denied('Encrypted PDFs cannot be read')
            if not 1 <= len(reader.pages) <= MAX_PAGES:
                raise tagged(Denied('PDF page count exceeds the extraction bound'), 'INPUT_TOO_LARGE', field='source')
            pages = []
            text_bytes = stream_bytes = 0
            for index, page in enumerate(reader.pages, 1):
                check()
                contents = page.get_contents()
                if contents is not None:
                    stream_bytes += len(contents.get_data())
                if stream_bytes > MAX_PDF_CONTENT:
                    raise tagged(Denied('PDF content streams exceed the extraction bound'),
                                 'INPUT_TOO_LARGE', field='source')
                text = _normalized(page.extract_text()).strip()
                text_bytes += len(text.encode('utf-8'))
                if text_bytes > MAX_TEXT_BYTES:
                    raise tagged(Denied('PDF text exceeds the extraction bound'), 'INPUT_TOO_LARGE', field='source')
                pages.append({'page': index, 'text': text, 'has_text': bool(text)})
    except (PdfReadError, ValueError, TypeError, KeyError, RecursionError, OSError) as error:
        raise Denied('The PDF is malformed or its text layer is unsupported') from error
    if not any(page['has_text'] for page in pages):
        raise tagged(Denied('PDF has no readable text layer'), 'DOCUMENT_NO_TEXT', field='source')
    return {'format': 'pdf', 'pages': pages}


def _normalized(text):
    return ''.join(char for char in text.replace('\r\n', '\n').replace('\r', '\n')
                   if ord(char) >= 32 or char in '\n\t')


def extract_document(suffix, raw, *, structured, check):
    if len(raw) > MAX_DOCUMENT:
        raise tagged(Denied('Document exceeds the byte bound'), 'INPUT_TOO_LARGE', field='source')
    try:
        if suffix == '.docx':
            result = _docx(raw, check)
            text = '\n'.join(block['text'] if block['kind'] == 'paragraph'
                             else '\n'.join('\t'.join(row) for row in block['rows'])
                             for block in result['blocks'])
        elif suffix == '.pdf' and raw.startswith(b'%PDF-'):
            result = _pdf(raw, check)
            text = '\n\n'.join(page['text'] for page in result['pages'])
        else:
            raise Denied('Select a DOCX or a PDF with a text layer')
    except Denied as error:
        if getattr(error, 'user_failure_code', None) is None:
            tagged(error, 'DOCUMENT_INPUT_INVALID', field='source')
        raise
    except (BadZipFile, ET.ParseError, KeyError, RecursionError) as error:
        raise tagged(Denied('The DOCX package is malformed'), 'DOCUMENT_INPUT_INVALID', field='source') from error
    text_bytes = text.encode('utf-8')
    if len(text_bytes) > MAX_TEXT_BYTES:
        raise tagged(Denied('Document text exceeds the extraction bound'), 'INPUT_TOO_LARGE', field='source')
    if structured:
        return json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8') + b'\n'
    return text_bytes
