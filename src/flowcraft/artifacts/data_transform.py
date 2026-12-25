"""Deterministic transformations of bounded scalar tables."""
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
import csv
from io import StringIO
import json
import math
import operator
import re
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr, model_validator

from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.tabular_records import excel_number, parse_json, parse_record_mapping, read_mapped_records, read_tabular_records
from flowcraft.artifacts.tables import (
    AmbiguousColumn, MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, read_table, resolve_column, resolve_columns, spreadsheet_csv_text,
)
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.models.schema import FrozenModel


DATA_TRANSFORM = 'data.transform'
DATA_EXPORT_CSV = 'data.export_csv'
DATA_EXPORT_XLSX = 'data.export_xlsx'
DATA_TOOLS = {DATA_TRANSFORM: '.json', DATA_EXPORT_CSV: '.csv', DATA_EXPORT_XLSX: '.xlsx'}
DATA_SOURCE_SUFFIXES = frozenset({'.csv', '.xlsx', '.json'})
Column = Annotated[StrictStr, Field(min_length=1, max_length=120, pattern=r'\S')]
CellType = Literal['text', 'number', 'boolean', 'date']
CellValue = StrictStr | StrictBool | StrictInt | StrictFloat | None
_NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?')
_COMPARE = {'eq': operator.eq, 'ne': operator.ne, 'lt': operator.lt,
            'lte': operator.le, 'gt': operator.gt, 'gte': operator.ge}


class Filter(FrozenModel):
    column: Column
    op: Literal['eq', 'ne', 'lt', 'lte', 'gt', 'gte', 'is_null', 'is_not_null']
    value: CellValue = None

    @model_validator(mode='after')
    def comparison_value(self):
        if self.op in {'is_null', 'is_not_null'}:
            if 'value' in self.model_fields_set:
                raise ValueError('Null checks take no value')
        elif self.value is None or isinstance(self.value, float) and not math.isfinite(self.value):
            raise ValueError('Comparison requires a finite scalar value')
        elif isinstance(self.value, bool) and self.op not in {'eq', 'ne'}:
            raise ValueError('Boolean cells support equality only')
        return self


class Sort(FrozenModel):
    column: Column
    direction: Literal['asc', 'desc'] = 'asc'


class Aggregate(FrozenModel):
    operation: Literal['count', 'sum', 'avg', 'max', 'min']
    name: Column
    column: Column | None = None

    @model_validator(mode='after')
    def measure(self):
        if (self.operation != 'count') != (self.column is not None):
            raise ValueError('Numeric measures need a column and count counts rows')
        return self


class Group(FrozenModel):
    by: tuple[Column, ...] = Field(default=(), max_length=8)
    measures: tuple[Aggregate, ...] = Field(min_length=1, max_length=8)

    @model_validator(mode='after')
    def distinct_columns(self):
        columns = (*self.by, *(measure.name for measure in self.measures))
        if len(set(columns)) != len(columns):
            raise ValueError('Group and measure column names must be distinct')
        return self


class Ratio(FrozenModel):
    name: Column
    numerator: Column
    denominator: Column
    unit: Literal['ratio', 'percent']


class TableRules(FrozenModel):
    types: dict[Column, CellType] = Field(default_factory=dict, max_length=MAX_TABLE_COLUMNS)
    date_order: dict[Column, Literal['ymd','dmy','mdy']] = Field(default_factory=dict, max_length=MAX_TABLE_COLUMNS)
    distinct_by: tuple[Column, ...] | None = Field(default=None, min_length=1, max_length=MAX_TABLE_COLUMNS)
    where: tuple[Filter, ...] = Field(default=(), max_length=16)
    group: Group | None = None
    ratios: tuple[Ratio, ...] = Field(default=(), max_length=16)
    sort: tuple[Sort, ...] = Field(default=(), max_length=8)
    limit: Annotated[StrictInt, Field(ge=0, le=MAX_TABLE_ROWS)] | None = None
    select: tuple[Column, ...] | None = Field(default=None, min_length=1, max_length=MAX_TABLE_COLUMNS)

    @model_validator(mode='after')
    def distinct_columns(self):
        sort_keys = {key.column for key in self.sort}
        if len(sort_keys) != len(self.sort) or self.select is not None and len(set(self.select)) != len(self.select):
            raise ValueError('Sort and projection cannot repeat a column')
        return self


