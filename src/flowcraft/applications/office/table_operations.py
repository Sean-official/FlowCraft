"""Literal table and JSON record input, and bounded Excel table calculations."""

import csv
from decimal import Decimal, InvalidOperation
from itertools import chain
import math
from pathlib import Path
import re
from typing import Literal

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr, ValidationError

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.execution.failures import tagged
from flowcraft.artifacts.tables import AmbiguousColumn, MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, read_table, resolve_column, validate_table
from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.tabular_records import excel_text, parse_record_mapping, read_mapped_records
from flowcraft.applications.office.capabilities import EXCEL_ANALYZE, EXCEL_COMBINE, MAX_OFFICE_SOURCE_BYTES, ExcelAnalysis
from flowcraft.models.schema import FrozenModel


_MAX_NUMBER = Decimal('1000000000')
_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?')
_Cell = StrictBool | StrictFloat | StrictInt | StrictStr | None
_Row = tuple[_Cell, ...]
_ENTIRE_ROW = 'row'


class TableRequest(FrozenModel):
    """The Office worker receives only a checked payload, with no input file paths."""

    operation: Literal['combine'] | ExcelAnalysis
    columns: tuple[StrictStr, ...] = Field(min_length=1, max_length=MAX_TABLE_COLUMNS)
    rows: tuple[_Row, ...] = Field(max_length=MAX_TABLE_ROWS)
    threshold: StrictFloat | None = None
    exact_record_numbers: StrictBool = Field(default=False, exclude_if=lambda value: not value)


def _read_table(path, raw, field):
    try:
        return read_table(raw, path.suffix.casefold().lstrip('.'))
    except (Denied, OutputFormatError) as error:
        raise tagged(Denied('Expected a bounded CSV or first XLSX worksheet'), 'INPUT_FORMAT', field=field) from error


def _columns(argument):
    if not argument or not argument.strip():
        return None
    try:
        names = tuple(next(csv.reader([argument], strict=True, skipinitialspace=True)))
    except (StopIteration, csv.Error):
        names = ()
    if not names or any(not name.strip() for name in names):
        raise tagged(Denied('Choose unique existing table columns'), 'GOAL_TABLE_COLUMNS', field='columns')
    return names


def _number(value, field):
    if value is None or value == '':
        return None
    raw = str(value).strip()
    if len(raw) > 32 or not _NUMBER.fullmatch(raw):
        raise tagged(Denied('Analysis requires numeric values or blank cells'), 'INPUT_FORMAT', field=field)
    try:
        number = Decimal(raw)
        rounded = number.quantize(Decimal('0.000001'))
        # An XLSX decimal read as a float can have a tiny binary conversion tail.
        if abs(number) > _MAX_NUMBER or abs(number - rounded) > Decimal('1e-12'):
            raise InvalidOperation
    except InvalidOperation:
        raise tagged(Denied('Analysis supports values up to 10^9 with six decimal places'),
                     'INPUT_FORMAT', field=field) from None
    return float(rounded)


def _column_name(name, columns):
    while name in columns:
        name = '_' + name
    return name


def _analysis_request(table, args):
    resolved = {}
    for field in ('group_by', 'baseline', 'value'):
        name = args.get(field)
        if name is None:
            continue
        try:
            column = resolve_column(table.columns, name)
        except AmbiguousColumn as error:
            raise tagged(error, 'TABLE_COLUMN_AMBIGUOUS', field=field) from None
        except Conflict as error:
            raise tagged(Denied(f'Analysis column is missing. {error}'), 'GOAL_TABLE_COLUMNS', field=field) from None
        if column in resolved.values():
            raise tagged(Denied(f'Analysis uses {column!r} more than once. Choose distinct columns.'),
                         'GOAL_TABLE_COLUMNS', field=field)
        resolved[field] = column
    group_by, baseline, value = (resolved.get(field) for field in ('group_by', 'baseline', 'value'))
    indices = {name: table.columns.index(name) for name in resolved.values()}
    operation = args['operation']
    key_name = group_by or _column_name(_ENTIRE_ROW, table.columns)
    columns = [key_name, value] if baseline is None else [key_name, baseline, value]
    threshold = _number(args.get('threshold'), 'threshold')
    rows = []
    for number, row in enumerate(table.rows, 1):
        key = row[indices[group_by]] if group_by is not None else number
        if key in (None, ''):
            raise tagged(Denied('Record keys cannot be blank'), 'INPUT_FORMAT', field='group_by')
        measured = _number(row[indices[value]], 'value')
        rows.append((key, measured) if baseline is None else (key, _number(row[indices[baseline]], 'baseline'), measured))
    if operation == 'group_sum':
        columns[-1] = _column_name('total', columns[:1])
    else:
        columns.append(_column_name(operation, columns))
    return TableRequest(operation=operation, columns=columns, rows=rows, threshold=threshold)


