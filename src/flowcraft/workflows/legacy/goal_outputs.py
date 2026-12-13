"""Convert v3 Goal results to verified file-backed outputs."""
import csv
from io import StringIO
import json
import zipfile
import xml.etree.ElementTree as ET

from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.formats import format_from_path, image_format, infer_file_format, verify_format
from flowcraft.artifacts.store import read_verified_artifact, store_managed_output
from flowcraft.artifacts.tables import read_table, validate_table


def _prepare_value(definition, value, raw, hint):
    requested = definition.requested_format
    kind = definition.kind
    if kind == 'image':
        if raw is None:
            raise OutputFormatError('An image requires an observed image artifact')
        detected = image_format(raw)
        if requested and requested != detected:
            raise OutputFormatError('The decoded image differs from the requested format')
        return raw, detected, None
    if kind == 'table':
        format = requested or (hint if hint in {'csv', 'xlsx'} else 'xlsx' if raw and raw.startswith(b'PK') else 'csv')
        if raw is not None:
            return raw, format, read_table(raw, format)
        if format != 'csv' or not isinstance(value, dict) or set(value) != {'columns', 'rows'} or not isinstance(value['rows'], list):
            raise OutputFormatError('A table requires columns and rows for CSV, or an observed table artifact')
        table = validate_table(value['columns'], value['rows'])
        buffer = StringIO(newline='')
        writer = csv.writer(buffer, lineterminator='\r\n')
        writer.writerow(table.columns)
        writer.writerows(table.rows)
        raw = buffer.getvalue().encode('utf-8')
        return raw, format, read_table(raw, format)
    if raw is None:
        if kind == 'json':
            raw = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
        elif isinstance(value, str):
            raw = value.encode('utf-8')
        else:
            raise OutputFormatError('The output requires UTF-8 text or an observed artifact')
    if kind == 'json':
        format = 'json'
    elif kind == 'text':
        format = requested or (hint if hint in {'txt', 'md'} else 'txt')
    else:
        format = requested or (hint if hint != 'bin' else None) or infer_file_format(raw)
    verify_format(raw, format)
    return raw, format, None


def materialize_goal_output(policy, run_id, node_id, name, definition, value, *, source=None):
    raw = read_verified_artifact(policy, source) if source is not None else None
    hint = (source.get('format') or format_from_path(source['path'])) if source is not None else None
    try:
        content, format, table = _prepare_value(definition, value, raw, hint)
    except (UnicodeError, ValueError, OSError, RuntimeError, KeyError, RecursionError,
            ET.ParseError, zipfile.BadZipFile) as error:
        if isinstance(error, OutputFormatError):
            raise
        raise OutputFormatError('The result does not match its declared content or format') from None
    if len(content) > policy.max_bytes:
        raise OutputFormatError('The file-backed output exceeds the byte limit')
    sha256 = source['sha256'] if source is not None else None
    preview = table.preview(length=4) if table is not None else None
    return store_managed_output(policy, run_id, node_id, name, content, format, sha256=sha256, preview=preview)
