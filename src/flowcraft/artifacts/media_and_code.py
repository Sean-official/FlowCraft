"""Offline transformations for a bound recording or source files."""
import ast
import difflib
from io import BytesIO
import json
import tomllib
import wave

from flowcraft.execution.file_policy import Conflict, Denied


def clip_wave(raw, start_ms, end_ms):
    try:
        with wave.open(BytesIO(raw)) as src:
            rate, channels, width = src.getframerate(), src.getnchannels(), src.getsampwidth()
            first, last = int(start_ms) * rate // 1000, int(end_ms) * rate // 1000
            if src.getcomptype() != 'NONE' or not 0 <= first < last <= src.getnframes():
                raise Denied('Choose a nonempty interval inside the PCM recording')
            src.setpos(first)
            samples = src.readframes(last - first)
            if len(samples) != (last - first) * channels * width:
                raise Denied('The declared audio frames are incomplete')
        target = BytesIO()
        with wave.open(target, 'wb') as dest:
            dest.setparams((channels, width, rate, 0, 'NONE','not compressed'))
            dest.writeframes(samples)
        result = target.getvalue()
        with wave.open(BytesIO(result)) as actual:
            if (actual.getnframes() != last-first or actual.readframes(last-first) != samples
                    or (actual.getframerate(),actual.getnchannels(),actual.getsampwidth()) != (rate,channels,width)):
                raise Conflict('Clipped recording differs from the selected samples')
        return result
    except (wave.Error, EOFError) as error:
        raise Denied('The bound input must be an uncompressed PCM WAV') from error


def source_text(raw):
    try:
        value = raw.decode('utf-8-sig')
    except UnicodeError as error:
        raise Denied('Select a UTF-8 source file') from error
    if '\x00' in value:
        raise Denied('Select a text source file')
    return value


def source_diff(before, after, limit, check):
    left, right = (source_text(value).splitlines(keepends=True) for value in (before, after))
    if max(len(left), len(right)) > 12000:
        raise Denied('Select smaller source files to compare')
    output = bytearray()
    for line in difflib.unified_diff(left, right, fromfile='before', tofile='after'):
        check()
        output.extend(line.encode('utf8'))
        if not line.endswith('\n'):
            output.extend(b'\n\\ No newline at end of file\n')
        if len(output) > limit:
            raise Denied('Source difference exceeds the output limit')
    return bytes(output)


def check_source(raw, check_id):
    text = source_text(raw)
    parsers = {'python.syntax':ast.parse, 'json.syntax':json.loads, 'toml.syntax':tomllib.loads}
    try:
        parsers[check_id](text)
        result = {'check':check_id,'passed':True}
    except (SyntaxError, ValueError, RecursionError) as error:
        result = {'check':check_id,'passed':False,'diagnostic':type(error).__name__,
                  'line':getattr(error,'lineno',None),'column':getattr(error,'offset',getattr(error,'colno',None))}
    return json.dumps(result, allow_nan=False).encode()
