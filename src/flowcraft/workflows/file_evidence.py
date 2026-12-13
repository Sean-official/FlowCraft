"""Search bound, fingerprinted files and reopen the returned locations."""
import json
from pathlib import Path

from flowcraft.artifacts.collections import FileCollection
from flowcraft.artifacts.documents import extract_document
from flowcraft.artifacts.store import read_verified_artifact
from flowcraft.artifacts.tables import read_table
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.material_evidence import MaterialIndex
from flowcraft.workspace.paths import workspace_file_path, workspace_path_parts


def _index(suffix, raw, digest, check):
    if suffix in {'.pdf', '.docx'}:
        content = json.loads(extract_document(suffix, raw, structured=True, check=check))
        if suffix == '.pdf':
            parts = []
            for page in content['pages']:
                text = page['text']
                parts.extend((f"page {page['page']}", start, text[start:start+512])
                             for start in range(0, max(1, len(text)), 512))
            return MaterialIndex(digest, parts)
        kind = 'json'
    elif suffix in {'.csv', '.xlsx'}:
        table = read_table(raw, suffix[1:])
        kind, content = 'table', {'columns': table.columns, 'rows': table.rows}
    else:
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            raise Denied('This file has no supported searchable text representation') from None
        if '\0' in text:
            raise Denied('This input contains binary data')
        kind, content = ('json', json.loads(text)) if suffix == '.json' else ('text', text)
    return MaterialIndex.for_material({'kind': kind, 'content': content}, {'sha256': digest}, include_small=True)


def _members(tools, source, raw, reference, *, expand_collection):
    if expand_collection and source.suffix.casefold() == '.json':
        value = json.loads(raw)
        if isinstance(value, dict) and value.get('kind') == 'workspace_files':
            group = FileCollection.model_validate(value)
            root = workspace_path_parts(group.root)
            seen = set()
            for item in group.files:
                parts = workspace_path_parts(item.path)
                if parts[:len(root)] != root or not parts or item.path.casefold() in seen:
                    raise Denied('Invalid or duplicate file collection entry')
                seen.add(item.path.casefold())
            if group.matched < len(seen) + len(group.unavailable):
                raise Denied('Invalid file collection counts')
            return [(item.path, item.model_dump(), None) for item in group.files], {
                'matched': group.matched, 'collected': len(group.files), 'unavailable': group.unavailable}
    return [(source.relative_to(tools.policy.root).as_posix(), reference, raw)], {'matched': 1, 'collected': 1}


def _member_index(tools, member):
    path, reference, raw = member
    if raw is None:
        member_path = workspace_file_path(tools.policy, workspace_path_parts(path))
        raw = read_verified_artifact(tools.policy, {**reference, 'path': str(member_path)})
    return _index(Path(path).suffix.casefold(), raw, reference['sha256'], tools.control.check)


def file_evidence(tools, tool, source, reference, raw, arguments):
    members, coverage = _members(tools, source, raw, reference, expand_collection=arguments.get('expand_collection') != 'no')
    lookup = {item[0]: item for item in members}
    limit = int(arguments['limit'])
    if locations := arguments.get('locations'):
        requested = json.loads(locations)
        if not isinstance(requested, list) or not 1 <= len(requested) <= 32:
            raise Denied('Expected up to 32 selected locations')
        results, indexes = [], {}
        for entry in requested:
            tools.control.check()
            if (not isinstance(entry, dict) or not isinstance(entry.get('path'), str)
                    or entry['path'] not in lookup or type(entry.get('segment')) != int or entry['segment'] < 0
                    or set(entry) - {'path', 'segment', 'sha256'}):
                raise Denied('Selected location must belong to the bound material')
            item = lookup[entry['path']]
            if 'sha256' in entry and entry['sha256'] != item[1]['sha256']:
                raise Conflict('Selected evidence points to another version')
            if item[0] not in indexes:
                indexes[item[0]] = _member_index(tools, item)
            result = indexes[item[0]].read(start=entry['segment'], limit=limit)
            results.append({'path': item[0], **result})
        return {'coverage': coverage, 'materials': results}

    first = int(arguments.get('start_file', 0))
    start = int(arguments.get('start', 0))
    query = arguments.get('query', '')
    matches, skipped = [], []
    cursor = None
    for number, member in enumerate(members[first:], first):
        tools.control.check()
        try:
            index = _member_index(tools, member)
        except (Denied, FileNotFoundError, UnicodeError, ValueError):
            if len(members) == 1 and coverage['matched'] == 1:
                raise
            skipped.append(member[0])
            continue
        page = index.read(start=start if number == first else 0, query=query, limit=limit-len(matches))
        matches.extend({'path': member[0], 'sha256': index.sha256, **part} for part in page['excerpts'])
        if page['next'] is not None:
            cursor = {'start_file': number, 'start': page['next']}
            break
    return {'coverage': coverage, 'matches': matches, 'unreadable': skipped, 'next': cursor}
