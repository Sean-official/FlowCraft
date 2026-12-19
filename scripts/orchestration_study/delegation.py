"""Run the same v5 workflow with zero, selective, or unconditional material delegation.

Only the model is scripted. The controller, material grants, tools and exports are real.
"""

import json
from collections import Counter
from types import SimpleNamespace
from uuid import uuid4

from flowcraft.paths import PROJECT_ROOT
from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import validate_purpose_editor

from .cases import DOMAINS, LAYOUTS, example
from .policy import literal, resolve, table_paths
from .replay import document, prepare, score, step_starts

STRATEGIES = ('specialists', 'changed_only', 'rules')


def choose_workers(c, headers, paths, strategy):
    """Inspect only the schema. Each routed worker re-derives its own parameters."""
    fields = [f for f in headers if f in (c.status, c.alias)]
    tables = [p for p in paths if p and p[-1] == c.period]
    if len(fields) != 1 or len(tables) != 1:
        raise ValueError('Ambiguous materials require review')
    if strategy == 'rules':
        return []
    if strategy not in STRATEGIES:
        raise ValueError('Unknown policy')
    changed = {'filter': c.status not in fields, 'select': (c.period,) not in tables}
    return [key for key in changed if strategy == 'specialists' or changed[key]]


class ScriptedReader:
    settings = SimpleNamespace(api_key='offline', model='scripted-routing')

    def __init__(self, c):
        self.contract = c
        self.calls = []
        self.payload_bytes = 0

    def complete_json(self, prompt, *, trailing_prompt, **kwargs):
        raw = json.loads(prompt)['materials']
        (name,) = raw
        (tool,) = json.loads(trailing_prompt)['tools']
        value = raw[name]['content']
        c = self.contract
        if name == 'filter' and tool == 'data.transform':
            (field,) = [f for f in value['columns'] if f in (c.status, c.alias)]
            params = {'rules': {'where': [{'column': field, 'op': 'eq', 'value': c.required}]}}
        elif name == 'select' and tool == 'json.select':
            (path,) = [p for p in table_paths(value) if p and p[-1] == c.period]
            params = {'selection': list(path)}
        else:
            raise ValueError('Unexpected material or tool')
        self.calls.append(name)
        self.payload_bytes += len(prompt.encode('utf8'))
        return {
            'decision': {'action': 'call', 'tool': tool, 'material': name, 'parameters': params, 'finish': True}
        }, {}


def route_case(root, domain, layout, strategy):
    fixture = example(domain, layout)
    c = fixture.contract
    work = root / domain / layout / strategy / 'project'
    inputs = prepare(work, fixture)
    headers = tuple(fixture.records[0])
    paths = tuple(table_paths(fixture.catalog))
    workers = choose_workers(c, headers, paths, strategy)
    plan = resolve(c, headers, paths) if strategy == 'rules' else literal(c)
    spec = document(c, inputs, plan).model_dump(mode='json')
    grants = {
        'filter': ('table', f'从「{c.status}」或「{c.alias}」筛选「{c.required}」的行。'),
        'select': ('json', f'选择「{c.period}」的表。'),
    }
    for i, node in enumerate(spec['nodes']):
        key = node['id']
        if key not in workers:
            continue
        kind, task = grants[key]
        tool = node['tool']
        spec['nodes'][i] = {
            'id': key,
            'kind': 'content',
            'instruction': task,
            'inputs': {key: {'kind': kind, 'label': key, 'value': node['inputs']['source']}},
            'output': {'kind': 'json'},
            'agent': {'tools': [tool], 'initial_tools': [tool], 'max_tool_calls': 1, 'max_model_calls': 1},
        }
    reader = ScriptedReader(c)
    report, folder = runner.run_workflow(
        validate_purpose_editor(spec),
        work,
        work.parent / 'runs',
        content_authorized=bool(workers),
        content_gateway=reader,
    )
    if (
        score(fixture, work, report) != 'correct'
        or Counter(reader.calls) != Counter(workers)
        or len(reader.calls) != report['runtime']['model_calls']
    ):
        raise RuntimeError('Unexpected output or material call')
    return {
        'domain': domain,
        'layout': layout,
        'strategy': strategy,
        'steps': step_starts(folder),
        'calls': reader.calls,
        'material_prompt_bytes': reader.payload_bytes,
        'output_sha256': report['outputs']['publish']['sha256'],
    }


def main():
    root = PROJECT_ROOT / '.runtime/orchestration-study' / str(uuid4())
    root.mkdir(parents=True)
    print(root, flush=True)
    rows = []
    for domain in DOMAINS:
        for layout in LAYOUTS:
            group = [route_case(root, domain, layout, s) for s in STRATEGIES]
            if len({r['output_sha256'] for r in group}) != 1:
                raise RuntimeError('Policies produced different files')
            rows.extend(group)
            print(domain, layout, [len(r['calls']) for r in group], flush=True)
    summary = {}
    for strategy in STRATEGIES:
        group = [r for r in rows if r['strategy'] == strategy]
        summary[strategy] = {
            'correct': len(group),
            'scripted_calls': sum(len(r['calls']) for r in group),
            'steps': sum(len(r['steps']) for r in group),
            'material_prompt_bytes': sum(r['material_prompt_bytes'] for r in group),
        }
    study = {'mode': 'offline', 'model': 'scripted', 'results': summary, 'trials': rows}
    (root / 'routing.json').write_text(json.dumps(study, ensure_ascii=False, indent=2), encoding='utf8')
    print(summary)
    print(root / 'routing.json')


if __name__ == '__main__':
    main()
