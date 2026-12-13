"""Read worksheet regions and change selected Office XML while retaining other package members."""
from io import BytesIO
import json
import math
from pathlib import PurePosixPath
import re
from xml.dom import Node, minidom
from zipfile import ZipFile

from flowcraft.artifacts.data_reconciliation import encode_json
from flowcraft.artifacts.office_package import MAX_DOCUMENT, P, R, S, W, open_office_package
from flowcraft.artifacts.tabular_records import excel_text, parse_json
from flowcraft.artifacts.tables import MAX_TABLE_ROWS
from flowcraft.artifacts.word_document import open_literal_word_document
from flowcraft.execution.file_policy import Denied

_CELL = re.compile(r'([A-Z]{1,3})([1-9][0-9]{0,6})\Z')
_ST_ESCAPE = re.compile(r'_x([0-9a-fA-F]{4})_')
_XML_SPACE = 'http://www.w3.org/XML/1998/namespace'


def _xml(raw):
    if b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise Denied('Document type declarations are not accepted in Office XML')
    return minidom.parseString(raw)


def _elements(parent, ns, tag):
    return parent.getElementsByTagNameNS(ns, tag)


def _children(parent, ns, tag):
    return [n for n in parent.childNodes if n.nodeType == Node.ELEMENT_NODE and n.namespaceURI == ns and n.localName == tag]


def _child(parent, ns, tag):
    return next(iter(_children(parent, ns, tag)), None)


def _text(node):
    return ''.join(child.data for child in node.childNodes if child.nodeType in (Node.TEXT_NODE, Node.CDATA_SECTION_NODE))


def _put_text(node, value):
    for child in tuple(node.childNodes):
        node.removeChild(child)
    node.appendChild(node.ownerDocument.createTextNode(value))


def _make(parent, name):
    qualified = (parent.prefix + ':' if parent.prefix else '') + name
    return parent.ownerDocument.createElementNS(parent.namespaceURI, qualified)


def _checked_selector(raw):
    value = parse_json(raw)
    if not isinstance(value, dict):
        raise Denied('An Office edit selector must be a JSON object')
    return value


def _coord(address):
    match = _CELL.fullmatch(address.upper()) if isinstance(address, str) else None
    if not match:
        raise Denied('Use a worksheet cell address such as B12')
    column = 0
    for letter in match[1]:
        column = column * 26 + ord(letter) - ord('A') + 1
    row = int(match[2])
    if column > 16384 or row > 1048576:
        raise Denied('Cell address lies outside the worksheet')
    return row, column


def _label(column):
    value = ''
    while column:
        column, digit = divmod(column - 1, 26)
        value = chr(ord('A') + digit) + value
    return value


def _range(address):
    start, _, end = address.partition(':')
    top, left = _coord(start)
    bottom, right = _coord(end or start)
    if bottom < top or right < left:
        raise Denied('A range must start at its top left cell')
    return top, left, bottom, right


def _sheet(archive, requested):
    book = _xml(archive.read('xl/workbook.xml'))
    sheets = _elements(book, S, 'sheet')
    candidates = [s for s in sheets if s.getAttribute('name') == requested]
    if not candidates:
        candidates = [s for s in sheets if s.getAttribute('name').strip().casefold() == requested.strip().casefold()]
    if len(candidates) != 1:
        raise Denied('Select one worksheet by its actual name')
    sheet = candidates[0]
    relations = _xml(archive.read('xl/_rels/workbook.xml.rels'))
    rid = sheet.getAttributeNS(R, 'id')
    targets = [r.getAttribute('Target') for r in _elements(relations, P, 'Relationship')
               if r.getAttribute('Id') == rid and r.getAttribute('Type').endswith('/worksheet')]
    if len(targets) != 1:
        raise Denied('Worksheet relationship is missing or ambiguous')
    name = targets[0].lstrip('/') if targets[0].startswith('/') else 'xl/' + targets[0]
    if not name.startswith('xl/worksheets/') or '..' in PurePosixPath(name).parts or '\\' in name:
        raise Denied('Invalid worksheet relationship')
    document = _xml(archive.read(name))
    if document.documentElement.namespaceURI != S or document.documentElement.localName != 'worksheet':
        raise Denied('The part is not a worksheet')
    return sheet.getAttribute('name'), name, document, book


def _spreadsheet_string(node):
    if node is None:
        return ''
    result = []
    for child in node.childNodes:
        if child.nodeType != Node.ELEMENT_NODE or child.namespaceURI != S:
            continue
        text = child if child.localName == 't' else _child(child, S, 't') if child.localName == 'r' else None
        if text is not None:
            result.append(_ST_ESCAPE.sub(lambda match: chr(int(match[1], 16)), _text(text)))
    return ''.join(result)


