"""Extract narrow verification requirements from operator-authored instructions."""

import re

from pydantic import TypeAdapter

from flowcraft.artifacts.data_transform import parse_table_rules
from flowcraft.artifacts.json_selection import parse_selection
from flowcraft.execution.file_policy import Denied
from flowcraft.workflows.purpose.definition import (
    ContentNodeSpec,
    FixedNodeSpec,
    PurposeNodeSpec,
    PurposeWorkflowInvalid,
)
from flowcraft.workflows.purpose.goal_contracts import GOAL_TOOLS, GoalText

_QUOTED = r'(?:「[^」\r\n]+」|『[^』\r\n]+』|“[^”\r\n]+”|"[^"\r\n]+"|`[^`\r\n]+`)'
_BARE = r'[\w\-]{1,64}?'
_TERM = rf'(?:{_QUOTED}|{_BARE})'
_TOKEN = re.compile(rf'{_QUOTED}|\[[^\]\r\n]{{1,2048}}\]|[，,。；;！!？?\n]')
_UNCERTAIN = re.compile(
    r'不要|不用|不必|不必须|不需要|不想|不按|不汇总|不筛选|不保留|不提取|不求和|'
    r'请勿|无需|无须|不要求|不应|不能|不得|不等于|不为|不是|并非|'
    r'排除|禁止|避免|忽略|跳过|可选|可以|如果|若|假如|可能|例如|比如|示例|是否|尝试|'
    r'视情况|至少|最多|不超过|不一定'
)
_ALTERNATIVE = re.compile(r'或者|或是|或|任选|二选一')
_END = r'(?=\s*(?:$|并(?:且|将|导出|生成|输出|保存)|然后|随后|再(?:导出|生成|输出|保存)))'
_FILTER = re.compile(
    rf'(?:只保留|仅保留|保留|筛选出|筛选)\s*(?P<column>{_TERM})\s*(?:列\s*)?'
    rf'(?:为|等于|=)\s*(?P<value>{_TERM})\s*(?P<rows>的(?:行|记录|数据|条目))?{_END}'
)
_GROUP_SUM = re.compile(
    rf'(?:按|按照)\s*{_TERM}\s*(?:分组\s*)?(?P<operation>汇总|合计|求和)\s*'
    rf'(?P<column>{_TERM})\s*(?P<suffix>列|总和|之和|的(?:总和|之和))?{_END}'
)
# “分组汇总” can also mean collecting items or counting them. Without a field
# marker or explicit arithmetic, accept only a quantity with an additive unit.
_UNIT = re.compile(r'(?:金额|费用|成本|收入|支出|时长|工时|秒数|分钟|小时|千克|公斤|公里|里程|字节)$')
_SUM = re.compile(
    rf'(?:对|把|将|计算|求)\s*(?P<column>{_TERM})\s*(?:列\s*)?'
    rf'(?:进行\s*)?(?:求和|合计|的总和|的和|之和|总和){_END}'
)
_ARRAY_PATH = re.compile(r'(?i)JSON\s*路径\s*(?:为|是|=|[:：])\s*(?P<path>\[[^\]\r\n]{1,2048}\])' + _END)
_FIELD_PATH = re.compile(
    rf'(?i)(?:从\s*JSON\s*中\s*(?:提取|选取)|(?:提取|选取)\s*JSON\s*(?:中的|里的|的))\s*'
    rf'(?P<field>{_QUOTED})\s*(?:字段|对象|数组|节点|记录|数据)?{_END}'
)
_MATCH_ONCE = re.compile(
    r'(?:左表|第一份表|第一张表)\s*(?:中|中的|的)?\s*每(?:一)?(?:条|行|个|项|笔)'
    r'(?:记录|数据|[^\s]{1,20}?)?\s*(?:都)?'
    r'(?:必须(?:且|并且)?(?:只能|仅能|仅可|恰好|正好)|必须在右表(?:中)?(?:恰好|正好)|恰好|正好)\s*'
    r'(?:在右表(?:中)?\s*)?匹配(?:到)?\s*(?:一|1)(?:条|行|个|项|笔|份|门)'
    r'(?:[^\s]{0,24})?' + _END
)
# A file name can disambiguate an otherwise open-ended noun. Do not infer
# the predicate from the model's proposed value, output label or step title.
_NAMED_FILTER = re.compile(
    r'从\s*(?P<name>[\w-]{1,48})\.(?:csv|xlsx)\s*(?:中|里)\s*'
    r'(?P<filter>(?:只保留|仅保留|筛选出|筛选).+?)的(?P=name)$', re.I
)
_NAMED_MATCH = re.compile(
    r'^(?:要求|请|确保|保证)?每(?:一)?(?:份|条|行|个|项|笔)(?P<name>[\w-]{1,32}?)'
    r'(?:都)?(?:必须且只能|恰好|正好|只)匹配(?:到)?(?:一|1)(?:条|行|个|项|笔|份|门)[\w-]{0,24}$'
)
_GOAL_TEXT = TypeAdapter(GoalText)
_BARE_ACTION = re.compile(
    r'和|与|及|然后|随后|并且|并(?:按|对|将|导出|生成|输出|保存|处理|汇总|筛选)|'
    r'再(?:导出|生成|输出|保存)|(?:导出|保存|输出|生成)(?:到|为|至)|到(?:Excel|Word|CSV|PDF)',
    re.I,
)


