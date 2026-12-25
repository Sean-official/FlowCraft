"""Review declared business constraints on verified material before executing a node."""

import json
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, localcontext

from flowcraft.artifacts.data_reconciliation import _index
from flowcraft.artifacts.data_transform import (
    DATA_TRANSFORM,
    _match,
    parse_table_rules,
    read_data_table,
    transform_records,
)
from flowcraft.artifacts.json_selection import JSON_SELECT, parse_selection, select_json
from flowcraft.artifacts.tables import matching_columns, resolve_column
from flowcraft.artifacts.tabular_records import parse_json, read_tabular_records
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.purpose.goal_contracts import GOAL_TOOLS, safe_goal_text
from flowcraft.workflows.replanning.table_trials import trial_check


def _label(value, fallback):
    if 0 < len(value) <= 48 and value == value.strip() and safe_goal_text(value):
        return f'「{value}」'
    return fallback


def _safe_settings(value):
    if isinstance(value, str):
        return safe_goal_text(value)
    if isinstance(value, dict):
        return all(_safe_settings(key) and _safe_settings(item) for key, item in value.items())
    if isinstance(value, (list, tuple)):
        return all(map(_safe_settings, value))
    return True


def _encode(settings, limit):
    if not _safe_settings(settings):
        return None
    encoded = json.dumps(settings, ensure_ascii=False, allow_nan=False, separators=(',', ':'))
    return encoded if len(encoded) <= limit else None


def _attempt(work, check):
    """A failed local computation may decline a repair, but cannot swallow a control failure."""
    interrupted = None

    def check_trial():
        nonlocal interrupted
        try:
            check()
        except Exception as error:
            interrupted = error
            raise

    try:
        result = work(trial_check(check_trial))
    except (Conflict, Denied, ValueError, OverflowError):
        if interrupted is not None:
            raise interrupted
        return None
    check()
    return result


def _same_column(columns, actual, intended):
    if actual == intended:
        return True
    matches = matching_columns(columns, intended)
    return len(matches) == 1 and matching_columns(columns, actual) == matches


@dataclass(frozen=True)
class _Problem:
    goal: dict
    expected: str
    actual: str
    slot: int | None = None


def _expectation(goal):
    column = _label(goal['column'], '目标列')
    if goal['kind'] == 'filter_eq':
        return f'筛选{column}等于{_label(goal["value"], "指定值")}的记录'
    return f'按{column}求和'


def _filter_problem(columns, rules, goal, expected):
    related = [i for i, item in enumerate(rules.where) if _same_column(columns, item.column, goal['column'])]
    value = goal['value']
    if any(rules.where[i].op == 'eq' and rules.where[i].value == value for i in related):
        try:
            if all(_match({rules.where[i].column: value}, rules.where[i]) for i in related):
                return None
        except ValueError:
            pass
        return _Problem(goal, expected, '目标列存在相互冲突的筛选条件')
    if len(related) > 1:
        return _Problem(goal, expected, '目标列存在多项筛选条件，需核对取值和运算方式')
    if len(related) == 1:
        (index,) = related
        criterion = rules.where[index]
        difference = '不同的等值条件' if criterion.op == 'eq' else '非等值条件'
        actual = f'{_label(criterion.column, "目标列")}当前使用了{difference}'
        return _Problem(goal, expected, actual, index)
    if not rules.where:
        return _Problem(goal, expected, '当前没有设置筛选条件', 0)
    if len(rules.where) == 1:
        # An independent predicate is still part of the task. Its presence is not
        # evidence of a mistaken column binding, even when it is the only one.
        actual = f'已按{_label(rules.where[0].column, "其他列")}筛选，还缺少目标条件'
        return _Problem(goal, expected, actual, len(rules.where))
    return _Problem(goal, expected, '当前存在多项其他筛选条件，尚未设置目标列的等值筛选')


def _sum_visible(columns, rules, measures):
    if rules.limit == 0:
        return False
    if rules.select is None:
        return True
    # Group keys are resolved source headers. The names of measures and ratios are output headers.
    output_columns = [
        matches[0] if len(matches := matching_columns(columns, name)) == 1 else name for name in rules.group.by
    ]
    output_columns.extend(measure.name for measure in rules.group.measures)
    output_columns.extend(ratio.name for ratio in rules.ratios)
    return any(
        matching_columns(output_columns, name) == [measure.name] for name in rules.select for measure in measures
    )