def _read_cell(cell, strings):
    if cell is None:
        return None
    kind = cell.getAttribute('t') or 'n'
    node = _child(cell, S, 'v')
    value = _text(node) if node else None
    if kind == 'inlineStr':
        return _spreadsheet_string(_child(cell, S, 'is'))
    if value is None:
        return None
    if kind == 's' and value.isdecimal() and int(value) < len(strings):
        return strings[int(value)]
    if kind == 'b' and value in ('0', '1'):
        return value == '1'
    if kind in ('str', 'd', 'e'):
        return value
    if kind == 'n':
        number = int(value) if re.fullmatch(r'[+-]?\d+', value) else float(value)
        if math.isfinite(number):
            return number
    raise Denied('Unsupported or invalid worksheet cell value')


def _set_cell(cell, value):
    for child in tuple(cell.childNodes):
        if child.nodeType == Node.ELEMENT_NODE and child.namespaceURI == S and child.localName in ('f', 'v', 'is'):
            cell.removeChild(child)
    if cell.hasAttribute('t'):
        cell.removeAttribute('t')
    if value is None:
        return
    extension = _child(cell, S, 'extLst')
    def add(parent, name):
        element = _make(parent, name)
        parent.insertBefore(element, extension if parent is cell else None)
        return element
    if isinstance(value, str):
        if not excel_text(value):
            raise Denied('Worksheet text cannot be represented in a scalar cell')
        cell.setAttribute('t', 'inlineStr')
        inline = add(cell, 'is')
        parts = re.split(r'(?<=_)(?=x[0-9a-fA-F]{4}_)', value)
        for part in parts:
            target = add(inline, 'r') if len(parts) > 1 else inline
            text = add(target, 't')
            text.setAttributeNS(_XML_SPACE, 'xml:space', 'preserve')
            _put_text(text, part)
    elif type(value) in (bool, int, float) and math.isfinite(value):
        if type(value) is bool:
            cell.setAttribute('t', 'b')
        elif float(format(value, '.15g')) != value:
            raise Denied('Worksheet number exceeds Excel scalar precision')
        _put_text(add(cell, 'v'), str(int(value)) if type(value) is bool else str(value))
    else:
        raise Denied('Cell updates require finite scalar values')


def _indexed(nodes, key):
    result = {}
    for item in nodes:
        address = key(item)
        if address in result:
            raise Denied('Duplicate worksheet row or cell address')
        result[address] = item
    return result


def _shared_strings(archive):
    if 'xl/sharedStrings.xml' not in archive.namelist():
        return []
    return [_spreadsheet_string(item) for item in _elements(_xml(archive.read('xl/sharedStrings.xml')), S, 'si')]


def _xml_bytes(document):
    # XML processors normalize literal CR. Preserve CRs in text values by using a reference.
    return document.toxml(encoding='utf-8').replace(b'\r', b'&#13;')


def _repack(archive, replacements, check, limit):
    if any(name.lower().startswith('_xmlsignatures/') for name in archive.namelist()):
        raise Denied('Editing this package would invalidate its digital signature')
    buffer = BytesIO()
    with ZipFile(buffer, 'w') as target:
        target.comment = archive.comment
        for item in archive.infolist():
            check()
            target.writestr(item, replacements[item.filename] if item.filename in replacements else archive.read(item.filename))
    raw = buffer.getvalue()
    if len(raw) > min(limit, MAX_DOCUMENT):
        raise Denied('Modified Office package exceeds the output limit')
    with open_office_package(raw) as saved:
        if saved.testzip() is not None:
            raise Denied('Modified Office package did not pass CRC readback')
    return raw


def _range_values(doc, address, strings, check):
    top, left, bottom, right = _range(address)
    if (bottom - top + 1) * (right - left + 1) > MAX_TABLE_ROWS:
        raise Denied('Worksheet range exceeds the selected-cell bound')
    cells = _indexed(_elements(doc, S, 'c'), lambda cell: _coord(cell.getAttribute('r')))
    rows, formulas = [], {}
    for row in range(top, bottom + 1):
        check()
        row_values = []
        for column in range(left, right + 1):
            cell = cells.get((row, column))
            row_values.append(_read_cell(cell, strings))
            formula = _child(cell, S, 'f') if cell is not None else None
            if formula is not None:
                formulas[_label(column) + str(row)] = _text(formula)
        rows.append(row_values)
    return rows, formulas


