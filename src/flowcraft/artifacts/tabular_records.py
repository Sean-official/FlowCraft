"""Bounded JSON record mapping and interchange for tabular operations."""
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from itertools import chain
import json
import re

from pydantic import StrictBool, StrictFloat, StrictInt, StrictStr, TypeAdapter

from flowcraft.artifacts.content import OutputFormatError, decode_text
from flowcraft.artifacts.office_package import MAX_DOCUMENT
from flowcraft.artifacts.tables import MAX_TABLE_ROWS, validate_table
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied


_Cell = StrictBool | StrictFloat | StrictInt | StrictStr | None
_ROW_JSON = TypeAdapter(tuple[_Cell, ...])
_MIN_EXCEL_NUMBER = Decimal('2.2251e-308')
_MAX_EXCEL_NUMBER = Decimal('9.99999999999999e307')
_POINTER = re.compile(r'(?:/(?:[^/~]|~[01])*)*')
_ARRAY_INDEX = re.compile(r'(?:0|[1-9][0-9]{0,9})')
_RECORD_MAPPING_FIELDS = {'records_path', 'columns', 'missing_value'}
MAX_RECORD_GROUPS = 16


@dataclass(frozen=True)
class RecordMapping:
    path: tuple[str, ...]
    columns: tuple[tuple[str, str], ...]
    missing_value: str | None
    additional_paths: tuple[tuple[str, ...], ...] = ()


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('A JSON object contains duplicate keys')
    return result


def _invalid_constant(_):
    raise ValueError('Expected a finite JSON number')


def parse_json(raw, *, exact_numbers=False):
    number = {'parse_int': Decimal, 'parse_float': Decimal} if exact_numbers else {}
    return json.loads(raw, object_pairs_hook=_unique_object, parse_constant=_invalid_constant, **number)


def excel_text(value):
    try:
        return len(value.encode('utf-16-le')) <= 65534 and all(
            (ord(char) >= 32 or char in '\t\n\r') and char not in '\ufffe\uffff' for char in value)
    except UnicodeEncodeError:
        return False


def _mapping_paths(mapping, *, allow_record_groups):
    if 'records_paths' in mapping:
        # A checkpointed merge reads complete records using their original field names.
        paths = mapping['records_paths']
        if (not allow_record_groups or mapping.keys() != {'records_paths', 'columns'}
                or not isinstance(paths, list) or not 2 <= len(paths) <= MAX_RECORD_GROUPS):
            raise ValueError
    else:
        if mapping.keys() - _RECORD_MAPPING_FIELDS:
            raise ValueError
        paths = [mapping.get('records_path', '')]
    if any(not isinstance(path, str) or len(path) > 1024 or not excel_text(path) or not _POINTER.fullmatch(path)
           for path in paths):
        raise ValueError
    if len(paths) > 1 and ('' in paths or len(set(paths)) != len(paths)):
        raise ValueError
    return tuple(tuple(part.replace('~1', '/').replace('~0', '~') for part in path.split('/')[1:]) for path in paths)


def parse_record_mapping(raw: str | None, *, allow_record_groups=False) -> RecordMapping | None:
    if raw is None or not raw.strip():
        return None
    try:
        mapping = parse_json(raw)
        if not isinstance(mapping, dict):
            raise ValueError
        path, *additional_paths = _mapping_paths(mapping, allow_record_groups=allow_record_groups)
        columns = mapping.get('columns')
        missing = mapping.get('missing_value')
        if (not isinstance(columns, dict)
                or any(not isinstance(key, str) or not excel_text(key) for key in columns.values())
                or any(not excel_text(name) for name in columns)
                or (additional_paths and any(name != key for name, key in columns.items()))
                or (missing is not None and (not isinstance(missing, str) or not excel_text(missing)))):
            raise ValueError
        validate_table(list(columns), ())
    except (ValueError, RecursionError):
        raise tagged(Denied('Give a JSON record mapping with unique headers, record keys and an optional '
                           'records_path JSON Pointer and missing_value text'),
                     'EXCEL_RECORD_MAPPING', field='record_mapping') from None
    return RecordMapping(path, tuple(columns.items()), missing, tuple(additional_paths))


def _record_array(value, path):
    for key in path:
        if isinstance(value, dict):
            value = value[key]
        elif isinstance(value, list) and _ARRAY_INDEX.fullmatch(key):
            value = value[int(key)]
        else:
            raise ValueError
    if not isinstance(value, list):
        raise ValueError
    return value