def _sum_problem(columns, rules, goal, expected):
    measures = rules.group.measures if rules.group else ()
    sums = [i for i, item in enumerate(measures) if item.operation == 'sum']
    matching = [measures[i] for i in sums if _same_column(columns, measures[i].column, goal['column'])]
    if matching:
        if _sum_visible(columns, rules, matching):
            return None
        return _Problem(goal, expected, '目标合计没有保留在输出表中')
    other_statistics = [measure for measure in measures if measure.operation in {'avg', 'max', 'min'}]
    if other_statistics:
        if len(measures) == 1:
            measure = other_statistics[0]
            label = {'avg': '平均值', 'max': '最大值', 'min': '最小值'}[measure.operation]
            actual = f'当前计算{_label(measure.column, "目标列")}的{label}，尚未按目标列求和'
        else:
            actual = '现有多项汇总包含平均值、最大值或最小值等其他指标，尚未按目标列求和'
        return _Problem(goal, expected, actual)
    if len(sums) == 1:
        (index,) = sums
        original = measures[index]
        actual = f'当前对{_label(original.column, "其他列")}求和'
        if (
            original.column.casefold() in original.name.casefold()
            and goal['column'].casefold() not in original.name.casefold()
        ):
            return _Problem(goal, expected, actual + '，请同时核对合计列的名称')
        return _Problem(goal, expected, actual, index)
    if not sums and len(measures) == 1 and measures[0].operation == 'count':
        return _Problem(goal, expected, '当前汇总采用行数计数', 0)
    actual = '当前没有设置汇总' if not measures else '现有多项汇总均未按目标列求和'
    return _Problem(goal, expected, actual)


def _problems(columns, rules, checks):
    problems = []
    for goal in checks:
        expected = _expectation(goal)
        matches = matching_columns(columns, goal['column'])
        if len(matches) != 1:
            actual = '来源表格中目标列名称存在歧义' if matches else '来源表格中未找到目标列'
            problem = _Problem(goal, expected, actual)
        elif goal['kind'] == 'filter_eq':
            problem = _filter_problem(columns, rules, goal, expected)
        else:
            problem = _sum_problem(columns, rules, goal, expected)
        if problem is not None:
            problems.append(problem)
    return problems


def _row_uses(settings):
    return (
        [item['column'] for item in settings.get('where', ())]
        + list(settings.get('distinct_by') or ())
        + list(settings['group'].get('by', ()))
    )


def _replace_rules(columns, settings, problems):
    candidate = deepcopy(settings)
    old_sum_column = None
    for problem in problems:
        goal = problem.goal
        if goal['kind'] == 'filter_eq':
            where = candidate.setdefault('where', [])
            criterion = {'column': goal['column'], 'op': 'eq', 'value': goal['value']}
            if problem.slot == len(where):
                where.append(criterion)
            else:
                where[problem.slot] = criterion
        else:
            # Preserve the output column name and the rest of the grouping contract.
            measure = candidate['group']['measures'][problem.slot]
            old_sum_column = measure.get('column')
            measure.update(operation='sum', column=goal['column'])
    if old_sum_column is not None:
        used = _row_uses(candidate) + [
            item['column'] for item in candidate['group']['measures'] if item.get('column') is not None
        ]
        if not any(_same_column(columns, name, old_sum_column) for name in used):
            # The replaced sum was the last source operation on its former operand.
            types = candidate.get('types', {})
            for name, kind in tuple(types.items()):
                if kind == 'number' and _same_column(columns, name, old_sum_column):
                    del types[name]
    return candidate


def _numeric_sum_rules(columns, candidate, problems):
    """Add a needed conversion only if it cannot change an independent source operation."""
    sum_problem = next((item for item in problems if item.goal['kind'] == 'sum'), None)
    if sum_problem is None:
        return None
    column = sum_problem.goal['column']
    if any(_same_column(columns, name, column) for name in _row_uses(candidate)):
        return None
    types = candidate.get('types', {})
    keys = [name for name in types if _same_column(columns, name, column)]
    if len(keys) > 1 or keys and types[keys[0]] == 'number':
        return None
    revised = deepcopy(candidate)
    revised.setdefault('types', {})[keys[0] if keys else column] = 'number'
    date_order = revised.get('date_order', {})
    for name in tuple(date_order):
        if _same_column(columns, name, column):
            del date_order[name]
    return revised


