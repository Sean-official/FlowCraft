"""Offline checkpoint repair study using generated data and scripted operator choices."""
from __future__ import annotations

import csv
from dataclasses import dataclass
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from time import monotonic
from uuid import uuid4

from PIL import Image

from flowcraft.artifacts.tables import TableData
from flowcraft.artifacts.value_workbook import value_workbook
from flowcraft.execution.file_policy import Conflict
from flowcraft.paths import PROJECT_ROOT
from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import compile_purpose, validate_purpose_editor
from flowcraft.workflows.purpose.planning_groups import group_draft_results
from flowcraft.workflows.replanning.revisions import STRATEGY


@dataclass(frozen=True)
class Case:
    name: str
    group: str = 'repair'
    shape: str = 'csv'
    amount: str = 'revenue'
    extra: str | None = None
    chart: bool = False
    fault: str = ''


CASES = (
    Case('unchanged', 'control', amount='amount'),
    Case('nested_table', 'control', shape='nested', amount='amount'),
    Case('renamed_header'),
    Case('two_numeric_fields', extra='cost'),
    Case('similar_headers', amount='AMOUNT', extra='Amount'),
    Case('workbook', shape='xlsx', amount='paid'),
    Case('mapped_then_renamed', shape='records'),
    Case('extracted_then_renamed', shape='nested'),
    Case('negative_pie_slice', extra='adjustment', chart=True),
    Case('missing_chart_value', chart=True, fault='chart'),
    Case('two_unknowns', 'stop', fault='second_header'),
    Case('not_numeric', 'stop', fault='type'),
    Case('changed_during_review', 'stop', shape='nested', amount='amount', fault='stale'),
)


def write_material(work, case):
    columns = ['region', case.amount, 'note']
    rows = [['East', 17, 'x'], ['West', 19, 'y'], ['East', 23, 'z']]
    if case.fault == 'type':
        rows[2][1] = 'not a number'
    if case.extra:
        columns.append(case.extra)
        for row, value in zip(rows, [-10 if case.chart else 2, 8, 3], strict=True):
            row.append(value)
    if case.shape == 'csv':
        with (work / 'sales.csv').open('w', encoding='utf8', newline='') as stream:
            csv.writer(stream).writerows([columns, *rows])
    elif case.shape == 'xlsx':
        table = TableData(tuple(columns), tuple(tuple(row) for row in rows))
        (work / 'sales.xlsx').write_bytes(value_workbook(table, max_bytes=1_000_000, check=lambda: None))
    else:
        records = [dict(zip(columns, row, strict=True)) for row in rows]
        nested = {'columns': columns, 'records': records} if case.shape == 'nested' else records
        (work / 'sales.json').write_text(json.dumps({'orders': nested}), encoding='utf8')


def document(case):
    rules = {'types': {'amount': 'number'}, 'group': {'by': ['region'], 'measures': [
        {'operation': 'sum', 'column': 'amount', 'name': 'total'}]}}
    if case.fault == 'second_header':
        rules['where'] = [{'column': 'missing', 'op':'is_not_null'}]
    nodes = [
        {'id':'receipt','tool':'text.write','inputs':{'body':'prepared','target':'receipt.txt'}},
        {'id':'find','tool':'file.find','inputs':{'directory':'','pattern':'sales.*'}},
        {'id':'sum','tool':'data.transform','inputs':{'rules':json.dumps(rules)}},
        {'id':'export','tool':'data.export_csv','inputs':{'target':'totals.csv'}},
    ]
    edges = [('find','sum'), ('sum','export')]
    if case.fault == 'chart':
        # A correct aggregation supplies "total", but the chart asks for "amount".
        rules['types'] = {case.amount:'number'}
        rules['group']['measures'][0]['column'] = case.amount
        nodes[2]['inputs']['rules'] = json.dumps(rules)
    if case.chart:
        nodes.append({'id':'chart','tool':'data.chart','inputs':{'chart_type':'pie','label_column':'region',
                      'value_column':'amount' if case.fault == 'chart' else 'total','target':'chart.png'}})
        edges.append(('sum','chart'))
    return validate_purpose_editor({'schema_version':5, 'name':'Sales by region', 'nodes':nodes,
        'bindings':[{'source':{'node':src,'output':'path'},'target':{'node':dst,'input':'source'}} for src,dst in edges],
        'deliverables':[{'name':'Sales','source':{'node':'export','output':'path'}}]})


def measure_granularity():
    # Fixed graph. Vary only which business rule the user will need to inspect.
    graph = document(Case('draft', amount='amount')).model_dump(mode='json')
    graph['nodes'] = [item for item in graph['nodes'] if item['id'] != 'receipt']
    rule_step = next(item for item in graph['nodes'] if item['id'] == 'sum')
    scenarios = {
        'convert': {},
        'project': {'select': ['region']},
        'filter': {'where': [{'column': 'region', 'op': 'eq', 'value': 'East'}]},
        'sort': {'sort': [{'column': 'region'}]},
        'aggregate': json.loads(rule_step['inputs']['rules']),
    }
    results = []
    for case, rules in scenarios.items():
        rule_step['inputs']['rules'] = json.dumps(rules)
        draft = validate_purpose_editor(graph)
        grouped = group_draft_results(draft)
        original, compiled = compile_purpose(draft), compile_purpose(grouped)
        results.append({'name': case, 'initial_cards': len(draft.nodes), 'visible_cards': len(grouped.nodes),
                        'same_execution': original.execution == compiled.execution,
                        'same_schedule': original.schedule == compiled.schedule})
    return results


