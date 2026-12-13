"""Select a bounded JSON object or array using literal field names and indices."""
from decimal import Decimal, InvalidOperation
import json
from typing import Annotated

from pydantic import Field, StrictInt, StrictStr, TypeAdapter

from flowcraft.artifacts.content import decode_text
from flowcraft.artifacts.tabular_records import parse_json
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Denied


JSON_SELECT = 'json.select'
Selection = Annotated[tuple[Annotated[StrictStr, Field(max_length=128)] |
                            Annotated[StrictInt, Field(ge=0, le=2**31 - 1)], ...], Field(max_length=16)]
_selection = TypeAdapter(Selection)


def parse_selection(raw):
    return _selection.validate_json(raw)


def _json_parts(value):
    if isinstance(value, Decimal):
        yield str(value)
    elif isinstance(value, (dict, list)):
        is_object = isinstance(value, dict)
        yield '{' if is_object else '['
        entries = value.items() if is_object else enumerate(value)
        for index, (key, child) in enumerate(entries):
            if index:
                yield ','
            if is_object:
                yield json.dumps(key, ensure_ascii=True)
                yield ':'
            yield from _json_parts(child)
        yield '}' if is_object else ']'
    else:
        yield json.dumps(value, ensure_ascii=True, allow_nan=False)


def select_json(raw, selection, *, max_bytes, check):
    try:
        check()
        value = parse_json(decode_text(raw), exact_numbers=True)
        for part in selection:
            if ((isinstance(value, dict) and isinstance(part, str))
                    or (isinstance(value, list) and type(part) is int)):
                value = value[part]
            else:
                raise ValueError
        if not isinstance(value, (dict, list)):
            raise ValueError
        encoded = bytearray()
        for index, piece in enumerate(_json_parts(value)):
            if index % 256 == 0:
                check()
            encoded.extend(piece.encode('ascii'))
            if len(encoded) >= max_bytes:
                raise tagged(Denied('The JSON selection exceeds the output size limit'), 'INPUT_TOO_LARGE')
        return bytes(encoded) + b'\n'
    except (ValueError, KeyError, IndexError, RecursionError, InvalidOperation):
        raise tagged(Denied('The selection must resolve to a readable JSON object or array'),
                     'JSON_SELECTION_INVALID') from None