def _clauses(text):
    """Keep punctuation inside quoted names and literal JSON paths."""
    start = 0
    for match in _TOKEN.finditer(text):
        if match[0][0] in '「『“"`[':
            continue
        yield text[start : match.start()].strip()
        start = match.end()
    yield text[start:].strip()


def _outside_literals(clause):
    return _TOKEN.sub(lambda match: '' if match[0][0] in '「『“"`[' else match[0], clause)


def _valid_text(value):
    try:
        return _GOAL_TEXT.validate_python(value)
    except ValueError:
        return None


def _text(raw):
    if raw.startswith(('「', '『', '“', '"', '`')):
        return _valid_text(raw[1:-1])
    return None if _BARE_ACTION.search(raw) else _valid_text(raw)


def _filter_value(raw):
    # Quoted numerals are text. Bare numeric/boolean/null values have an
    # ambiguous type and cannot be expressed by this text-only declaration.
    if not raw.startswith(('「', '『', '“', '"', '`')) and re.fullmatch(
        r'(?i)[+-]?\d+(?:\.\d+)?|true|false|null|真|假|空|是|否', raw
    ):
        return None
    return _text(raw)


def explicit_goal_checks(text):
    """Recognize positive, concrete instructions without reading any plan values."""
    choices = {}
    clauses = tuple(_clauses(text))
    # A nearby alternative clause can qualify an otherwise positive phrase.
    if any(_ALTERNATIVE.search(_outside_literals(clause)) for clause in clauses):
        return ()

    def add(item):
        entries = choices.setdefault(item['kind'], [])
        if item not in entries:
            entries.append(item)

    for clause in clauses:
        if _UNCERTAIN.search(_outside_literals(clause)):
            continue
        for pattern in (_GROUP_SUM, _SUM):
            for match in pattern.finditer(clause):
                if (
                    pattern is _GROUP_SUM
                    and match['operation'] == '汇总'
                    and not match['suffix']
                    and not re.fullmatch(_QUOTED, match['column'])
                    and not _UNIT.search(match['column'])
                ):
                    continue
                if column := _text(match['column']):
                    add({'kind': 'sum', 'column': column})
        subject = _NAMED_FILTER.fullmatch(clause)
        filter_clause = subject['filter'] + '的行' if subject else clause
        for match in _FILTER.finditer(filter_clause):
            column, value = _text(match['column']), _filter_value(match['value'])
            if (
                column is not None
                and value is not None
                and (match['rows'] or match['value'].startswith(('「', '『', '“', '"', '`')))
            ):
                add({'kind': 'filter_eq', 'column': column, 'value': value})
        for match in _ARRAY_PATH.finditer(clause):
            try:
                path = parse_selection(match['path'])
            except ValueError:
                continue
            if path and all(type(part) is int or _valid_text(part) is not None for part in path):
                add({'kind': 'selection', 'path': list(path)})
        for match in _FIELD_PATH.finditer(clause):
            if field := _text(match['field']):
                add({'kind': 'selection', 'path': [field]})
        if _MATCH_ONCE.search(clause):
            add({'kind': 'match_once'})
    # The v5 contract admits one requirement per kind. Multiple distinct
    # declarations cannot be bound unambiguously by these narrow patterns.
    return tuple(items[0] for items in choices.values() if len(items) == 1)


