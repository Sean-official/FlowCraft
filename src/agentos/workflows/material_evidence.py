"""Addressable excerpts of an already authorized, verified material."""
from dataclasses import dataclass
import json


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _units(kind, content):
    if kind == 'table':
        yield 'columns', _json(content['columns'])
        for number, row in enumerate(content['rows'], 1):
            yield f'row {number}', _json(row)
    elif kind == 'text':
        for number, line in enumerate(content.splitlines(), 1):
            yield f'line {number}', line
    else:
        yield from _json_units(content, '')


def _json_units(value, pointer):
    if isinstance(value, dict) and any(isinstance(v, (dict, list)) for v in value.values()):
        for key, child in value.items():
            yield from _json_units(child, pointer + '/' + key.replace('~', '~0').replace('/', '~1'))
    elif isinstance(value, list) and value:
        for index, child in enumerate(value):
            yield from _json_units(child, f'{pointer}/{index}')
    else:
        yield pointer, _json(value)


def evidence_checkpoint(history):
    """Summarize confirmed observations, keeping the addresses needed to reread original evidence."""
    completed, unresolved = [], []
    for observation in history:
        if 'excerpts' in observation:
            item = {key: observation[key] for key in ('material', 'sha256', 'start', 'next')}
            item['locations'] = [{key: excerpt[key] for key in ('segment', 'locator', 'offset')}
                                 for excerpt in observation['excerpts']]
            completed.append(item)
            if not item['locations'] or item['next'] is not None:
                unresolved.append({'material': item['material'], 'next': item['next'],
                                   'reason': 'more_matches' if item['next'] is not None else 'no_match'})
        else:
            item = {key: value for key, value in observation.items() if key != 'preview'}
            completed.append(item)
            if item.get('status') == 'FAILED':
                unresolved.append(item)
    return {'completed': completed, 'unresolved': unresolved, 'pending': 'select_and_verify_delivery'}


@dataclass
class MaterialIndex:
    sha256: str
    parts: list

    @classmethod
    def for_material(cls, material, evidence, *, include_small=False):
        if 'content' not in material or (not include_small and evidence['size'] < 8192 and material['kind'] != 'table'):
            return None
        content = material['content']
        serialized = _json(content)
        if not include_small and len(serialized.encode('utf-8')) <= 8192:
            return None
        segments = []
        for locator, value in _units(material['kind'], content):
            offsets = range(0, max(len(value), 1), 512)
            segments.extend((locator, start, value[start:start+512]) for start in offsets)
            if len(segments) > 16384:
                # Dense arrays of tiny scalars stay bounded without discarding their tail.
                segments = [('document', start, serialized[start:start+512])
                            for start in range(0, len(serialized), 512)]
                break
        return cls(evidence['sha256'], segments)

    def read(self, *, start=0, query='', limit=3):
        needle = query.casefold()
        excerpts = []
        next_offset = None
        for index in range(start, len(self.parts)):
            locator, offset, value = self.parts[index]
            if needle and needle not in value.casefold() and needle not in locator.casefold():
                if index + 1 == len(self.parts):
                    continue
                other, position, following = self.parts[index + 1]
                if other != locator or position != offset + len(value):
                    continue
                extended = value + following[:len(query)]
                hit = extended.casefold().find(needle)
                if not 0 <= hit < len(value.casefold()):
                    continue
                value = extended
            if len(excerpts) == limit:
                next_offset = index
                break
            excerpts.append({'segment': index, 'locator': locator[:240], 'offset': offset, 'text': value})
        return {'sha256': self.sha256, 'total_segments': len(self.parts), 'start': start,
                'next': next_offset, 'excerpts': excerpts}
