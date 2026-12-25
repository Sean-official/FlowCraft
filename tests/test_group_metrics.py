import json

import pytest

from flowcraft.artifacts.data_transform import parse_table_rules, transform_table
from flowcraft.artifacts.tabular_records import read_tabular_records
from flowcraft.execution.file_policy import Denied
from flowcraft.workflows.purpose.goal_rules import review_goals


def _measure(operation, column='score'):
    measure = {'operation': operation, 'name': operation}
    if operation != 'count':
        measure['column'] = column
    return measure


def _rules(*operations, by=()):
    return {'types': {'score': 'number'}, 'group': {
        'by': list(by), 'measures': [_measure(operation) for operation in operations],
    }}


def _transform(raw, settings, suffix='.csv'):
    output = transform_table(
        suffix, raw, mapping=None, rules=json.dumps(settings), max_bytes=4096, check=lambda: None,
    )
    return read_tabular_records(output)


def _review(settings, column='score'):
    return review_goals(
        'data.transform', {'rules': json.dumps(settings)}, [{'kind': 'sum', 'column': column}],
        load=lambda _: ('.csv', b'class,score,other\nA,2,10\nA,6,20\nB,,40\n'),
        max_bytes=4096, check=lambda: None,
    )


def test_grouped_metrics_share_the_same_rows_and_ignore_null_values():
    settings = _rules('count', 'sum', 'avg', 'max', 'min', by=['class'])
    settings['sort'] = [{'column': 'max', 'direction': 'desc'}]
    raw = b'class,score\nA,2\nB,-3\nA,6\nC,\nA,\nB,-9\n'
    output = _transform(raw, settings)
    assert output.columns == ('class', 'count', 'sum', 'avg', 'max', 'min')
    assert output.rows == (('A', 3, 8, 4, 6, 2), ('B', 2, -12, -6, -3, -9), ('C', 1, 0, None, None, None))


def test_average_uses_exact_sum_then_rounded_table_precision():
    raw = b'class,score\nA,1e100\nA,1\nA,-1e100\nB,1.00000000000002\nB,1.00000000000003\nC,9e307\nC,9e307\n'
    output = _transform(raw, _rules('avg', by=['class']))
    assert output.rows == (('A', 0.333333333333333), ('B', 1.00000000000002), ('C', 9e307))


def test_empty_ungrouped_metrics_yield_one_row_but_no_group_keys_are_invented():
    raw = b'class,score\n'
    output = _transform(raw, _rules('count', 'sum', 'avg', 'max', 'min'))
    assert output.rows == ((0, 0, None, None, None),)
    assert _transform(raw, _rules('avg', 'max', 'min', by=['class'])).rows == ()


@pytest.mark.parametrize('operation', ['sum', 'avg', 'max', 'min'])
def test_numeric_metrics_require_a_column(operation):
    with pytest.raises(Denied):
        parse_table_rules(json.dumps({'group': {'measures': [{'operation': operation, 'name': 'value'}]}}))


def test_count_does_not_take_a_column():
    with pytest.raises(Denied):
        parse_table_rules(json.dumps({'group': {'measures': [{'operation': 'count', 'name': 'value', 'column': 'score'}]}}))


@pytest.mark.parametrize('operation', ['avg', 'max', 'min'])
@pytest.mark.parametrize('value', [True, 'unavailable'])
def test_numeric_metrics_reject_non_numeric_non_null_values(operation, value):
    raw = json.dumps({'columns': ['score'], 'records': [{'score': value}]}).encode()
    settings = {'group': {'measures': [_measure(operation)]}}
    with pytest.raises(Denied) as failure:
        _transform(raw, settings, '.json')
    assert failure.value.user_failure_code == 'DATA_RULES_INVALID'


@pytest.mark.parametrize(('operation', 'label'), [('avg', '平均值'), ('max', '最大值'), ('min', '最小值')])
def test_sum_goal_does_not_rewrite_or_mislabel_another_statistic(operation, label):
    issue = _review(_rules(operation))
    assert issue['kind'] == 'sum'
    assert label in issue['actual'] and '计数' not in issue['actual']
    assert 'patch' not in issue and 'before' not in issue and 'after' not in issue


def test_sum_goal_matches_its_visible_measure_among_other_statistics():
    settings = _rules('avg', 'sum', 'max', 'min', by=['class'])
    assert _review(settings) is None
    settings['select'] = ['class', 'avg', 'max', 'min']
    issue = _review(settings)
    assert '输出表' in issue['actual'] and 'patch' not in issue


def test_missing_sum_in_mixed_measures_requires_manual_review():
    settings = _rules('count', 'avg', 'max', 'min', by=['class'])
    settings['group']['measures'].append(_measure('sum', 'other'))
    settings['types']['other'] = 'number'
    issue = _review(settings)
    assert '多项汇总' in issue['actual'] and '尚未按目标列求和' in issue['actual']
    assert 'patch' not in issue and 'before' not in issue