def prepare_table_request(tool, sources, arguments):
    if tool == EXCEL_COMBINE:
        mapping = parse_record_mapping(arguments.get('record_mapping'))
        requested = _columns(arguments.get('columns'))
        columns = None
        rows = []
        exact_record_numbers = False
        for (path, raw), field in zip(sources, ('source', 'second_source'), strict=False):
            records = path.suffix.casefold() == '.json'
            exact_record_numbers |= records
            table = read_mapped_records(raw, mapping, field) if records else _read_table(path, raw, field)
            selection = requested or columns
            error_field = 'columns' if requested is not None and columns is None else field
            try:
                selected = table.select(selection)
            except AmbiguousColumn as error:
                raise tagged(error, 'TABLE_COLUMN_AMBIGUOUS', field=error_field) from None
            except Conflict as error:
                raise tagged(Denied(f'Every input must contain the selected columns. {error}'),
                             'GOAL_TABLE_COLUMNS', field=error_field) from None
            if columns is None:
                columns = selected.columns
            rows.extend(row for row in selected.rows if records or any(value not in (None, '') for value in row))
            if len(rows) > MAX_TABLE_ROWS:
                raise tagged(Denied('The combined input exceeds the table row limit'), 'INPUT_TOO_LARGE', field=field)
        request = TableRequest(operation='combine', columns=columns, rows=rows,
                               exact_record_numbers=exact_record_numbers)
    else:
        path, raw = sources[0]
        request = _analysis_request(_read_table(path, raw, 'source'), arguments)
    for row in chain((request.columns,), request.rows):
        if any(isinstance(value, str) and not excel_text(value) for value in row):
            raise tagged(Denied('A cell contains unsupported characters or exceeds the Excel cell size'),
                         'INPUT_FORMAT', field='source')
    return request.model_dump_json().encode('utf-8')


def read_table_request(tool, source):
    try:
        request = TableRequest.model_validate_json(Path(source).read_bytes())
    except ValidationError:
        raise Denied('Invalid private Excel table request') from None
    width = len(request.columns) - (request.operation in {'difference', 'above_threshold'})
    if ((tool == EXCEL_COMBINE) != (request.operation == 'combine')
            or (request.exact_record_numbers and tool != EXCEL_COMBINE)
            or (tool == EXCEL_ANALYZE and len(request.columns) != {'group_sum': 2, 'difference': 4,
                                                                  'above_threshold': 3}[request.operation])
            or (request.operation == 'above_threshold') != (request.threshold is not None)
            or (request.threshold is not None and not math.isfinite(request.threshold))
            or any(len(row) != width for row in request.rows)
            or (tool == EXCEL_ANALYZE and any(value is not None and (type(value) not in {int, float}
                                                                   or not math.isfinite(value))
                                            for row in request.rows for value in row[1:]))):
        raise Denied('Private table payload does not match the admitted Excel operation')
    return request


def _groups(rows):
    groups = {}
    for key, value in rows:
        values = groups.setdefault((type(key), key), [])
        if value is not None:
            values.append(value)
    return [(key, values) for (_, key), values in groups.items()]