def parse_table_rules(raw):
    try:
        return TableRules.model_validate(parse_json(raw))
    except (ValueError, RecursionError) as error:
        raise tagged(Denied('Data rules must be a valid declarative JSON object'), 'DATA_RULES_INVALID', field='rules') from error


def _kind(value):
    if isinstance(value, bool):
        return 'boolean'
    if isinstance(value, (int, float)):
        return 'number'
    return 'text' if isinstance(value, str) else None


def _decimal_number(decimal):
    number = excel_number(decimal)
    return int(decimal) if abs(decimal) <= 10**15 and decimal == decimal.to_integral_value() else number


def _number(value):
    raw = str(value).strip()
    if len(raw) > 32 or _NUMBER.fullmatch(raw) is None:
        raise ValueError('Invalid number')
    return _decimal_number(Decimal(raw))


def _convert(value, kind, date_order=None):
    if value is None or value == '' and kind != 'text':
        return None
    if kind == 'number':
        return _number(value)
    if kind == 'date':
        if not isinstance(value, str):
            raise ValueError('A date requires an ISO date or datetime')
        raw = value.strip()
        local = re.fullmatch(r'(\d{4})年(\d{1,2})月(\d{1,2})日',raw)
        if local:
            return date(*map(int,local.groups())).isoformat()
        numeric = re.fullmatch(r'(\d{1,4})([/-])(\d{1,2})\2(\d{1,4})',raw)
        if numeric:
            order = 'ymd' if len(numeric[1]) == 4 else date_order
            if order is None:
                raise ValueError('A short date requires an explicit day/month order')
            fields = dict(zip(order,(numeric[1],numeric[3],numeric[4]),strict=True))
            if len(fields['y']) != 4:
                raise ValueError('An explicit four-digit year is required')
            return date(int(fields['y']),int(fields['m']),int(fields['d'])).isoformat()
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            return datetime.fromisoformat(raw).date().isoformat()
    if kind == 'boolean' and isinstance(value, str) and value.casefold().strip() in {'true', 'false'}:
        return value.casefold().strip() == 'true'
    if _kind(value) == kind:
        return value
    if kind == 'text':
        return str(value).lower() if isinstance(value, bool) else str(value)
    raise ValueError('Invalid typed cell')


def _match(row, criterion):
    value = row[criterion.column]
    if criterion.op == 'is_null':
        return value is None
    if criterion.op == 'is_not_null':
        return value is not None
    if value is None:
        return False
    if _kind(value) != _kind(criterion.value):
        raise ValueError('Filter scalar type does not match its column')
    return _COMPARE[criterion.op](value, criterion.value)


def _group(rows, grouping):
    groups = {}
    for row in rows:
        key = tuple((_kind(row[name]), row[name]) for name in grouping.by)
        groups.setdefault(key, []).append(row)
    if not grouping.by and not groups:
        groups[()] = []
    for key, members in groups.items():
        result = dict(zip(grouping.by, (value for _, value in key)))
        for measure in grouping.measures:
            if measure.operation == 'count':
                result[measure.name] = len(members)
            else:
                values = [row[measure.column] for row in members if row[measure.column] is not None]
                if any(_kind(value) != 'number' for value in values):
                    raise ValueError('Numeric measures require a numeric column')
                if not values and measure.operation != 'sum':
                    result[measure.name] = None
                    continue
                numbers = [Decimal(str(value)) for value in values]
                with localcontext() as context:
                    context.prec = 700  # Exact for all supported Excel magnitudes and row counts.
                    if measure.operation == 'max':
                        number = max(numbers)
                    elif measure.operation == 'min':
                        number = min(numbers)
                    else:
                        number = sum(numbers, Decimal(0))
                        if measure.operation == 'avg':
                            context.prec = 15  # The table interchange preserves 15 significant decimal digits.
                            context.rounding = ROUND_HALF_EVEN
                            number /= len(numbers)
                    result[measure.name] = _decimal_number(number)
        yield result


