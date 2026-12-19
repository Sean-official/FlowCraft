"""Offline inputs and independent scoring. No task labels or answers enter the policy."""

from dataclasses import dataclass, replace

from .policy import Contract, Layout


@dataclass(frozen=True)
class Example:
    contract: Contract
    records: tuple[dict, ...]
    catalog: dict
    expected: dict[str, int] | None
    fault: str = ''


DOMAINS = {
    'courses': Contract(
        '作业编号',
        '课号',
        '课程代码',
        '课程',
        '提交状态',
        '进度',
        '待提交',
        '预计分钟',
        '已用分钟',
        '本学期',
        '上学期',
    ),
    'orders': Contract(
        '订单号',
        '门店编号',
        '编码',
        '门店',
        '结算状态',
        '付款标记',
        '已结算',
        '实收金额',
        '标价',
        '现有门店',
        '历史门店',
    ),
}
LAYOUTS = ('standard', 'renamed', 'nested', 'both')
CONTROLS = (*LAYOUTS, 'unused_duplicate', 'empty_selection')
KEY_ISSUES = ('missing_lookup', 'duplicate_lookup', 'balanced_loss', 'duplicate_record')
PLAN_ISSUES = ('wrong_filter', 'wrong_period', 'wrong_measure')
CASES = (*CONTROLS, *KEY_ISSUES, *PLAN_ISSUES, 'ambiguous', 'wrong_source')


def example(domain: str, case: str) -> Example:
    if case not in CASES:
        raise ValueError('Unknown experiment')
    c = DOMAINS[domain]
    if domain == 'courses':
        labels = ('操作系统', '数据库', '网络', '编译原理')
        amounts = (35, 15, 25, 10, 60)
        truth = {'操作系统': 50, '数据库': 25, '网络': 10}
    else:
        labels = ('城北店', '城东店', '河西店', '中央店')
        amounts = (72, 19, 38, 56, 120)
        truth = {'城北店': 91, '城东店': 38, '河西店': 56}
    status = c.alias if case in ('renamed', 'both') else c.status
    records = []
    for i, (key, amount) in enumerate(zip('AABCA', amounts, strict=True)):
        flag = c.required if i < 4 and case != 'empty_selection' else '其他'
        records.append(
            {c.row_id: f'R{i}', c.key: key, status: flag, c.metric: str(amount), c.alternative: str(amount + 9)}
        )
    lookup = [{c.reference: key, c.group: group} for key, group in zip('ABCD', labels, strict=True)]
    previous = [{**r, c.group: '旧' + r[c.group]} for r in lookup]
    if case in ('missing_lookup', 'balanced_loss'):
        lookup = [r for r in lookup if r[c.reference] != 'C']
    if case in ('duplicate_lookup', 'balanced_loss'):
        lookup.append(lookup[1].copy())
    if case == 'unused_duplicate':
        lookup.append(lookup[-1].copy())
    if case == 'duplicate_record':
        records.append(records[0].copy())
    if case == 'wrong_source':
        # The source was already mislabeled. No second registry is given to the verifier.
        lookup[1][c.group], lookup[2][c.group] = labels[2], labels[1]
    if case == 'ambiguous':
        for row in records:
            row[c.alias] = '其他' if row[status] == c.required else c.required
    catalog = {c.period: _table(lookup), c.other_period: _table(previous)}
    if case in ('nested', 'both'):
        catalog = {'资料': catalog}
    expected = None if case in (*KEY_ISSUES, 'ambiguous') else {} if case == 'empty_selection' else truth
    return Example(c, tuple(records), catalog, expected, case if case in PLAN_ISSUES else '')


def _table(items):
    return {'columns': list(items[0]), 'records': items}


def perturb(layout: Layout, e: Example):
    # A valid operation with the wrong business meaning, identical across all arms.
    if e.fault == 'wrong_filter':
        return replace(layout, value='其他')
    if e.fault == 'wrong_period':
        return replace(layout, path=(e.contract.other_period,))
    if e.fault == 'wrong_measure':
        return replace(layout, measure=e.contract.alternative)
    return layout