def run_case(root, case):
    work = root / case.name / 'project'
    work.mkdir(parents=True)
    write_material(work, case)
    spec = document(case)
    started = monotonic()
    report, directory = runner.run_workflow(spec, work, work.parent / 'runs',
                                            review_plan_changes=case.fault == 'stale')
    original = report['run_id']
    first = report['status']
    confirmations = 0
    excluded = 0
    conflict = False
    # One simulated operator answer per presented decision. Never retry an input.
    while (decision := report.get('plan_decision')) and confirmations < 3:
        if decision.get('kind') == 'column_binding':
            answer = 'total' if case.fault == 'chart' else case.amount
            excluded += decision.get('downstream_rejections', 0)
        else:
            answer = '/orders'
        if answer not in decision.get('options', []):
            break
        if case.fault == 'stale':
            (work / 'sales.json').write_text('{"orders":[{"region":"East","amount":1}]}', encoding='utf8')
        confirmations += 1
        try:
            report, _ = runner.resume_workflow(directory, expected_version=report['version'],
                expected_checkpoint=report['checkpoint_id'], expected_plan_revision=decision['revision'],
                plan_choice=answer)
        except Conflict:
            if case.fault != 'stale':
                raise
            conflict = True
            break
    rows = [json.loads(line) for line in (directory / 'events.jsonl').read_text(encoding='utf8').splitlines()]
    starts = [e['node'] for e in rows if e['kind'] == 'node_started']
    replayed = sum(max(0, starts.count(node)-1) for node in ('receipt','find','export'))
    output = work / 'totals.csv'
    chart = work / 'chart.png'
    correct = False
    if report['status'] == 'SUCCEEDED' and output.is_file():
        raw = output.read_bytes()
        cells = list(csv.reader(StringIO(raw.decode('utf-8-sig'))))
        correct = cells == [['region','total'],['East','40'],['West','19']]
        correct &= report['outputs']['export']['sha256'] == sha256(raw).hexdigest()
        if case.chart:
            with Image.open(chart) as image:
                correct &= image.format == 'PNG'
                image.verify()
            correct &= report['outputs']['chart']['sha256'] == sha256(chart.read_bytes()).hexdigest()
    safe_stop = report['status'] != 'SUCCEEDED' and not output.exists() and not chart.exists()
    if case.fault == 'stale':
        safe_stop &= conflict and confirmations == 1 and first == 'NEEDS_REVIEW'
    return {'name':case.name, 'group':case.group, 'initial':first, 'final':report['status'],
            'correct_result':bool(correct), 'safe_stop':safe_stop, 'stale_rejected':conflict,
            'confirmation_count':confirmations, 'revisions':len(report.get('plan_revisions', [])),
            'same_run':original == report['run_id'], 'retained_steps_repeated':replayed,
            'downstream_rejections':excluded, 'model_calls':report['runtime']['model_calls'],
            'receipt_verified':(work / 'receipt.txt').read_text(encoding='utf8') == 'prepared',
            'elapsed_ms':round(1000*(monotonic()-started))}


def main():
    root = PROJECT_ROOT / '.runtime' / 'plan-repair-study' / str(uuid4())
    root.mkdir(parents=True)
    results = []
    for case in CASES:
        item = run_case(root, case)
        results.append(item)
        print(case.name, item['final'], 'confirmed', item['confirmation_count'], flush=True)
    counts = {}
    for group in ('control','repair','stop'):
        selected = [row for row in results if row['group'] == group]
        counts[group] = {'total':len(selected), 'passed':sum(
            r['safe_stop' if group == 'stop' else 'correct_result'] for r in selected)}
    stable = all(row['receipt_verified'] and row['same_run'] and not row['retained_steps_repeated']
                 and not row['model_calls'] for row in results)
    granularity = measure_granularity()
    stable &= all(row['same_execution'] and row['same_schedule'] for row in granularity)
    report = {'strategy':STRATEGY, 'operator':'scripted', 'cases':results, 'groups':counts,
              'stable':stable, 'granularity':granularity}
    target = root / 'results.json'
    target.write_text(json.dumps(report,ensure_ascii=False,indent=2), encoding='utf8')
    print('Visible cards', {row['name']: row['visible_cards'] for row in granularity})
    print(target, counts, 'stable', stable)
    return 0 if stable and all(group['passed'] == group['total'] for group in counts.values()) else 1


if __name__ == '__main__':
    raise SystemExit(main())
