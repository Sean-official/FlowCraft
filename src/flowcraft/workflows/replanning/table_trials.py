"""Evaluate pure table operations along already bound data edges, in memory only."""
from time import monotonic

from flowcraft.artifacts.chart import chart_series
from flowcraft.artifacts.data_transform import DATA_EXPORT_CSV, DATA_TRANSFORM, export_csv, read_data_table, transform_records


CHART = 'data.chart'


def trial_path(spec, start):
    """Follow single-input native consumers. An ordering edge alone supplies no data."""
    if start.tool != DATA_TRANSFORM:
        return ()
    available = {start.id}
    seen = {start.id}
    steps = []
    while True:
        before = len(steps)
        for node in spec.nodes:
            if (node.id in seen or node.tool not in (DATA_TRANSFORM, DATA_EXPORT_CSV, CHART)
                    or node.inputs.get('record_mapping')):
                continue
            source = node.inputs.get('source')
            if not isinstance(source, dict) or source.get('node') not in available or source.get('output') != 'path':
                continue
            parent = source['node']
            if node.inputs.get('expected_sha256') != {'node': parent, 'output': 'sha256'}:
                continue
            if any(isinstance(value, dict) for key, value in node.inputs.items()
                   if key not in ('source', 'expected_sha256')):
                continue
            steps.append(node)
            seen.add(node.id)
            if node.tool != CHART:
                available.add(node.id)
        if len(steps) == before:
            return tuple(steps)


def trial_check(check):
    """Limit repeated database reads during pure computation. Always check at step boundaries."""
    next_check = 0.

    def check_row():
        nonlocal next_check
        now = monotonic()
        if now >= next_check:
            check()
            next_check = now + .05

    return check_row


def trial_dependents(steps, start, output, *, max_bytes, check):
    # Keep each output only for the duration of one candidate. Never materialize
    # paths, render charts or dispatch a tool on behalf of a preview.
    values = {start.id: ('.json', output)}
    check_row = trial_check(check)
    for node in steps:
        check()
        suffix, raw = values[node.inputs['source']['node']]
        if node.tool == DATA_EXPORT_CSV:
            values[node.id] = ('.csv', export_csv(suffix, raw, mapping=None, max_bytes=max_bytes, check=check_row))
        else:
            table = read_data_table(suffix, raw, None)
            if node.tool == DATA_TRANSFORM:
                content = transform_records(table, rules=node.inputs.get('rules', '{}'),
                                            max_bytes=max_bytes, check=check_row)
                values[node.id] = ('.json', content)
            elif node.tool == CHART:
                chart_series(table, node.inputs, check_row, pie=node.inputs.get('chart_type') == 'pie')
    check()
