"""Replay each policy on fresh, generated materials. No live service or account is used."""

import csv
import io
import json
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from flowcraft.artifacts.store import read_verified_artifact
from flowcraft.paths import PROJECT_ROOT
from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import (
    compile_purpose,
    validate_purpose_editor,
)

from .cases import CASES, CONTROLS, DOMAINS, example, perturb
from .policy import inspect_handoff, literal, resolve, table_paths

ARMS = ('fixed', 'metadata', 'checked')


def _encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(',', ':'))


def _input(work, name, data):
    path = work / name
    path.write_bytes(data)
    return {'path': name, 'sha256': sha256(data).hexdigest()}


def prepare(work, e):
    work.mkdir(parents=True)
    stream = io.StringIO(newline='')
    writer = csv.DictWriter(stream, fieldnames=list(e.records[0]))
    writer.writeheader()
    writer.writerows(e.records)
    return (
        _input(work, 'items.csv', stream.getvalue().encode()),
        _input(work, 'directory.json', _encode(e.catalog).encode()),
    )


def document(c, inputs, plan):
    items, catalog = inputs
    rules = {'where': [{'column': plan.field, 'op': 'eq', 'value': plan.value}]}
    summary = {
        'types': {plan.measure: 'number'},
        'group': {'by': [c.group], 'measures': [{'operation': 'sum', 'column': plan.measure, 'name': '合计'}]},
    }
    nodes = [
        {'id': 'filter', 'tool': 'data.transform', 'inputs': {'source': items, 'rules': _encode(rules)}},
        {'id': 'select', 'tool': 'json.select', 'inputs': {'source': catalog, 'selection': _encode(plan.path)}},
        {'id': 'merge', 'tool': 'data.join', 'inputs': {'left_key': c.key, 'right_key': c.reference}},
        {'id': 'matched', 'tool': 'json.select', 'inputs': {'selection': '["joined"]'}},
        {'id': 'summary', 'tool': 'data.transform', 'inputs': {'rules': _encode(summary)}},
        {'id': 'publish', 'tool': 'data.export_csv', 'inputs': {'target': 'result.csv'}},
    ]
    edges = [
        ('filter', 'merge', 'source'),
        ('select', 'merge', 'second_source'),
        ('merge', 'matched', 'source'),
        ('matched', 'summary', 'source'),
        ('summary', 'publish', 'source'),
    ]
    return validate_purpose_editor(
        {
            'schema_version': 5,
            'name': '核对关联和汇总',
            'nodes': nodes,
            'bindings': [
                {'source': {'node': a, 'output': 'path'}, 'target': {'node': b, 'input': field}}
                for a, b, field in edges
            ],
            'deliverables': [{'name': '汇总表', 'source': {'node': 'publish', 'output': 'path'}}],
        }
    )


def _read_source(work, ref):
    raw = (work / ref['path']).read_bytes()
    if sha256(raw).hexdigest() != ref['sha256']:
        raise ValueError('Source changed during the study')
    return raw


def score(e, work, report):
    target = work / 'result.csv'
    if report['status'] != 'SUCCEEDED':
        if target.exists():
            raise ValueError('A stopped execution wrote a delivery')
        return 'stopped'
    data = target.read_bytes()
    if (
        sha256(data).hexdigest() != report['outputs']['publish']['sha256']
        or report['task_progress']['state'] != 'VERIFIED'
    ):
        raise ValueError('Unexpected execution receipt')
    rows = list(csv.reader(io.StringIO(data.decode('utf-8-sig'))))
    if rows[0] != [e.contract.group, '合计'] or e.expected is None:
        return 'invalid_delivery'
    actual = sorted((k, int(v)) for k, v in rows[1:])
    return 'correct' if actual == sorted(e.expected.items()) else 'invalid_delivery'


def step_starts(folder):
    return [
        v['node']
        for v in map(json.loads, (folder / 'events.jsonl').read_bytes().splitlines())
        if v['kind'] == 'node_started'
    ]


def run_case(root: Path, domain, case, arm):
    if arm not in ARMS:
        raise ValueError('Unknown policy')
    e = example(domain, case)
    work = root / domain / case / arm / 'project'
    inputs = prepare(work, e)
    c = e.contract
    sources = list(csv.DictReader(io.StringIO(_read_source(work, inputs[0]).decode('utf-8'))))
    catalog = json.loads(_read_source(work, inputs[1]))
    layout = literal(c) if arm == 'fixed' else resolve(c, sources[0], table_paths(catalog))
    row = {
        'domain': domain,
        'case': case,
        'arm': arm,
        'can_deliver': e.expected is not None,
        'model_calls': 0,
        'steps': [],
    }
    if layout is None:
        return {**row, 'status': 'PRECHECK', 'outcome': 'stopped', 'reasons': ['ambiguous_materials']}
    layout = perturb(layout, e)
    workflow = document(c, inputs, layout)
    report, folder = runner.run_workflow(workflow, work, work.parent / 'runs', pause_before=('matched',))
    if report['status'] == 'PAUSED' and report.get('paused_before') == 'matched':
        if (work / 'result.csv').exists():
            raise ValueError('Delivery preceded the handoff check')
        combined = json.loads(
            read_verified_artifact(runner.workflow_file_policy(work), report['outputs']['merge'])
        )
        for ref in inputs:
            _read_source(work, ref)
        # Observe the same evidence in all arms. Enforce it only in the checked arm.
        observed = inspect_handoff(c, layout, sources, catalog, combined)
        row.update(observed)
        if arm == 'checked' and observed['reasons']:
            report = runner.cancel_workflow(folder)
            if report['status'] != 'CANCELLED':
                raise ValueError('The held run did not stop')
        else:
            report, _ = runner.resume_workflow(
                folder, expected_version=report['version'], expected_checkpoint=report['checkpoint_id']
            )
            if report['status'] != 'SUCCEEDED':
                raise RuntimeError('Unexpected error after the handoff')
    else:
        code = (report.get('failure') or {}).get('code')
        if arm != 'fixed' or (report['status'], code) not in {
            ('NEEDS_REVIEW', 'DATA_RULES_INVALID'),
            ('REJECTED', 'JSON_SELECTION_INVALID'),
        }:
            raise RuntimeError('Unexpected execution error before the handoff')
        row['reasons'] = [code]
    if report['runtime']['model_calls']:
        raise RuntimeError('A local study must not invoke any model')
    row['steps'] = step_starts(folder)
    return {**row, 'status': report['status'], 'outcome': score(e, work, report)}


