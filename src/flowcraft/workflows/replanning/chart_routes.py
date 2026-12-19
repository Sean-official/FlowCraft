"""An explicit change of presentation, with the data and the publication path frozen."""

import re

from flowcraft.artifacts.chart import bar_chart
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.replanning.scope import downstream, local_change_allowed
from flowcraft.workflows.replanning.table_routes import verified_input

BAR_CHART = 'chart.bar'
CHART_FAILURES = {'PIE_RENDERER_UNAVAILABLE', 'PIE_DATA_LIMIT'}


def as_bar_chart(spec, original):
    """Also used when rebuilding a revised execution after a restart."""
    if (
        original.tool != 'data.chart'
        or original.inputs.get('chart_type') != 'pie'
        or not isinstance(original.inputs.get('title', ''), str)
        or re.search(r'饼(?:状|形)?图|餅(?:狀|形)?圖|\bpie\b', original.inputs.get('title') or '', re.I)
    ):
        raise Conflict('The chart must allow a change of presentation')
    affected = downstream(spec, [original.id])
    if any(not local_change_allowed(step) for step in spec.nodes if step.id in affected):
        raise Conflict('A dependent step requires separate authorization')
    return original.model_copy(update={'inputs': {**original.inputs, 'chart_type': 'bar'}})


def trial_bar_chart(spec, original, source, args, *, max_bytes, check):
    if original.tool != 'data.chart' or args.get('chart_type') != 'pie':
        return None
    try:
        replacement = as_bar_chart(spec, original)
    except Conflict:
        return None
    raw = verified_input(source, args['expected_sha256'], max_bytes, check)
    # This renderer only draws and verifies PNG bytes in memory. Leave all
    # publication, collision checks and approvals to the regular execution.
    try:
        bar_chart(source.suffix.casefold(), raw, {**args, 'chart_type': 'bar'}, limit=max_bytes, check=check)
    except (Denied, ValueError, OSError):
        return None
    check()
    return replacement
