"""Serialize a bounded scalar table to one macro-free SpreadsheetML worksheet."""
from decimal import Decimal
from io import BytesIO
import re
from xml.etree import ElementTree as ET
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from flowcraft.artifacts.office_package import P, R, S
from flowcraft.artifacts.tables import read_table
from flowcraft.artifacts.tabular_records import excel_number, excel_text
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied


_PARTS = {
    '[Content_Types].xml': (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '</Types>'),
    '_rels/.rels': (f'<Relationships xmlns="{P}"><Relationship Id="rId1" Type="{R}/officeDocument" '
                    'Target="xl/workbook.xml"/></Relationships>'),
    'xl/workbook.xml': (f'<workbook xmlns="{S}" xmlns:r="{R}"><sheets><sheet name="Data" sheetId="1" '
                        'r:id="rId1"/></sheets></workbook>'),
    'xl/_rels/workbook.xml.rels': (f'<Relationships xmlns="{P}"><Relationship Id="rId1" Type="{R}/worksheet" '
                                 'Target="worksheets/sheet1.xml"/></Relationships>'),
}
_ESCAPE_BOUNDARY = re.compile(r'(?<=_)(?=x[0-9a-fA-F]{4}_)')


def _column_label(number):
    letters = ''
    while number:
        number, offset = divmod(number - 1, 26)
        letters = chr(ord('A') + offset) + letters
    return letters


def _put_cell(row, position, value):
    cell = ET.SubElement(row, 'c', r=position)
    if value is None:
        return
    if isinstance(value, str):
        if not excel_text(value):
            raise tagged(Denied('Text cannot fit in an XLSX cell'), 'DATA_INPUT_INVALID', field='source')
        cell.set('t', 'inlineStr')
        inline = ET.SubElement(cell, 'is')
        # No individual SpreadsheetML string can then interpret a literal
        # "_x0041_" as an encoded character. Readers concatenate the runs.
        parts = _ESCAPE_BOUNDARY.split(value)
        for part in parts:
            parent = inline if len(parts) == 1 else ET.SubElement(inline, 'r')
            ET.SubElement(parent, 't', {'xml:space': 'preserve'}).text = part
    elif isinstance(value, bool):
        cell.set('t', 'b')
        ET.SubElement(cell, 'v').text = '1' if value else '0'
    else:
        try:
            excel_number(Decimal(str(value)))
        except ValueError as error:
            raise tagged(Denied('Number exceeds Excel numeric precision'), 'DATA_INPUT_INVALID', field='source') from error
        ET.SubElement(cell, 'v').text = str(value)


def _part(name):
    # Stable member metadata keeps identical workbooks byte-identical on retry.
    info = ZipInfo(name)
    info.compress_type = ZIP_DEFLATED
    return info


def value_workbook(table, *, max_bytes, check):
    output = BytesIO()
    labels = [_column_label(index) for index in range(1, len(table.columns) + 1)]
    xml_size = sum(len(value.encode('utf-8')) for value in _PARTS.values())
    with ZipFile(output, 'w') as archive:
        for name, content in _PARTS.items():
            archive.writestr(_part(name), content)
        with archive.open(_part('xl/worksheets/sheet1.xml'), 'w') as sheet:
            opening = f'<worksheet xmlns="{S}"><sheetData>'.encode()
            closing = b'</sheetData></worksheet>'
            sheet.write(opening)
            xml_size += len(opening) + len(closing)
            for index, values in enumerate((table.columns, *table.rows), start=1):
                check()
                row = ET.Element('row', r=str(index))
                for col, value in zip(labels, values, strict=True):
                    _put_cell(row, col + str(index), value)
                encoded = ET.tostring(row, encoding='utf-8').replace(b'\r', b'&#13;')
                xml_size += len(encoded)
                if xml_size > 16 * 1024 * 1024 or output.tell() > max_bytes:
                    raise tagged(Denied('Workbook exceeds output bounds'), 'INPUT_TOO_LARGE', field='source')
                sheet.write(encoded)
            sheet.write(closing)
    raw = output.getvalue()
    if len(raw) > max_bytes:
        raise tagged(Denied('Workbook exceeds output bounds'), 'INPUT_TOO_LARGE', field='source')
    check()
    verified = read_table(raw, 'xlsx')
    if verified != table or any(isinstance(written, bool) != isinstance(original, bool)
                                for actual, expected in zip(verified.rows, table.rows)
                                for written, original in zip(actual, expected)):
        raise Conflict('Workbook cell values or types differ after readback')
    return raw
