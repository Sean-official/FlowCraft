"""Read a bounded literal Word document and reject active fields in every story."""
import xml.etree.ElementTree as ET

from flowcraft.artifacts.office_package import W, open_office_package
from flowcraft.execution.file_policy import Denied

_W = '{' + W + '}'
_TEXT_MARKS = {_W + 'tab': '\t', _W + 'br': '\n', _W + 'cr': '\n'}
_NON_BODY_TEXT = {_W + 'del', _W + 'moveFrom', _W + 'drawing', _W + 'pict'}


def paragraph_text(paragraph):
    """Read text across runs while omitting revisions deleted from the body and drawing content."""
    def parts(element):
        if element.tag == _W + 't':
            yield element.text or ''
        elif element.tag in _TEXT_MARKS:
            yield _TEXT_MARKS[element.tag]
        elif element.tag not in _NON_BODY_TEXT:
            for child in element:
                yield from parts(child)

    return ''.join(parts(paragraph))


def open_literal_word_document(path):
    with open_office_package(path) as archive:
        unsafe={'instrText','fldChar','fldSimple','object','altChunk','control','subDoc','OLEObject'}
        document=None
        for name in archive.namelist():
            if name.startswith('word/') and name.endswith('.xml'):
                xml=ET.fromstring(archive.read(name))
                if any(element.tag.rsplit('}',1)[-1] in unsafe for element in xml.iter()):
                    raise Denied('Only literal report text and tables are supported; active fields are not allowed')
                if name=='word/document.xml':document=xml
        if document is None:raise Denied('Word report has no document body')
        return document


def read_word_text(path):
    return '\n'.join(t.text or '' for t in open_literal_word_document(path).iter('{'+W+'}t'))