def _literal_cells(sheet, columns, rows, *, calculation_column=False):
    area = sheet.Range(sheet.Cells(1, 1), sheet.Cells(len(rows) + 1, len(columns)))
    # Text format keeps CSV strings and cached text literal even when they start with '='.
    literal = (sheet.Range(sheet.Cells(1, 1), sheet.Cells(len(rows) + 1, len(columns) - 1))
               if calculation_column else area)
    literal.NumberFormat = '@'
    area.Value2 = (columns, *rows)


def run_excel_table(tool, app, bind_document, source, output, check, progress):
    request = read_table_request(tool, source)
    book = bind_document(app.Workbooks.Add(-4167))
    operation = request.operation
    result = book.Worksheets(1)
    groups = _groups(request.rows) if operation == 'group_sum' else ()
    numbers = list(chain.from_iterable(values for _, values in groups))
    if numbers:
        # A new worksheet is inserted before the active sheet in this one-sheet workbook.
        calculation = result
        calculation.Name = 'Calculation'
        result = book.Worksheets.Add()
        calculation.Range(f'A1:A{len(numbers)}').Value2 = tuple((value,) for value in numbers)
        calculation.Visible = 0
    result.Name = 'Result'
    progress(3, '在 Excel 中写入已选数据并执行计算')
    if operation == 'combine':
        _literal_cells(result, request.columns, request.rows)
    else:
        rows = []
        formulas = []
        if operation == 'group_sum':
            first = 1
            for key, values in groups:
                last = first + len(values) - 1
                rows.append((key, None))
                formulas.append(f'=SUM(Calculation!A{first}:A{last})' if values else None)
                first = last + 1
        else:
            for index, row in enumerate(request.rows, 2):
                rows.append((*row, None))
                if operation == 'difference':
                    formulas.append(f'=C{index}-B{index}' if None not in row[1:] else None)
                else:
                    threshold = format(Decimal(str(request.threshold)), 'f')
                    formulas.append(f'=B{index}>{threshold}' if row[1] is not None else None)
        _literal_cells(result, request.columns, rows, calculation_column=True)
        if formulas:
            last_column = len(request.columns)
            cells = result.Range(result.Cells(2, last_column), result.Cells(len(rows) + 1, last_column))
            cells.Formula = tuple((formula or '',) for formula in formulas)
            app.CalculateFull()
    check()
    progress(4, '保存并核验通用 Excel 表格')
    book.SaveAs(str(output), FileFormat=51)


def _expected_rows(request):
    if request.operation == 'combine':
        return request.rows
    if request.operation == 'group_sum':
        sums = {}
        for key, value in request.rows:
            typed_key = (type(key), key)
            sums.setdefault(typed_key, None)
            if value is not None:
                sums[typed_key] = (sums[typed_key] or Decimal(0)) + Decimal(str(value))
        return tuple((key, total) for (_, key), total in sums.items())
    if request.operation == 'difference':
        return tuple((key, base, value, Decimal(str(value)) - Decimal(str(base)) if None not in (base, value) else None)
                     for key, base, value in request.rows)
    return tuple((key, value, value > request.threshold if value is not None else None) for key, value in request.rows)


def _same_cell(actual, expected, exact_record_numbers):
    if actual in (None, '') and expected in (None, ''):
        return True
    if type(expected) in {int, float, Decimal}:
        if type(actual) not in {int, float}:
            return False
        if exact_record_numbers:
            return actual == expected or format(actual, '.15g') == format(expected, '.15g')
        return math.isclose(actual, expected, rel_tol=1e-13, abs_tol=1e-7)
    return type(actual) is type(expected) and actual == expected


def verify_excel_table(tool, source, output):
    request = read_table_request(tool, source)
    result = read_table(Path(output).read_bytes(), 'xlsx')
    expected = _expected_rows(request)
    if (result.columns != request.columns or len(result.rows) != len(expected)
            or any(not _same_cell(actual, wanted, request.exact_record_numbers)
                   for row, expected_row in zip(result.rows, expected)
                   for actual, wanted in zip(row, expected_row))):
        raise Conflict('Excel table result differs from the independently verified input and calculation')