def _sort(rows, criteria):
    for criterion in reversed(criteria):
        present, missing = [], []
        for row in rows:
            (missing if row[criterion.column] is None else present).append(row)
        if len({_kind(row[criterion.column]) for row in present}) > 1:
            raise ValueError('A sort column must have a single scalar type')
        present.sort(key=lambda row: row[criterion.column], reverse=criterion.direction == 'desc')
        rows = present + missing
    return rows


def _ratio(numerator, denominator, unit):
    if numerator is None or denominator is None:
        return None
    if _kind(numerator) != 'number' or _kind(denominator) != 'number':
        raise ValueError('Ratios require numeric operands')
    if denominator == 0:
        return None
    scale = 100 if unit == 'percent' else 1
    with localcontext() as context:
        context.prec = 15  # The table interchange preserves 15 significant decimal digits.
        context.rounding = ROUND_HALF_EVEN
        return _decimal_number(Decimal(str(numerator)) * scale / Decimal(str(denominator)))


def _transform(table, rules, check):
    columns = table.columns
    kinds = tuple(zip(resolve_columns(columns, rules.types), rules.types.values(), strict=True))
    date_orders = dict(zip(resolve_columns(columns, rules.date_order), rules.date_order.values(), strict=True))
    if not set(date_orders) <= {col for col, kind in kinds if kind == 'date'}:
        raise ValueError('Date order applies only to columns converted to date')
    where = tuple(criterion.model_copy(update={'column': resolve_column(columns, criterion.column)})
                  for criterion in rules.where)
    distinct = resolve_columns(columns, rules.distinct_by or ())
    seen = set()
    rows = []
    for values in table.rows:
        check()
        row = dict(zip(columns, values))
        row.update({column: _convert(row[column], kind, date_orders.get(column)) for column, kind in kinds})
        if all(_match(row, criterion) for criterion in where):
            if distinct:
                identity = tuple((_kind(row[key]), row[key]) for key in distinct)
                if identity in seen:
                    continue
                seen.add(identity)
            rows.append(row)
    if grouping := rules.group:
        by = resolve_columns(columns, grouping.by)
        measures = tuple(item if item.column is None else item.model_copy(update={
            'column': resolve_column(columns, item.column),
        }) for item in grouping.measures)
        columns = (*by, *(item.name for item in measures))
        if len(set(columns)) != len(columns):
            raise Conflict('Grouped source headers and measure names must be distinct. Rename the repeated measure.')
        grouping = grouping.model_copy(update={'by': by, 'measures': measures})
        rows = list(_group(rows, grouping))
    if rules.ratios:
        operands = [(resolve_column(columns, ratio.numerator), resolve_column(columns, ratio.denominator))
                    for ratio in rules.ratios]
        columns = (*columns, *(ratio.name for ratio in rules.ratios))
        if len(set(columns)) != len(columns):
            raise Conflict('A ratio column must have a distinct output name')
        for row in rows:
            check()
            for ratio, (numerator, denominator) in zip(rules.ratios, operands):
                row[ratio.name] = _ratio(row[numerator], row[denominator], ratio.unit)
    sort_keys = resolve_columns(columns, (item.column for item in rules.sort))
    sort = tuple(item.model_copy(update={'column': key}) for item, key in zip(rules.sort, sort_keys, strict=True))
    selected = resolve_columns(columns, rules.select) if rules.select else columns
    if len(selected) > MAX_TABLE_COLUMNS:
        raise Conflict('The selected table exceeds its column limit')
    ranked = _sort(rows, sort)
    return selected, ranked if rules.limit is None else ranked[:rules.limit]