def _steps(graph):
    for node in graph.nodes:
        if isinstance(node, PurposeNodeSpec) and node.subflow is not None:
            yield from ((node.id, step) for step in node.subflow.nodes if isinstance(step, FixedNodeSpec))
        elif isinstance(node, FixedNodeSpec):
            yield None, node


def _has_structure(step, kind):
    try:
        rules = parse_table_rules(step.inputs.get('rules', '{}'))
    except (Denied, TypeError):
        return False
    return bool(rules.group if kind == 'sum' else rules.where)


def _named_left_match(graph, instruction):
    """Require a unique left input with the exact name used in the operator's request."""
    names = [match['name'] for clause in _clauses(instruction) if (match := _NAMED_MATCH.fullmatch(clause))]
    if len(names) != 1 or _UNCERTAIN.search(instruction) or _ALTERNATIVE.search(instruction):
        return False
    joins = [(owner, step) for owner, step in _steps(graph) if step.tool == 'data.join']
    if len(joins) != 1:
        return False
    owner, join = joins[0]
    scope = graph if owner is None else next(node.subflow for node in graph.nodes if node.id == owner)
    steps = {step.id: step for step in scope.nodes if isinstance(step, FixedNodeSpec)}
    bindings = {(b.target.node, b.target.input): b.source.node for b in scope.bindings}

    def source_name(port):
        source = steps.get(bindings.get((join.id, port)))
        visited = set()
        while source and source.tool == 'data.transform' and source.id not in visited:
            visited.add(source.id)
            try:
                rules = parse_table_rules(source.inputs.get('rules', '{}'))
            except (Denied, TypeError):
                return None
            if rules.group or rules.distinct_by or rules.limit is not None:
                return None
            source = steps.get(bindings.get((source.id, 'source')))
        if source and source.tool == 'file.find':
            pattern = source.inputs.get('pattern')
            if isinstance(pattern, str) and pattern in instruction and re.fullmatch(r'[\w-]+\.(?:csv|xlsx)', pattern, re.I):
                return pattern.rsplit('.', 1)[0]
        return None

    left, right = source_name('source'), source_name('second_source')
    return left == names[0] and right is not None and right != left


_REVIEW_THEN = re.compile(
    r'(?:给我|让我|由我|等我|人工|手动|本人|我先|我来)\s*(?:单独|先|再次)?(?:核对|检查|确认|审核|审阅|复核|看一眼)'
    r'[^。！？\n]{0,28}?(?:再|才|之后|然后|随后|后)\s*(?P<action>导出|修改|替换|更新|写回|覆盖)'
)
_EXPORT_STEPS = frozenset({'data.export_csv', 'data.export_xlsx', 'word.compose', 'word.export_pdf'})
_EDIT_STEPS = frozenset({'text.edit', 'docx.update_text', 'xlsx.update_cells'})


def _review_target(graph, instruction):
    """Preset one stop only when the operator names a human review and a unique following action."""
    text = _outside_literals(instruction)
    matches = list(_REVIEW_THEN.finditer(text))
    if len(matches) != 1 or _UNCERTAIN.search(text) or _ALTERNATIVE.search(text):
        return None
    tools = _EXPORT_STEPS if matches[0]['action'] == '导出' else _EDIT_STEPS
    candidates = [(owner, node.id) for owner, node in _steps(graph) if node.tool in tools]
    if len(candidates) != 1:
        return None
    owner, step = candidates[0]
    scope = graph if owner is None else next(node.subflow for node in graph.nodes if node.id == owner)
    if any(binding.target.node == step for binding in scope.bindings) or any(edge.target == step for edge in scope.order):
        return owner, step
    return None


