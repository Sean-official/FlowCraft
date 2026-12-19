"""Infer local table input routes from verified bytes after a decoding failure."""
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path

from flowcraft.artifacts.data_transform import (DATA_TOOLS, DATA_TRANSFORM, TableRules, parse_table_rules,
                                               read_data_table, transform_table)
from flowcraft.artifacts.json_selection import JSON_SELECT, parse_selection, select_json
from flowcraft.artifacts.json_tables import merged_table_candidate, scan_json_tables
from flowcraft.artifacts.tabular_records import parse_json
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.records import canonical
from flowcraft.workflows.definition import NodeSpec


MERGE_ALL = '合并全部'
SELECT_TABLE = 'select_table'
TABLE_TOOL_ALTERNATIVES = {DATA_TRANSFORM: JSON_SELECT}


@dataclass(frozen=True)
class TableRouteProposal:
    replacement: NodeSpec
    prerequisite: NodeSpec | None
    reason: str
    evidence_sha256: str
    option_method: str


@dataclass(frozen=True)
class TableRouteDecision:
    reason: str
    evidence_sha256: str
    option_methods: dict[str, str] = field(default_factory=dict)
    option_counts: dict[str, int] | None = None

    @property
    def options(self) -> tuple[str, ...]:
        return tuple(self.option_methods)


def _next_extraction_step_id(node_id, occupied_ids):
    used = {value.casefold() for value in occupied_ids}
    serial = 1
    while True:
        suffix = '_table' if serial == 1 else f'_table_{serial}'
        candidate = node_id[:48 - len(suffix)] + suffix
        if candidate.casefold() not in used:
            return candidate
        serial += 1


def can_replace_table_tool(node):
    return (node.tool in TABLE_TOOL_ALTERNATIVES and not node.inputs.get('record_mapping')
            and parse_table_rules(node.inputs.get('rules', '{}')) == TableRules())


def _selection_matches_identity_transform(raw, selection, *, max_bytes, check):
    """Compare JSON values independently of their formatting before offering the tool change."""
    try:
        selected = select_json(raw, parse_selection(selection), max_bytes=max_bytes, check=check)
        normalized = transform_table('.json', selected, mapping=None, rules='{}', max_bytes=max_bytes, check=check)
        return canonical(parse_json(selected)) == canonical(parse_json(normalized))
    except (ValueError, Denied):
        return False


def verified_input(source: Path, expected_sha256: str, max_bytes: int, check: Callable[[], None]) -> bytes:
    """Read the policy-bound input again when proposing or accepting a change."""
    check()
    with source.open('rb') as stream:
        raw = stream.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise tagged(Denied('Table exceeds the workspace file bound'), 'INPUT_TOO_LARGE', field='source')
    if sha256(raw).hexdigest() != expected_sha256:
        raise tagged(Conflict('Table changed before route inspection'), 'RESOURCE_CHANGED', field='source')
    return raw


def propose_table_route(
    node: NodeSpec, failure: dict, *, source: Path, expected_sha256: str, max_bytes: int,
    occupied_ids: Iterable[str], check: Callable[[], None],
    choice: str | None = None, review_plan_changes: bool = False, replace_tool: bool = True,
) -> TableRouteProposal | TableRouteDecision | None:
    """The caller supplies a policy-verified path and checks the run's side-effect state."""
    if (not isinstance(node, NodeSpec) or node.tool not in DATA_TOOLS or
            failure.get('code') != 'DATA_INPUT_INVALID' or failure.get('field') != 'source' or
            failure.get('node_id', node.id) != node.id or node.inputs.get('record_mapping') or
            source.suffix.casefold() != '.json'):
        return None
    raw = verified_input(source, expected_sha256, max_bytes, check)
    try:
        read_data_table('.json', raw, None)
    except Denied:
        pass
    else:
        return None  # A result validation error does not imply the input needs a different decoder.
    scan = scan_json_tables(raw, max_bytes=max_bytes, check=check)
    if scan is None:
        return None
    tables = scan.tables.copy()
    if not tables:
        return TableRouteDecision('无法从材料中核实完整的表格。请指定记录位置及字段，或补充结构一致的表格。',
                             expected_sha256, option_counts={} if review_plan_changes else None)
    if review_plan_changes:
        check()
        merged = merged_table_candidate(scan, raw, max_bytes=max_bytes)
        if merged:
            tables[MERGE_ALL] = merged
    # The root JSON pointer is empty, which the decision API reserves for no selection.
    if '' in tables:
        tables['文档根数组'] = tables.pop('')
    methods = {option: table.method for option, table in tables.items()}
    if replace_tool and can_replace_table_tool(node):
        for option, table in tables.items():
            if table.method == 'extract_table' and _selection_matches_identity_transform(
                    raw, table.parameter, max_bytes=max_bytes, check=check):
                methods[option] = SELECT_TABLE
    counts = {option: table.row_count for option, table in tables.items()} if review_plan_changes else None
    if choice is not None:
        table = tables.get(choice)
        if table is None:
            return TableRouteDecision('所选记录位置与当前材料不符，请从已核验的位置重新选择。', expected_sha256, methods, counts)
    elif len(tables) == 1 and not scan.incomplete:
        if review_plan_changes:
            return TableRouteDecision('原步骤无法直接读取这份材料。已核实一处可用的表格，请确认调整后再继续。',
                                 expected_sha256, methods, counts)
        choice, = tables
        table = tables[choice]
    else:
        reason = ('已核实多组字段相同的记录。请选择一组，或确认合并全部。' if MERGE_ALL in tables
                  else '材料含有多处可能的数据。请确认本次应处理哪张表。')
        return TableRouteDecision(reason, expected_sha256, methods, counts)

    inputs = dict(node.inputs)
    prerequisite = None
    option_method = methods[choice]
    if option_method == SELECT_TABLE:
        replacement = NodeSpec(id=node.id, tool=TABLE_TOOL_ALTERNATIVES[node.tool], inputs={
            'source': inputs['source'], 'expected_sha256': inputs['expected_sha256'],
            'selection': table.parameter, 'target': inputs['target'],
        })
        return TableRouteProposal(replacement, None, '已核对嵌套表的列顺序、完整记录和 JSON 值，改用提取操作交接同一张表。',
                                  expected_sha256, option_method)
    if table.method != 'extract_table':
        inputs['record_mapping'] = table.parameter
        reason = ('已核实各组记录的字段和值，按材料中的顺序合并全部记录。' if table.method == 'merge_tables'
                  else '已核对所有记录的字段和值，改用明确的字段映射读取同一份材料。')
    else:
        prefix = _next_extraction_step_id(node.id, occupied_ids)
        prerequisite = NodeSpec(id=prefix, tool=JSON_SELECT, inputs={
            'source': inputs['source'], 'expected_sha256': inputs['expected_sha256'],
            'selection': table.parameter, 'target': None,
        })
        inputs['source'] = {'node': prefix, 'output': 'path'}
        inputs['expected_sha256'] = {'node': prefix, 'output': 'sha256'}
        reason = '已核对嵌套表的列顺序和完整记录，先取出这张表，再按原要求处理。'
    return TableRouteProposal(node.model_copy(update={'inputs': inputs}), prerequisite, reason, expected_sha256, option_method)
