"""Bounded, independent CSV and first-worksheet XLSX readers."""
import csv
from dataclasses import dataclass
from io import StringIO
import math
import re
import unicodedata
import zipfile
import xml.etree.ElementTree as ET

from flowcraft.artifacts.content import OutputFormatError, decode_text
from flowcraft.artifacts.office_package import R, S, open_office_package
from flowcraft.execution.file_policy import Conflict


PREVIEW_ROWS = 8
MAX_TABLE_COLUMNS = 64
MAX_TABLE_ROWS = 4096
CSV_PLAIN_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:[.][0-9]+)?|[.][0-9]+)')
_XSTRING_ESCAPE = re.compile(r'_x([0-9a-fA-F]{4})_')


class AmbiguousColumn(Conflict):
    """A non-exact header reference has multiple normalized matches."""


def _header_key(name):
    # Width variants are safe to fold here. Other compatibility characters can
    # identify separate columns, so keep them and preserve punctuation.
    width_folded = ''.join(unicodedata.normalize('NFKC', char)
                           if unicodedata.decomposition(char).startswith(('<wide> ', '<narrow> ')) else char
                           for char in name)
    return ' '.join(unicodedata.normalize('NFC', width_folded.casefold()).split())


def matching_columns(available, name):
    """Exact matches take priority, including during repair discovery."""
    if not isinstance(name, str):
        raise Conflict('A selected column name must be text')
    if name in available:
        return [name]
    key = _header_key(name)
    return [column for column in available if _header_key(column) == key]


def resolve_column(available, name):
    matches = matching_columns(available, name)
    if len(matches) == 1:
        return matches[0]
    if matches:
        candidates = ', '.join(repr(column) for column in matches[:4])
        if len(matches) > 4:
            candidates += ', …'
        raise AmbiguousColumn(f'Column {name!r} matches {candidates}. Use an exact source header.')
    raise Conflict(f'Column {name!r} is absent from the source table. Choose a source header.')


def resolve_columns(available, names):
    selected = []
    for name in names:
        column = resolve_column(available, name)
        if column in selected:
            raise Conflict(f'Column {column!r} was selected more than once. Use each source header once.')
        selected.append(column)
    return tuple(selected)


def spreadsheet_csv_text(value):
    """Guard text that spreadsheet programs may interpret as formulas when opening a CSV."""
    trimmed = value.lstrip()
    if (trimmed.startswith(('=', '+', '-', '@')) and not CSV_PLAIN_NUMBER.fullmatch(trimmed)
            or value.startswith(('\t', '\r', '\n'))):
        return "'" + value
    return value


