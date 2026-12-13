"""Reconcile bounded business tables and read a detached SQLite snapshot."""
from collections import defaultdict
import json
import sqlite3
import time

from flowcraft.artifacts.data_transform import read_data_table
from flowcraft.artifacts.tables import MAX_TABLE_COLUMNS, MAX_TABLE_ROWS, resolve_column, validate_table
from flowcraft.execution.file_policy import Denied


def encode_json(value, limit):
    result = bytearray()
    for block in json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(',', ':')).iterencode(value):
        result.extend(block.encode('utf-8'))
        if len(result) > limit:
            raise Denied('The result exceeds the bounded artifact size')
    return bytes(result)


def table_object(columns, rows):
    table = validate_table(list(columns), (list(row) for row in rows))
    return {'columns': table.columns, 'records': [dict(zip(table.columns, row, strict=True)) for row in table.rows]}


def _index(rows, position):
    groups = defaultdict(list)
    for number, row in enumerate(rows):
        value = row[position]
        if value is not None and value != '':
            # Booleans must not collide with 1 or 0. Numeric int/float keys intentionally agree.
            groups[(isinstance(value, bool), value)].append(number)
    return groups


def join_tables(left_suffix, left_raw, right_suffix, right_raw, args, *, check, limit):
    left = read_data_table(left_suffix, left_raw, args.get('record_mapping'), require_cached_values=True)
    right = read_data_table(right_suffix, right_raw, args.get('second_mapping'), require_cached_values=True)
    left_key = resolve_column(left.columns, args['left_key'])
    right_key = resolve_column(right.columns, args['right_key'])
    left_pos, right_pos = left.columns.index(left_key), right.columns.index(right_key)
    left_index = _index(left.rows, left_pos)
    right_index = _index(right.rows, right_pos)
    names = list(left.columns)
    for column in right.columns:
        name = column
        while name in names:
            name = 'right.' + name
        names.append(name)
    matched_right = set()
    joined, unmatched_left = [], []
    for row in left.rows:
        check()
        indexes = right_index.get((isinstance(row[left_pos], bool), row[left_pos]), ())
        if not indexes:
            unmatched_left.append(row)
        if len(joined) + len(indexes) > MAX_TABLE_ROWS:
            raise Denied('Join exceeds the table row bound; refine the key or filter inputs')
        for index in indexes:
            joined.append((*row, *right.rows[index]))
            matched_right.add(index)
    unmatched_right = [row for index, row in enumerate(right.rows) if index not in matched_right]
    left_duplicates = [{'value': key[1], 'rows': [i + 1 for i in group]} for key, group in left_index.items() if len(group) > 1]
    right_duplicates = [{'value': key[1], 'rows': [i + 1 for i in group]} for key, group in right_index.items() if len(group) > 1]
    report = {'left_key': left_key, 'right_key': right_key, 'left_rows': len(left.rows), 'right_rows': len(right.rows),
              'matched_pairs': len(joined), 'left_duplicates': left_duplicates, 'right_duplicates': right_duplicates,
              'cardinality': ('many' if left_duplicates else 'one') + '-to-' + ('many' if right_duplicates else 'one')}
    return encode_json({'joined': table_object(names, joined), 'unmatched_left': table_object(left.columns, unmatched_left),
                        'unmatched_right': table_object(right.columns, unmatched_right), 'audit': report}, limit)


_READ_FUNCTIONS = frozenset(
    'abs avg coalesce count date datetime glob ifnull instr julianday length like lower ltrim max min nullif '
    'replace round rtrim strftime substr substring sum total trim typeof upper row_number dense_rank rank'.split()
)


def query_snapshot(raw, sql, parameters, *, limit, check):
    if raw[:16] != b'SQLite format 3\0' or raw[18:20] != b'\x01\x01':
        raise Denied('Select a standalone SQLite snapshot in rollback-journal format')
    try:
        bindings = json.loads(parameters or '[]')
        if not isinstance(bindings, (list, dict)) or len(bindings) > 64:
            raise ValueError
        values = bindings.values() if isinstance(bindings, dict) else bindings
        if any(type(value) not in (type(None), str, int, float, bool) for value in values):
            raise ValueError
    except (ValueError, RecursionError):
        raise Denied('SQLite parameters must be a bounded array or object of scalar values') from None
    db = sqlite3.connect(':memory:')
    deadline = time.monotonic() + 5
    stopped = None
    vm_batches = 0
    def progress():
        nonlocal stopped, vm_batches
        vm_batches += 1
        try:
            check()
        except Exception as error:
            stopped = error
            return 1
        return int(vm_batches > 200 or time.monotonic() > deadline)
    def authorize(action, first, second, database, trigger):
        allowed = (action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ) or
                   action == sqlite3.SQLITE_FUNCTION and (second or '').lower() in _READ_FUNCTIONS)
        return sqlite3.SQLITE_OK if allowed else sqlite3.SQLITE_DENY
    try:
        db.deserialize(raw)
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA temp_store=MEMORY')
        db.set_progress_handler(progress, 1000)
        for category, value in ((sqlite3.SQLITE_LIMIT_LENGTH, limit), (sqlite3.SQLITE_LIMIT_COLUMN, MAX_TABLE_COLUMNS),
                                (sqlite3.SQLITE_LIMIT_SQL_LENGTH, 8192), (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 40),
                                (sqlite3.SQLITE_LIMIT_ATTACHED, 0), (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 12)):
            db.setlimit(category, value)
        # Virtual tables invoke module-specific code. Restrict snapshots to ordinary SQLite tables/views.
        if any(row[2] in ('virtual', 'shadow') for row in db.execute('PRAGMA table_list')):
            raise Denied('SQLite snapshot contains an unsupported virtual table')
        db.set_authorizer(authorize)
        cursor = db.execute(sql, bindings)
        if cursor.description is None:
            raise Denied('A read query must produce tabular output')
        columns = [entry[0] for entry in cursor.description]
        rows = []
        size = 0
        for row in cursor:
            check()
            if len(rows) == MAX_TABLE_ROWS or any(isinstance(value, bytes) for value in row):
                raise Denied('SQLite results exceed the row bound or include binary cells')
            size += len(encode_json(row, limit))
            if size > limit:
                raise Denied('SQLite results exceed the artifact size')
            rows.append(row)
        return encode_json(table_object(columns, rows), limit)
    except (sqlite3.Error, OverflowError):
        if stopped is not None:
            raise stopped
        raise Denied('SQLite could not complete this bounded read-only query') from None
    finally:
        db.close()
