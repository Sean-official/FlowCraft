"""Literal edits of a verified UTF-8 document; preserve bytes outside the edit."""
from codecs import BOM_UTF8
import re
import unicodedata

from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied


_LINE_BREAK = re.compile(r'\r\n|\r|\n')


def _match_span(source, literal, before=None, after=None):
    # Treat a logical line break the same way the workbench textarea does.
    searchable = source.replace('\r\n', '\n').replace('\r', '\n')
    needle = literal.replace('\r\n', '\n').replace('\r', '\n')
    left = (before or '').replace('\r\n','\n').replace('\r','\n')
    right = (after or '').replace('\r\n','\n').replace('\r','\n')
    pattern = left + needle + right
    position = searchable.find(pattern)
    if position < 0:
        raise tagged(Conflict('The source does not contain the requested literal and context'), 'TEXT_EDIT_NOT_FOUND', field='find')
    if searchable.find(pattern, position + 1) >= 0:
        raise tagged(Conflict('The source contains multiple matches'), 'TEXT_EDIT_AMBIGUOUS', field='find')
    start = position + len(left)
    end = start + len(needle)
    # Translate the normalized half-open interval to offsets in the original.
    for match in re.finditer('\r\n', source):
        if match.start() >= end:
            break
        if match.start() < start:
            start += 1
        end += 1
    return start, end


def _scope(source, heading, first, last):
    lines = source.splitlines(keepends=True)
    begin, end = 0, len(lines)
    if heading:
        key = lambda text: ' '.join(unicodedata.normalize('NFKC', text).casefold().split())
        headings = []
        fence = None
        for index, line in enumerate(lines):
            marker = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', line.rstrip('\r\n'))
            if fence is not None:
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = None
                continue
            if marker:
                fence = marker[1]
                continue
            match = re.fullmatch(r' {0,3}(#{1,6})[ \t]+(.+?)[ \t]*(?:\r\n|\r|\n)?', line)
            if match:
                headings.append((index, len(match[1]), key(re.sub(r'[ \t]+#+$', '', match[2]))))
        matched = [(index, depth) for index, depth, title in headings if title == key(heading)]
        if len(matched) != 1:
            code = 'TEXT_EDIT_AMBIGUOUS' if matched else 'TEXT_EDIT_NOT_FOUND'
            raise tagged(Conflict('Cannot uniquely locate the requested heading'), code, field='heading')
        begin, depth = matched[0]
        begin += 1
        end = next((i for i, level, _ in headings if i >= begin and level <= depth), end)
    if first or last:
        low, high = int(first or 1)-1, int(last) if last else len(lines)
        if not 0 <= low < high <= len(lines):
            raise tagged(Denied('Line range is outside the source'), 'INPUT_FORMAT', field='first_line')
        begin, end = max(begin, low), min(end, high)
        if begin >= end:
            raise tagged(Conflict('The selected line range misses the requested section'), 'TEXT_EDIT_NOT_FOUND')
    return sum(map(len, lines[:begin])), sum(map(len, lines[:end]))


def edit_text(raw, *, mode, find, body, max_bytes, heading=None, first_line=None, last_line=None,
              before=None, after=None):
    prefix = BOM_UTF8 if raw.startswith(BOM_UTF8) else b''
    try:
        source = raw[len(prefix):].decode('utf-8')
    except UnicodeDecodeError:
        raise tagged(Denied('Text editing needs a UTF-8 source'), 'INPUT_FORMAT', field='source') from None
    if '\0' in source:
        raise tagged(Denied('Binary content is not editable text'), 'INPUT_FORMAT', field='source')
    begin, boundary = _scope(source, heading, first_line, last_line) if heading or first_line or last_line else (0, len(source))
    if mode == 'replace':
        local_start, local_end = _match_span(source[begin:boundary], find, before, after)
        start, end = begin + local_start, begin + local_end
    else:
        start = end = boundary
    if '\r' in body or '\n' in body:
        # Use the next line break at the edit site. At EOF use the last one.
        following = _LINE_BREAK.search(source, start)
        if following:
            body = _LINE_BREAK.sub(following.group(), body)
        else:
            last = max(source.rfind('\n'), source.rfind('\r'))
            if last >= 0:
                newline = '\r\n' if source[max(0, last - 1):last + 1] == '\r\n' else source[last]
                body = _LINE_BREAK.sub(newline, body)
    result = prefix + (source[:start] + body + source[end:]).encode('utf-8')
    if len(result) > max_bytes:
        raise tagged(Denied('Edited text exceeds the workspace file limit'), 'INPUT_TOO_LARGE', field='body')
    return result