def _update_cells(archive, name, document, book, updates, check, limit):
    if not 1 <= len(updates) <= 512:
        raise Denied('Choose between 1 and 512 worksheet cells')
    data = _child(document.documentElement, S, 'sheetData')
    if data is None:
        raise Denied('Worksheet has no sheet data')
    rows = _indexed(_children(data, S, 'row'), lambda n: int(n.getAttribute('r')))
    cells = _indexed(_elements(data, S, 'c'), lambda cell: _coord(cell.getAttribute('r')))
    desired = _indexed(updates, _coord)
    protected = [_range(n.getAttribute('ref')) for n in _elements(document, S, 'mergeCell')]
    groups = [_range(n.getAttribute('ref')) for n in _elements(document, S, 'f')
              if n.getAttribute('t') in ('array', 'shared', 'dataTable') and n.getAttribute('ref')]
    for (row_id, col_id), original in sorted(desired.items()):
        check()
        if any(t <= row_id <= b and l <= col_id <= r and (t, l) != (row_id, col_id) for t, l, b, r in protected):
            raise Denied('Select the anchor cell in a merged range')
        if any(t <= row_id <= b and l <= col_id <= r for t,l,b,r in groups):
            raise Denied('Selected cell belongs to a formula group')
        row = rows.get(row_id)
        if row is None:
            row = _make(data, 'row')
            row.setAttribute('r', str(row_id))
            data.insertBefore(row, next((rows[i] for i in sorted(rows) if i > row_id), None))
            rows[row_id] = row
        cell = cells.get((row_id, col_id))
        if cell is not None and _child(cell, S, 'f') is not None:
            raise Denied('Value updates preserve formula cells; select an input cell')
        if cell is None:
            cell = _make(row, 'c')
            cell.setAttribute('r', original.upper())
            later = next((c for c in _children(row, S, 'c') if _coord(c.getAttribute('r'))[1] > col_id), None)
            row.insertBefore(cell, later or _child(row, S, 'extLst'))
            cells[row_id, col_id] = cell
        _set_cell(cell, updates[original])
    dimension = _child(document.documentElement, S, 'dimension')
    if dimension is not None:
        top,left,bottom,right = _range(dimension.getAttribute('ref'))
        top, left = min(top, min(r for r,c in desired)), min(left, min(c for r,c in desired))
        bottom, right = max(bottom, max(r for r,c in desired)), max(right, max(c for r,c in desired))
        dimension.setAttribute('ref', f'{_label(left)}{top}:{_label(right)}{bottom}')
    replacements = {}
    # Cached formula results may depend on a modified cell on another sheet.
    # Drop only those caches, preserving formula text, styles and other contents.
    has_formula = False
    for part in archive.namelist():
        if not part.startswith('xl/worksheets/') or not part.endswith('.xml') or '/_rels/' in part:
            continue
        doc = document if part == name else _xml(archive.read(part))
        changed = part == name
        for formula in _elements(doc, S, 'f'):
            has_formula = True
            value = _child(formula.parentNode, S, 'v')
            if value is not None:
                formula.parentNode.removeChild(value)
                changed = True
        if changed:
            replacements[part] = _xml_bytes(doc)
    if has_formula:
        calc = _child(book.documentElement, S, 'calcPr')
        if calc is None:
            calc = _make(book.documentElement, 'calcPr')
            later = next((n for n in book.documentElement.childNodes if n.localName in (
                'oleSize','customWorkbookViews','pivotCaches','smartTagPr','smartTagTypes','webPublishing',
                'fileRecoveryPr','webPublishObjects','extLst')), None)
            book.documentElement.insertBefore(calc, later)
        for key, value in {'calcMode':'auto','fullCalcOnLoad':'1','forceFullCalc':'1'}.items():
            calc.setAttribute(key, value)
        replacements['xl/workbook.xml'] = _xml_bytes(book)
    output = _repack(archive, replacements, check, limit)
    with open_office_package(output) as saved:
        actual = _indexed(_elements(_xml(saved.read(name)), S, 'c'), lambda c: _coord(c.getAttribute('r')))
        for coordinate, original in desired.items():
            value = _read_cell(actual[coordinate], ())
            if value != updates[original] or isinstance(value, bool) != isinstance(updates[original], bool):
                raise Denied('Updated cell differs from its verified readback')
    return output


def spreadsheet_region(tool, raw, args, *, check, limit):
    with open_office_package(raw) as archive:
        sheet, name, document, book = _sheet(archive, args['sheet'])
        if tool == 'xlsx.read_range':
            rows, formulas = _range_values(document, args['range'], _shared_strings(archive), check)
            return encode_json({'sheet': sheet, 'range': args['range'], 'rows': rows, 'formulas': formulas}, limit)
        return _update_cells(archive, name, document, book, _checked_selector(args['cells']), check, limit)


def _paragraph_text(paragraph):
    return ''.join(_text(node) for node in _elements(paragraph, W, 't'))