def read_data_table(suffix, raw, mapping, *, require_cached_values=False, record_group_max_bytes=None):
    try:
        if suffix == '.json':
            parsed = parse_record_mapping(mapping, allow_record_groups=record_group_max_bytes is not None)
            return (read_mapped_records(raw, parsed, 'source', preserve_integer=True,
                                        max_bytes=record_group_max_bytes) if parsed
                    else read_tabular_records(raw))
        if suffix in {'.csv', '.xlsx'} and not (mapping or '').strip():
            return read_table(raw, suffix[1:], require_cached_values=require_cached_values)
        raise OutputFormatError('Select a CSV, XLSX or JSON table and use mappings with JSON only')
    except OutputFormatError as error:
        raise tagged(Denied('The input is not a readable table'), 'DATA_INPUT_INVALID', field='source') from error


def transform_table(suffix, raw, *, mapping, rules, max_bytes, check, allow_record_groups=False):
    table = read_data_table(suffix, raw, mapping, record_group_max_bytes=max_bytes if allow_record_groups else None)
    return transform_records(table, rules=rules, max_bytes=max_bytes, check=check)


def transform_records(table, *, rules, max_bytes, check):
    """Run and verify the pure transformation on one already decoded table."""
    try:
        columns, rows = _transform(table, parse_table_rules(rules), check)
    except AmbiguousColumn as error:
        raise tagged(error, 'TABLE_COLUMN_AMBIGUOUS', field='rules') from None
    except Conflict as error:
        raise tagged(Denied(str(error)), 'DATA_RULES_INVALID', field='rules') from None
    except (ValueError, InvalidOperation) as error:
        raise tagged(Denied('Data rules disagree with the source cell types'), 'DATA_RULES_INVALID', field='rules') from error
    def encoded(value):
        return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    result = bytearray(b'{"columns":' + encoded(columns) + b',"records":[')
    for index, row in enumerate(rows):
        check()
        if index:
            result.extend(b',')
        result.extend(encoded({column: row[column] for column in columns}))
        if len(result) + 3 > max_bytes:
            raise tagged(Denied('Transformed records exceed the output limit'), 'INPUT_TOO_LARGE', field='rules')
    result.extend(b']}\n')
    output = bytes(result)
    if len(output) > max_bytes:
        raise tagged(Denied('Transformed records exceed the output limit'), 'INPUT_TOO_LARGE', field='rules')
    try:
        checked = read_tabular_records(output)
    except OutputFormatError as error:
        raise tagged(Denied('Output cells cannot be represented in the bounded table interchange'),
                     'DATA_INPUT_INVALID', field='source') from error
    expected = tuple(tuple(row[column] for column in columns) for row in rows)
    if checked.columns != columns or checked.rows != expected:
        raise tagged(Denied('Saved records differ from the selected table values'), 'DATA_INPUT_INVALID', field='source')
    return output


def _csv_value(value):
    if value is None:
        return ''
    if isinstance(value, bool):
        return str(value).lower()
    return spreadsheet_csv_text(value) if isinstance(value, str) else str(value)


def export_csv(suffix, raw, *, mapping, max_bytes, check, allow_record_groups=False):
    table = read_data_table(suffix, raw, mapping, record_group_max_bytes=max_bytes if allow_record_groups else None)
    buffer = StringIO(newline='')
    writer = csv.writer(buffer)
    columns = tuple(spreadsheet_csv_text(value) for value in table.columns)
    writer.writerow(columns)
    expected = []
    for row in table.rows:
        check()
        values = tuple(_csv_value(value) for value in row)
        writer.writerow(values)
        expected.append(values)
    result = buffer.getvalue().encode('utf-8')
    if len(result) > max_bytes:
        raise tagged(Denied('CSV exceeds the output limit'), 'INPUT_TOO_LARGE', field='source')
    try:
        saved = read_table(result, 'csv')
    except OutputFormatError as error:
        raise tagged(Denied('CSV cells cannot be represented safely'), 'DATA_INPUT_INVALID', field='source') from error
    if saved.columns != columns or saved.rows != tuple(expected):
        raise tagged(Denied('CSV differs from its verified textual values'), 'DATA_INPUT_INVALID', field='source')
    return result