def _sum_summary(output, settings, slot):
    grouping = settings['group']
    grouped = bool(grouping.get('by'))
    measure = grouping['measures'][slot]
    if (measure['operation'] not in {'count', 'sum'} or measure['name'] not in output.columns
            or not output.rows or grouped and settings.get('limit') is not None):
        return f'输出 {len(output.rows)} 组'
    position = output.columns.index(measure['name'])
    with localcontext() as context:
        # Sum the verified output subtotals exactly, including all supported table magnitudes.
        context.prec = 700
        total = sum((Decimal(str(row[position])) for row in output.rows), Decimal(0))
        number = (
            str(int(total))
            if total == total.to_integral_value() and abs(total) < 10**15
            else str(total.normalize())
        )
    if len(number) > 48:
        return f'输出 {len(output.rows)} 组'
    label = '合计' if measure['operation'] == 'sum' else '计数'
    return f'{label} {number} · {len(output.rows)} 组' if grouped else f'{label} {number}'


def _transform_trial(table, settings, raw, problems, *, max_bytes, check):
    def summarize(check_trial):
        result = transform_records(table, rules=raw, max_bytes=max_bytes, check=check_trial)
        output = read_tabular_records(result)
        facts = []
        for problem in problems:
            if problem.goal['kind'] == 'filter_eq':
                # Count only the filtering stage. Grouping, distinct and limits can conceal its size.
                prefix = {key: settings[key] for key in ('types', 'date_order', 'where') if key in settings}
                prefix['group'] = {'measures': [{'operation': 'count', 'name': 'rows'}]}
                filtered = transform_records(
                    table, rules=json.dumps(prefix, ensure_ascii=False), max_bytes=max_bytes, check=check_trial
                )
                facts.append(f'保留 {read_tabular_records(filtered).rows[0][0]} 行')
            else:
                facts.append(_sum_summary(output, settings, problem.slot))
        return '，'.join(facts)

    return _attempt(summarize, check)


def _review_transform(arguments, checks, *, load, max_bytes, check):
    suffix, raw = load('source')
    table = read_data_table(suffix, raw, arguments.get('record_mapping'), record_group_max_bytes=max_bytes)
    check()
    raw_rules = arguments.get('rules', '{}')
    rules = parse_table_rules(raw_rules)
    problems = _problems(table.columns, rules, checks)
    if not problems:
        return None
    issue = {
        'kind': problems[0].goal['kind'],
        'expected': '。'.join(item.expected for item in problems),
        'actual': '。'.join(item.actual for item in problems),
    }
    if len(problems) > 1:
        issue['kinds'] = [item.goal['kind'] for item in problems]
    if any(item.slot is None for item in problems):
        return issue

    settings = parse_json(raw_rules)
    before = _transform_trial(table, settings, raw_rules, problems, max_bytes=max_bytes, check=check)
    if before is None:
        return issue
    candidate = _replace_rules(table.columns, settings, problems)
    for replacement in (candidate, _numeric_sum_rules(table.columns, candidate, problems)):
        if replacement is None or (encoded := _encode(replacement, 8192)) is None:
            continue
        try:
            revised = parse_table_rules(encoded)
        except Denied:
            continue
        if _problems(table.columns, revised, checks):
            continue
        after = _transform_trial(table, replacement, encoded, problems, max_bytes=max_bytes, check=check)
        if after is not None:
            issue.update(patch={'rules': encoded}, before=before, after=after)
            break
    return issue


def _selection_label(parts):
    if not parts:
        return '整个 JSON 对象或数组'
    if len(parts) > 4 or any(isinstance(part, str) and _label(part, '') == '' for part in parts):
        return '指定的 JSON 对象或数组'
    return '中的'.join(_label(part, '') if isinstance(part, str) else f'第 {part + 1} 项' for part in parts)


def _selection_trial(raw, parts, *, max_bytes, check):
    def summarize(check_trial):
        output = select_json(raw, parts, max_bytes=max_bytes, check=check_trial)
        value = parse_json(output, exact_numbers=True)
        return f'对象含 {len(value)} 个字段' if isinstance(value, dict) else f'数组含 {len(value)} 项'

    return _attempt(summarize, check)