def _bind_requirements(graph, checks, review=None):
    assignments = {}
    steps = tuple(_steps(graph))
    for check in checks:
        kind = check['kind']
        candidates = [(owner, step) for owner, step in steps if step.tool == GOAL_TOOLS[kind]]
        if kind in ('sum', 'filter_eq') and len(candidates) > 1:
            candidates = [(owner, step) for owner, step in candidates if _has_structure(step, kind)]
        if len(candidates) != 1:
            continue
        owner, step = candidates[0]
        assignments.setdefault((owner, step.id), []).append(check)

    def bind(step, owner):
        if (owner, step.id) == review:
            step = step.model_copy(update={'suggest_pause_before': True})
        additions = assignments.get((owner, step.id))
        if not additions:
            return step
        data = step.model_dump(mode='json')
        existing = {item['kind']: item for item in data.get('goal_checks', ())}
        for check in additions:
            kind = check['kind']
            if kind in existing:
                if any(existing[kind].get(key) != value for key, value in check.items()):
                    raise PurposeWorkflowInvalid(
                        'GOAL_CHECK_CONFLICT', '已有业务要求不能由 AI 建议修改。', ('nodes',)
                    )
                continue  # A general match request cannot remove an existing record identifier.
            existing[kind] = check
        data['goal_checks'] = list(existing.values())
        return FixedNodeSpec.model_validate(data)

    nodes = []
    for node in graph.nodes:
        if isinstance(node, PurposeNodeSpec) and node.subflow is not None:
            subflow = node.subflow.model_copy(
                update={'nodes': tuple(bind(step, node.id) for step in node.subflow.nodes)}
            )
            nodes.append(node.model_copy(update={'subflow': subflow}))
        else:
            nodes.append(bind(node, None))
    return graph.model_copy(update={'nodes': tuple(nodes)})


def bind_explicit_goal_checks(graph, instruction):
    checks = explicit_goal_checks(instruction)
    if not any(c['kind'] == 'match_once' for c in checks) and _named_left_match(graph, instruction):
        checks = (*checks, {'kind': 'match_once'})
    review = _review_target(graph, instruction)
    return _bind_requirements(graph, checks, review) if checks or review else graph


def preserve_goal_checks(previous, proposal):
    """A regenerated subflow must keep already declared requirements and step identities."""
    if previous is None:
        return proposal
    checks = {step.id: step for step in previous.nodes
                if (isinstance(step, FixedNodeSpec) and (step.goal_checks or step.suggest_pause_before))
              or (isinstance(step, ContentNodeSpec) and step.agent and step.agent.dispatch)}
    if not checks:
        return proposal
    nodes = []
    for step in proposal.nodes:
        original = checks.pop(step.id, None)
        if isinstance(original, ContentNodeSpec):
            # Regenerating the surrounding graph cannot silently turn a schema-only
            # delegation into an operation that uploads entire documents.
            if not isinstance(step, ContentNodeSpec) or step.inputs.keys() != original.inputs.keys():
                raise PurposeWorkflowInvalid(
                    'GOAL_CHECK_CONFLICT', '请保留按需委派步骤及其材料输入。', ('subflow', 'nodes')
                )
            step = original
        elif original is not None:
            if not isinstance(step, FixedNodeSpec) or step.tool != original.tool:
                raise PurposeWorkflowInvalid(
                    'GOAL_CHECK_CONFLICT', '已有业务要求不能由 AI 建议删除。', ('subflow', 'nodes')
                )
            step = step.model_copy(update={'goal_checks': original.goal_checks,
                                           'suggest_pause_before': original.suggest_pause_before})
        nodes.append(step)
    if checks:
        raise PurposeWorkflowInvalid('GOAL_CHECK_CONFLICT', '已有业务要求的步骤必须保留。', ('subflow', 'nodes'))
    return proposal.model_copy(update={'nodes': tuple(nodes)})