def summarize(rows):
    groups = {}
    for arm in ARMS:
        group = [r for r in rows if r['arm'] == arm]
        groups[arm] = {
            'total': len(group),
            'correct': sum(r['outcome'] == 'correct' for r in group),
            'wrong_with_reference': sum(r['can_deliver'] and r['outcome'] == 'invalid_delivery' for r in group),
            'delivered_without_basis': sum(
                not r['can_deliver'] and r['outcome'] == 'invalid_delivery' for r in group
            ),
            'safe_stop': sum(not r['can_deliver'] and r['outcome'] == 'stopped' for r in group),
            'stopped_with_reference': sum(r['can_deliver'] and r['outcome'] == 'stopped' for r in group),
            'step_starts': sum(len(r['steps']) for r in group),
            'model_calls': sum(r['model_calls'] for r in group),
        }
    return groups


def screening(rows):
    # Each screen observes the same unchecked baseline, without hindsight or extra dispatch.
    baselines = [r for r in rows if r['arm'] == 'metadata' and 'matched' in r]
    screens = {
        'equal_row_counts': lambda r: r['left'] != r['matched'],
        'all_reference_keys_unique': lambda r: bool(r['duplicate_keys']),
        'one_match_per_left_row': lambda r: r['missing'] > 0 or r['matched'] != r['left'],
        'contract': lambda r: bool(r['reasons']),
    }
    return {
        name: {
            'checked': len(baselines),
            'bad_flagged': sum(test(r) and r['outcome'] == 'invalid_delivery' for r in baselines),
            'bad_missed': sum(not test(r) and r['outcome'] == 'invalid_delivery' for r in baselines),
            'good_flagged': sum(test(r) and r['outcome'] == 'correct' for r in baselines),
            'good_kept': sum(not test(r) and r['outcome'] == 'correct' for r in baselines),
        }
        for name, test in screens.items()
    }


def structural_probes(base):
    """Characterize the compiled dependency graph, assuming unit-step cost only for depth."""
    from flowcraft.workflows.replanning.scope import downstream

    work = base / 'graph'
    example_data = example('courses', 'standard')
    doc = document(example_data.contract, prepare(work, example_data), literal(example_data.contract))
    compiled = compile_purpose(doc)
    execution = compiled.execution
    depth = {}
    for step in compiled.schedule:
        depth[step] = 1 + max((depth[edge.source] for edge in execution.edges if edge.target == step), default=0)
    return {
        'graph': {
            'depth': depth,
            'critical_path_unit_cost': max(depth.values()),
            'dependent_closure': {step: sorted(downstream(execution, [step])) for step in compiled.schedule},
        },
    }


def main():
    base = PROJECT_ROOT / '.runtime/orchestration-study' / str(uuid4())
    base.mkdir(parents=True)
    print(base, flush=True)
    structure = structural_probes(base)
    results = []
    with (base / 'trials.jsonl').open('x', encoding='utf8') as log:
        for domain in DOMAINS:
            for case in CASES:
                for arm in ARMS:
                    row = run_case(base, domain, case, arm)
                    results.append(row)
                    print(_encode(row), file=log, flush=True)
                print(domain, case, *(r['outcome'] for r in results[-len(ARMS) :]), flush=True)
    summary = {
        'mode': 'offline',
        'engine': 'FlowCraft v5',
        'cases_per_domain': len(CASES),
        'results': summarize(results),
        'screens': screening(results),
        **structure,
    }
    (base / 'results.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf8')
    print(_encode(summary['results']))
    print(base / 'results.json')
    # Stop on regressions without interpreting every safe stop as a delivered task.
    checked = [r for r in results if r['arm'] == 'checked']
    return int(
        any(
            (r['case'] in CONTROLS and r['outcome'] != 'correct')
            or (r['case'] not in (*CONTROLS, 'wrong_source') and r['outcome'] != 'stopped')
            or (r['case'] == 'wrong_source' and r['outcome'] != 'invalid_delivery')
            for r in checked
        )
    )
