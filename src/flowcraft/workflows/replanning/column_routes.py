"""Repair one unresolved input column without rewriting a business calculation."""
from dataclasses import dataclass
import json
import re

from flowcraft.artifacts.chart import chart_series
from flowcraft.artifacts.data_transform import DATA_TRANSFORM, read_data_table, transform_records
from flowcraft.artifacts.tables import matching_columns
from flowcraft.artifacts.tabular_records import parse_json
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.definition import NodeSpec
from flowcraft.workflows.replanning.table_routes import verified_input
from flowcraft.workflows.replanning.table_trials import CHART, trial_check, trial_dependents, trial_path


COLUMN_BINDING = 'column_binding'
COLUMN_FAILURES = {'DATA_RULES_INVALID', 'TABLE_COLUMN_AMBIGUOUS', 'TABLE_COLUMN_MISSING'}


@dataclass(frozen=True)
class ColumnOptions:
    requested: str
    usage: str
    replacements: dict[str, NodeSpec]
    checked_steps: tuple[str, ...]
    downstream_rejections: int


def _displayable(name):
    # Only bounded source headers may leave the local trial. Never include cells.
    return (isinstance(name, str) and 0 < len(name) <= 120 and name == name.strip()
            and name.isprintable() and not re.search(r'(?i)sk-[\w-]{18,}|[0-9a-f]{48,}', name))


def _operands(tool, settings):
    """Yield slots, not substrings. Preserve literals, output names and derived references."""
    if tool == CHART:
        yield settings, 'label_column', '图表分类'
        yield settings, 'value_column', '图表数值'
        return
    for item in settings.get('where', ()):
        yield item, 'column', '筛选'
    for index, _ in enumerate(settings.get('distinct_by') or ()):
        yield settings['distinct_by'], index, '去重'
    if group := settings.get('group'):
        for item in group['measures']:
            if item.get('column') is not None:
                yield item, 'column', '汇总'
        # Sorting and ratios operate on grouped results at this point.
        return
    ratios = settings.get('ratios', ())
    for item in ratios:
        yield item, 'numerator', '计算比例'
        yield item, 'denominator', '计算比例'
    derived = [item['name'] for item in ratios]
    for item in settings.get('sort', ()):
        if not matching_columns(derived, item['column']):
            yield item, 'column', '排序'


def _settings(node):
    if node.inputs.get('record_mapping') is not None and not isinstance(node.inputs['record_mapping'], str):
        return None
    if node.tool == CHART:
        if (all(isinstance(node.inputs.get(k), str) for k in ('label_column', 'value_column'))
                and node.inputs.get('chart_type', 'bar') in ('bar', 'pie')):
            return dict(node.inputs)
    elif node.tool == DATA_TRANSFORM and isinstance(node.inputs.get('rules'), str):
        return parse_json(node.inputs['rules'])
    return None


def _references(tool, settings):
    # The same input may be converted and summed. Rebind all and only its uses.
    uses = {}
    for owner, key, purpose in _operands(tool, settings):
        uses.setdefault(owner[key], purpose)
    if tool == DATA_TRANSFORM:
        for name in (*settings.get('types', {}), *settings.get('date_order', {})):
            uses.setdefault(name, '类型转换')
        # A renamed projection or group key changes the contract with later nodes.
        fixed = (settings.get('group') or {}).get('by', ()) if settings.get('group') else settings.get('select')
        for name in fixed or ():
            uses.pop(name, None)
    return uses


def rebind_column(node, requested, selected):
    """The same narrow edit is reconstructed during journal replay."""
    settings = _settings(node)
    if (settings is None or not _displayable(requested) or not _displayable(selected)
            or requested == selected or requested not in _references(node.tool, settings)):
        raise Conflict('The input column change is outside the permitted operation')
    for owner, key, _ in _operands(node.tool, settings):
        if owner[key] == requested:
            owner[key] = selected
    if node.tool == CHART:
        inputs = settings
    else:
        for key in ('types', 'date_order'):
            mapping = settings.get(key, {})
            if requested in mapping:
                if selected in mapping:
                    raise Conflict('A column change would overwrite a conversion')
                settings[key] = {selected if k == requested else k: v for k, v in mapping.items()}
        encoded = json.dumps(settings, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
        if len(encoded) > 8192:
            raise Conflict('The revised rules exceed the tool limit')
        inputs = {**node.inputs, 'rules': encoded}
    return node.model_copy(update={'inputs': inputs})


def column_options(spec, node, *, source, expected_sha256, max_bytes, check):
    """Trial the real deterministic rules on the full verified table, without publishing."""
    settings = _settings(node)
    if settings is None:
        return None
    raw = verified_input(source, expected_sha256, max_bytes, check)
    table = read_data_table(source.suffix.casefold(), raw, node.inputs.get('record_mapping'),
                            require_cached_values=node.tool == CHART,
                            record_group_max_bytes=max_bytes if node.tool == DATA_TRANSFORM else None)
    uses = _references(node.tool, settings)
    missing = {name: matches for name in uses
               if len(matches := matching_columns(table.columns, name)) != 1}
    if len(missing) != 1:
        return None
    (requested, matches), = missing.items()
    if not _displayable(requested):
        return None
    candidates = {}
    following = trial_path(spec, node)
    check_row = trial_check(check)
    rejected = 0
    for name in matches or table.columns:
        check()
        if not _displayable(name):
            continue
        try:
            replacement = rebind_column(node, requested, name)
            if node.tool == CHART:
                chart_series(table, replacement.inputs, check_row, pie=node.inputs.get('chart_type') == 'pie')
            else:
                output = transform_records(table, rules=replacement.inputs['rules'], max_bytes=max_bytes, check=check_row)
        except (Conflict, Denied, ValueError):
            continue
        if following:
            try:
                trial_dependents(following, node, output, max_bytes=max_bytes, check=check)
            except (Conflict, Denied, ValueError):
                rejected += 1
                continue
        candidates[name] = replacement
    check()
    if candidates:
        return ColumnOptions(requested, uses[requested], candidates, tuple(step.id for step in following), rejected)
    return None


def project_column_revisions(workflow, revisions):
    """Expose just the revised parameter to the workbench, not the entire journal."""
    nodes = {item['id']: item for item in workflow['nodes']}
    result = []
    for row in revisions:
        if row.get('method') == COLUMN_BINDING and not row.get('superseded'):
            item = nodes.get(row['node_id'])
            if item is not None and item.get('tool') in (CHART, DATA_TRANSFORM):
                node = NodeSpec(id=item['id'], tool=item['tool'], inputs=item['inputs'])
                replacement = rebind_column(node, row['requested_column'], row['selected'])
                patch = {key: value for key, value in replacement.inputs.items()
                         if key in ('rules', 'label_column', 'value_column') and value != node.inputs.get(key)}
                row = {**row, 'parameter_patch': patch}
        result.append(row)
    return result