@dataclass(frozen=True)
class TableData:
    columns: tuple[str, ...]
    rows: tuple[tuple, ...]

    def select(self, columns):
        if not columns:
            return self
        selected = resolve_columns(self.columns, columns)
        indices = tuple(self.columns.index(name) for name in selected)
        return TableData(selected, tuple(tuple(row[i] for i in indices) for row in self.rows))

    def preview(self, offset=0, length=PREVIEW_ROWS):
        end = min(offset + length, len(self.rows))
        max_chars = min(96, 4096 // (len(self.columns) * length))
        return {'columns': list(self.columns), 'row_count': len(self.rows),
                'rows': [[value[:max_chars] if isinstance(value, str) else value for value in row]
                         for row in self.rows[offset:end]],
                'next_offset': end if end < len(self.rows) else None}


def validate_table(columns, rows):
    if (not isinstance(columns, list) or not 1 <= len(columns) <= MAX_TABLE_COLUMNS
            or any(not isinstance(name, str) or not name.strip() or len(name)>120 or '\0' in name for name in columns)
            or len(set(columns)) != len(columns)):
        raise OutputFormatError('A table requires unique nonempty column names')
    checked = []
    for row in rows:
        if (len(checked) >= MAX_TABLE_ROWS or not isinstance(row, list) or len(row) != len(columns)
                or any(type(value) not in {str, int, bool, float, type(None)} or
                       isinstance(value, float) and not math.isfinite(value) or
                       isinstance(value, str) and '\0' in value for value in row)):
            raise OutputFormatError('Table rows must contain bounded scalar cells matching the columns')
        checked.append(tuple(row))
    return TableData(tuple(columns), tuple(checked))


def _cell_text(container, ns):
    # CT_Rst stores the actual value in t or r/t; rPh/t is a phonetic annotation.
    parts = []
    for child in container:
        if child.tag == ns + 'r':
            child = child.find(ns + 't')
        if child is not None and child.tag == ns + 't':
            parts.append(_XSTRING_ESCAPE.sub(lambda match: chr(int(match[1], 16)), child.text or ''))
    text = ''.join(parts)
    if any('\ud800' <= char <= '\udfff' for char in text):
        text = text.encode('utf-16-le', 'surrogatepass').decode('utf-16-le')
    return text


def _xlsx(raw, *, require_cached_values):
    ns = '{' + S + '}'
    with open_office_package(raw) as archive:
        workbook = ET.fromstring(archive.read('xl/workbook.xml'))
        if workbook.tag != f'{ns}workbook':
            raise OutputFormatError('A table workbook requires a SpreadsheetML workbook')
        sheet = workbook.find(f'{ns}sheets/{ns}sheet')
        if sheet is None:
            raise OutputFormatError('A table workbook requires a worksheet')
        relation_id = sheet.attrib['{' + R + '}id']
        relations = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
        target = next(rel.attrib['Target'] for rel in relations if rel.attrib['Id'] == relation_id
                      and rel.attrib['Type'].endswith('/worksheet'))
        member = target[1:] if target.startswith('/') else 'xl/' + target
        if not member.startswith('xl/worksheets/'):
            raise OutputFormatError('A table workbook requires a worksheet member')
        xml = ET.fromstring(archive.read(member))
        if xml.tag != f'{ns}worksheet':
            raise OutputFormatError('The worksheet member has the wrong representation')
        shared = []
        if 'xl/sharedStrings.xml' in archive.namelist():
            strings = ET.fromstring(archive.read('xl/sharedStrings.xml'))
            shared = [_cell_text(item, ns) for item in strings]

    result = []
    for row in xml.findall(f'{ns}sheetData/{ns}row'):
        cells = {}
        for cell in row.findall(f'{ns}c'):
            position = re.fullmatch(r'([A-Z]{1,3})[1-9][0-9]{0,6}', cell.attrib['r'])
            if position is None:
                raise OutputFormatError('Workbook cell position is invalid')
            index = 0
            for letter in position[1]:
                index = index * 26 + ord(letter) - ord('A') + 1
            if index in cells or index > MAX_TABLE_COLUMNS:
                raise OutputFormatError('Workbook has too many or duplicate columns')
            kind = cell.attrib.get('t', 'n')
            value = cell.findtext(f'{ns}v')
            if require_cached_values and (kind == 'e' or (
                    cell.find(f'{ns}f') is not None and (value is None or value == '' and kind != 'str'))):
                raise OutputFormatError('The workbook contains an error or a formula without a cached value')
            if kind == 'inlineStr':
                inline = cell.find(f'{ns}is')
                value = _cell_text(inline, ns) if inline is not None else ''
            elif value is not None:
                if kind == 's':
                    if not value.isdecimal():
                        raise OutputFormatError('Workbook shared string index is invalid')
                    value = shared[int(value)]
                elif kind == 'n':
                    value = float(value)
                elif kind == 'b':
                    if value not in {'0', '1'}:
                        raise OutputFormatError('Workbook Boolean cell is invalid')
                    value = value == '1'
                elif kind not in {'str', 'd', 'e'}:
                    raise OutputFormatError('Workbook cell type is unsupported')
            cells[index] = value
        if not cells:
            continue
        width = len(result[0]) if result else max(cells)
        if max(cells) > width or len(result) > MAX_TABLE_ROWS:
            raise OutputFormatError('Workbook rows exceed the declared header or row limit')
        result.append([cells.get(i) for i in range(1, width + 1)])
    if not result:
        raise OutputFormatError('Workbook worksheet has no column header')
    return validate_table(result[0], result[1:])


def read_table(raw, format, *, require_cached_values=False):
    """Decode the actual representation and confirm its header and row structure."""
    try:
        if format == 'csv':
            reader = csv.reader(StringIO(decode_text(raw), newline=''), strict=True)
            return validate_table(next(reader), reader)
        if format == 'xlsx':
            return _xlsx(raw, require_cached_values=require_cached_values)
    except (ValueError, OSError, RuntimeError, KeyError, IndexError, StopIteration,
            ET.ParseError, csv.Error, zipfile.BadZipFile) as error:
        if isinstance(error, OutputFormatError):
            raise
        raise OutputFormatError('The file is not a readable table') from None
    raise OutputFormatError('Table requires a CSV or XLSX representation')