def _review_selection(arguments, goal, *, load, max_bytes, check):
    suffix, raw = load('source')
    check()
    if suffix != '.json':
        raise tagged(Denied('JSON selection requires a JSON source'), 'INPUT_FORMAT', field='source')
    current = parse_selection(arguments['selection'])
    required = parse_selection(json.dumps(goal['path'], ensure_ascii=True))
    if current == required:
        if _selection_trial(raw, current, max_bytes=max_bytes, check=check) is not None:
            return None
        return {
            'kind': 'selection',
            'expected': f'选择{_selection_label(required)}',
            'actual': '当前材料中无法提取这个对象或列表，请核对路径与来源',
        }
    expected_label, current_label = _selection_label(required), _selection_label(current)
    actual = (
        f'当前选择{current_label}' if current_label != expected_label else '当前 JSON 选择条件与目标区段不一致'
    )
    issue = {'kind': 'selection', 'expected': f'选择{expected_label}', 'actual': actual}
    encoded = _encode(required, 4096)
    if encoded is None:
        return issue
    before = _selection_trial(raw, current, max_bytes=max_bytes, check=check)
    if before is None:
        return issue
    after = _selection_trial(raw, required, max_bytes=max_bytes, check=check)
    if after is not None:
        issue.update(patch={'selection': encoded}, before=before, after=after)
    return issue


def _review_join(arguments, goal, *, load, check):
    left_suffix, left_raw = load('source')
    right_suffix, right_raw = load('second_source')
    left = read_data_table(left_suffix, left_raw, arguments.get('record_mapping'), require_cached_values=True)
    right = read_data_table(right_suffix, right_raw, arguments.get('second_mapping'), require_cached_values=True)
    # A record identifier and a foreign key answer different questions. Many
    # distinct assignments may legitimately name the very same course.
    identity = goal.get('row_id')
    expected = '左表每行恰好匹配右表一行'
    id_issues = {}
    reasons = []
    if identity:
        expected += f'，且{_label(identity, "记录编号")}非空且唯一'
        if len(matching_columns(left.columns, identity)) != 1:
            return {
                'kind': 'match_once',
                'expected': expected,
                'total': len(left.rows),
                'actual': '左表缺少指定的记录编号列或列名不唯一',
            }
        position = left.columns.index(resolve_column(left.columns, identity))
        groups = [
            hits
            for (_, key), hits in _index(left.rows, position).items()
            if not isinstance(key, str) or key.strip()
        ]
        present = sum(map(len, groups))
        missing_ids = len(left.rows) - present
        repeated_ids = sum(len(hits) > 1 for hits in groups)
        if missing_ids:
            reasons.append(f'{missing_ids} 行缺少记录编号')
        if repeated_ids:
            reasons.append(f'{repeated_ids} 个记录编号重复')
        id_issues = {'missing_ids': missing_ids, 'repeated_ids': repeated_ids}
        check()
    if (
        len(matching_columns(left.columns, arguments['left_key'])) != 1
        or len(matching_columns(right.columns, arguments['right_key'])) != 1
    ):
        return {
            'kind': 'match_once',
            'expected': expected,
            'actual': '无法唯一确定两张表的匹配列，请核对列名',
            'total': len(left.rows),
        }
    left_pos = left.columns.index(resolve_column(left.columns, arguments['left_key']))
    right_pos = right.columns.index(resolve_column(right.columns, arguments['right_key']))
    right_index = _index(right.rows, right_pos)
    missing = multiple = 0
    check_row = trial_check(check)
    for row in left.rows:
        check_row()
        value = row[left_pos]
        count = len(right_index.get((isinstance(value, bool), value), ()))
        missing += count == 0
        multiple += count > 1
    check()
    if missing or multiple:
        reasons.append(f'有 {missing} 行未匹配，{multiple} 行匹配多条')
    if reasons:
        return {
            'kind': 'match_once',
            'expected': expected,
            'actual': '，'.join(reasons),
            'missing': missing,
            'multiple': multiple,
            'total': len(left.rows),
            **id_issues,
        }
    return None


def review_goals(tool: str, arguments: dict, checks: list[dict], *, load, max_bytes: int, check) -> dict | None:
    """Return the first business conflict and a proven parameter-only repair when available."""
    if not checks:
        return None
    kinds = {goal['kind'] for goal in checks}
    if any(GOAL_TOOLS.get(k) != tool for k in kinds) or len(kinds) != len(checks):
        raise ValueError('Goal checks do not match the registered operation')
    check()
    if tool == DATA_TRANSFORM:
        return _review_transform(arguments, checks, load=load, max_bytes=max_bytes, check=check)
    if tool == JSON_SELECT:
        return _review_selection(arguments, checks[0], load=load, max_bytes=max_bytes, check=check)
    return _review_join(arguments, checks[0], load=load, check=check)