def _heading_level(paragraph, styles):
    props = _child(paragraph, W, 'pPr')
    if props is None:
        return None
    explicit = _child(props, W, 'outlineLvl')
    if explicit is not None:
        level = explicit.getAttributeNS(W, 'val')
        return int(level) if level.isdecimal() and int(level) <= 8 else None
    style = _child(props, W, 'pStyle')
    return styles.get(style.getAttributeNS(W, 'val')) if style is not None else None


def _docx_scope(body, archive, selector):
    keys = set(selector)
    if not keys:
        return _elements(body, W, 'p')
    if keys == {'table', 'row', 'column'}:
        if any(type(i) is not int or i < 1 for i in selector.values()):
            raise Denied('Table, row and column are one-based integers')
        tables = _children(body, W, 'tbl')
        row = _children(tables[selector['table'] - 1], W, 'tr')[selector['row'] - 1]
        cell = _children(row, W, 'tc')[selector['column'] - 1]
        return _children(cell, W, 'p')
    if keys != {'heading'} or not isinstance(selector['heading'], str):
        raise Denied('Select a heading or one table cell')
    styles = {}
    if 'word/styles.xml' in archive.namelist():
        for style in _elements(_xml(archive.read('word/styles.xml')), W, 'style'):
            levels = _elements(style, W, 'outlineLvl')
            label = _child(style, W, 'name')
            matched = re.fullmatch(r'heading\s*([1-9])', label.getAttributeNS(W, 'val'), re.I) if label else None
            if levels and levels[0].getAttributeNS(W, 'val').isdigit():
                styles[style.getAttributeNS(W, 'styleId')] = int(levels[0].getAttributeNS(W, 'val'))
            elif matched:
                styles[style.getAttributeNS(W, 'styleId')] = int(matched[1]) - 1
    for i in range(1,10):
        styles.setdefault('Heading' + str(i), i - 1)
    def norm(value):
        return ' '.join(value.casefold().split())
    children = [n for n in body.childNodes if n.nodeType == Node.ELEMENT_NODE]
    candidates = [(i, _heading_level(node, styles)) for i, node in enumerate(children)
                  if node.localName == 'p' and norm(_paragraph_text(node)) == norm(selector['heading'])
                  and _heading_level(node, styles) is not None]
    if len(candidates) != 1:
        raise Denied('The section heading is missing or ambiguous')
    start, level = candidates[0]
    selected = []
    for node in children[start+1:]:
        if node.localName == 'p':
            later = _heading_level(node, styles)
            if later is not None and later <= level:
                break
            selected.append(node)
        else:
            selected.extend(_elements(node, W, 'p'))
    return selected


def edit_document(raw, args, *, check, limit):
    old, new = args['find'], args['replacement']
    if not old or not isinstance(new, str) or not excel_text(new):
        raise Denied('Select nonempty text and a valid replacement')
    open_literal_word_document(raw)
    with open_office_package(raw) as archive:
        doc = _xml(archive.read('word/document.xml'))
        bodies = _elements(doc, W, 'body')
        if len(bodies) != 1:
            raise Denied('Expected one Word document body')
        candidates = _docx_scope(bodies[0], archive, _checked_selector(args.get('selector') or '{}'))
        matches = []
        for index, paragraph in enumerate(candidates):
            check()
            text = _paragraph_text(paragraph)
            start = text.find(old)
            if start >= 0:
                if text.find(old, start+1) >= 0 or matches:
                    raise Denied('The selected text matches more than once; refine its scope')
                if any(_elements(paragraph, W, field) for field in (
                        'tab','br','drawing','fldSimple','fldChar','ins','del','hyperlink','sdt','object')):
                    raise Denied('The selected paragraph includes structured or field content')
                matches.append((index, paragraph, text, start))
        if len(matches) != 1:
            raise Denied('The text was not found in the selected scope')
        index, paragraph, text, start = matches[0]
        end = start + len(old)
        cursor = 0
        for part in _elements(paragraph, W, 't'):
            value = _text(part)
            next_cursor = cursor + len(value)
            if next_cursor > start and cursor < end:
                insertion = new if cursor <= start else ''
                replacement = value[:max(0, start-cursor)] + insertion + value[max(0, end-cursor):]
                _put_text(part, replacement)
                part.setAttributeNS(_XML_SPACE, 'xml:space', 'preserve')
            cursor = next_cursor
        output = _repack(archive, {'word/document.xml': _xml_bytes(doc)}, check, limit)
    with open_office_package(output) as saved:
        body = _elements(_xml(saved.read('word/document.xml')), W, 'body')[0]
        paragraphs = _docx_scope(body, saved, _checked_selector(args.get('selector') or '{}'))
        if _paragraph_text(paragraphs[index]) != text[:start] + new + text[end:]:
            raise Denied('Saved paragraph differs from the selected edit')
    return output