def excel_number(value: Decimal) -> float:
    magnitude = value.copy_abs()
    number = float(value)
    if (value.is_finite() and (not magnitude or _MIN_EXCEL_NUMBER <= magnitude <= _MAX_EXCEL_NUMBER)
            and Decimal(format(number, '.15g')) == value):
        return number
    raise ValueError('Expected a number Excel can represent without losing precision')


def _record_cell(value, *, preserve_integer=False):
    if value is None or isinstance(value, bool) or (isinstance(value, str) and excel_text(value)):
        return value
    if isinstance(value, Decimal):
        number = excel_number(value)
        if preserve_integer and value.as_tuple().exponent == 0 and abs(value) <= 10**15:
            return int(value)
        return number
    raise ValueError('Expected a scalar cell Excel can represent without losing precision')


def read_mapped_records(raw, mapping, field, *, preserve_integer=False, max_bytes=None):
    if mapping is None:
        raise tagged(Denied('A JSON source requires a record mapping'),
                     'EXCEL_RECORD_MAPPING', field='record_mapping')
    grouped = bool(mapping.additional_paths)
    limit = min(max_bytes, MAX_DOCUMENT) if grouped and max_bytes is not None else MAX_DOCUMENT
    if grouped and len(raw) > limit:
        raise tagged(Denied('The material exceeds the record group byte limit'), 'INPUT_TOO_LARGE', field=field)
    try:
        document = parse_json(decode_text(raw), exact_numbers=True)
        groups = [_record_array(document, path) for path in (mapping.path, *mapping.additional_paths)]
        if grouped and not all(groups):
            raise ValueError
    except (ValueError, InvalidOperation, RecursionError, KeyError, IndexError):
        raise tagged(Denied('The record path must select a readable JSON array'),
                     'EXCEL_RECORD_INPUT', field=field) from None
    if sum(map(len, groups)) > MAX_TABLE_ROWS:
        raise tagged(Denied('The JSON records exceed the table row limit'), 'INPUT_TOO_LARGE', field=field)

    columns, keys = zip(*mapping.columns)
    expected = set(keys) if grouped else None
    rows = []
    encoded_size = 0
    for index, record in enumerate(chain.from_iterable(groups), 1):
        if not isinstance(record, dict):
            raise tagged(Denied(f'JSON record {index} must be an object'), 'EXCEL_RECORD_INPUT', field=field)
        if expected is not None and record.keys() != expected:
            raise tagged(Denied('Grouped records must all have the selected fields'), 'EXCEL_RECORD_INPUT', field=field)
        try:
            row = tuple(_record_cell(value, preserve_integer=preserve_integer) if value is not None else mapping.missing_value
                        for value in (record.get(key) for key in keys))
        except ValueError as error:
            raise tagged(Denied(f'JSON record {index}: {error}'), 'EXCEL_RECORD_INPUT', field=field) from None
        # Mapped fields and missing marks can repeat, multiplying the admitted file size.
        encoded_size += len(_ROW_JSON.dump_json(row)) + 1
        if encoded_size > limit:
            raise tagged(Denied('Mapped records exceed the input byte bound'), 'INPUT_TOO_LARGE', field=field)
        rows.append(list(row))
    return validate_table(list(columns), rows)


def read_tabular_records(raw):
    """Read the columns + records interchange shape and require every field in every row."""
    try:
        document = parse_json(decode_text(raw), exact_numbers=True)
        if not isinstance(document, dict) or document.keys() != {'columns', 'records'}:
            raise ValueError('A table document needs columns and records')
        columns, records = document['columns'], document['records']
        validate_table(columns, ())
        if any(not excel_text(column) for column in columns):
            raise ValueError('A column name contains unsupported characters')
        expected = set(columns)
        if not isinstance(records, list) or len(records) > MAX_TABLE_ROWS:
            raise ValueError('The record array is missing or exceeds its bound')
        rows = []
        for record in records:
            if not isinstance(record, dict) or record.keys() != expected:
                raise ValueError('Record fields must match the ordered columns')
            rows.append([_record_cell(record[column], preserve_integer=True) for column in columns])
        return validate_table(columns, rows)
    except (ValueError, InvalidOperation, RecursionError) as error:
        raise OutputFormatError('Expected a bounded table JSON document with columns and complete records') from error
