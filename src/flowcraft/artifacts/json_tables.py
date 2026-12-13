"""Find complete JSON tables and validate a possible merged mapping, without choosing a workflow route."""
from collections.abc import Callable
from dataclasses import dataclass
import json

from flowcraft.artifacts.content import decode_text
from flowcraft.artifacts.data_transform import read_data_table
from flowcraft.artifacts.json_selection import parse_selection, select_json
from flowcraft.artifacts.tables import MAX_TABLE_COLUMNS, MAX_TABLE_ROWS
from flowcraft.artifacts.tabular_records import MAX_RECORD_GROUPS, parse_json
from flowcraft.execution.file_policy import Denied


@dataclass(frozen=True)
class JsonTableCandidate:
    method: str
    parameter: str
    columns: tuple[str, ...]
    row_count: int


@dataclass(frozen=True)
class JsonTableScan:
    tables: dict[str, JsonTableCandidate]
    incomplete: bool


def _verify_table(path, pointer, value, raw, max_bytes, check) -> JsonTableCandidate | None:
    selection = json.dumps(path, ensure_ascii=False)
    if len(pointer) > 1024 or len(selection) > 4096 or not all(key.isprintable() for key in path):
        return None
    try:
        selected = parse_selection(selection)
        if isinstance(value, list):
            if not 0 < len(value) <= MAX_TABLE_ROWS or not isinstance(value[0], dict):
                return None
            columns = value[0].keys()
            if not 0 < len(columns) <= MAX_TABLE_COLUMNS:
                return None
            # Do not invent missing values or drop columns that appear in later rows.
            if any(not isinstance(row, dict) or row.keys() != columns for row in value):
                return None
            mapping = json.dumps({'records_path': pointer, 'columns': {key: key for key in columns}},
                                 ensure_ascii=False)
            if len(mapping) > 8192:
                return None
            table = read_data_table('.json', raw, mapping)
            return JsonTableCandidate('field_mapping', mapping, table.columns, len(table.rows))
        else:
            if not path:  # Already the default decoder; retrying it makes no progress.
                return None
            extracted = select_json(raw, selected, max_bytes=max_bytes, check=check)
            table = read_data_table('.json', extracted, None)
            return JsonTableCandidate('extract_table', selection, table.columns, len(table.rows))
    except (ValueError, Denied, RecursionError):
        return None


def scan_json_tables(raw: bytes, *, max_bytes: int, check: Callable[[], None]) -> JsonTableScan | None:
    """A partial scan can offer individual candidates but cannot prove a unique or complete match."""
    if len(raw) > max_bytes:
        return None
    try:
        document = parse_json(decode_text(raw), exact_numbers=True)
    except (ValueError, RecursionError, ArithmeticError):
        return None
    stack = [((), document)]
    tables = {}
    unknown = False
    inspected = 0
    candidates = 0
    while stack:
        check()
        path, value = stack.pop()
        inspected += 1
        if inspected > 256:
            return JsonTableScan(tables, incomplete=True)
        if isinstance(value, list) and value and all(not isinstance(item, (dict, list)) for item in value):
            continue  # An array of scalar metadata cannot serve as a table of named records.
        if isinstance(value, list) or isinstance(value, dict) and {'columns', 'records'} <= value.keys():
            candidates += 1
            if candidates > MAX_RECORD_GROUPS:
                return JsonTableScan(tables, incomplete=True)
            pointer = ''.join('/' + key.replace('~', '~0').replace('/', '~1') for key in path)
            table = _verify_table(path, pointer, value, raw, max_bytes, check)
            if table is None:
                unknown = True
            else:
                tables[pointer] = table
            continue
        if isinstance(value, dict):
            for key, child in reversed(value.items()):
                if not isinstance(child, (dict, list)):
                    continue
                if len(path) >= 16 or len(stack) >= 256:
                    unknown = True
                    continue
                stack.append(((*path, key), child))
    return JsonTableScan(tables, incomplete=unknown)


def merged_table_candidate(scan: JsonTableScan, raw: bytes, *, max_bytes: int) -> JsonTableCandidate | None:
    """Verify every row with the combined mapping, including the aggregate size limits."""
    tables = scan.tables
    if scan.incomplete or len(tables) < 2 or any(table.method != 'field_mapping' for table in tables.values()):
        return None
    first = next(iter(tables.values()))
    mapping = json.dumps({'records_paths': list(tables), 'columns': {key: key for key in first.columns}},
                         ensure_ascii=False, separators=(',', ':'))
    if len(mapping) > 8192:
        return None
    try:
        table = read_data_table('.json', raw, mapping, record_group_max_bytes=max_bytes)
    except (ValueError, Denied, RecursionError):
        return None
    return JsonTableCandidate('merge_tables', mapping, table.columns, len(table.rows))


def verified_record_group_columns(raw, *, max_bytes):
    """Return the shared columns only when all observed record groups can be merged."""
    inspected = scan_json_tables(raw, max_bytes=max_bytes, check=lambda: None)
    if inspected is None:
        return None
    merged = merged_table_candidate(inspected, raw, max_bytes=max_bytes)
    return merged.columns if merged else None
