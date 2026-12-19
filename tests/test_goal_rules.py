import json

import pytest

from flowcraft.artifacts.data_transform import transform_table
from flowcraft.artifacts.tabular_records import read_tabular_records
from flowcraft.execution.control import RunCancelled
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.purpose.goal_rules import review_goals

TASKS = ('提交状态,预计分钟,实际分钟,课程\n待提交,30,11,A\n已提交,95,90,B\n待提交,16,20,A\n').encode('utf-8')
FILTER = {'kind': 'filter_eq', 'column': '提交状态', 'value': '待提交'}
SUM = {'kind': 'sum', 'column': '预计分钟'}


def _review(tool, arguments, checks, sources, *, max_bytes=4096, check=lambda: None):
    return review_goals(tool, arguments, checks, load=sources.__getitem__, max_bytes=max_bytes, check=check)


def _transform(settings, *checks, raw=TASKS, suffix='.csv', mapping=None, **options):
    return _review(
        'data.transform',
        {'rules': json.dumps(settings, ensure_ascii=False), 'record_mapping': mapping},
        list(checks),
        {'source': (suffix, raw)},
        **options,
    )


def _sum_rules():
    return {
        'types': {'实际分钟': 'number'},
        'group': {'by': [], 'measures': [{'operation': 'sum', 'column': '实际分钟', 'name': '总时长'}]},
        'select': ['总时长'],
    }


def _pending_filter(value='已提交'):
    return {'column': '提交状态', 'op': 'eq', 'value': value}


def test_no_checks_never_read_or_check_material():
    def unexpected(*_):
        pytest.fail('An operation without goal constraints must not inspect its material')

    assert review_goals('data.transform', {}, [], load=unexpected, check=unexpected, max_bytes=0) is None


def test_filter_repair_uses_real_counts_and_preserves_settings():
    settings = {
        'where': [_pending_filter()],
        'select': ['提交状态', '课程'],
        'sort': [{'column': '课程'}],
        'limit': 1,
    }
    issue = _transform(settings, FILTER)
    assert issue['kind'] == 'filter_eq'
    assert issue['before'] == '保留 1 行' and issue['after'] == '保留 2 行'
    patched = json.loads(issue['patch']['rules'])
    assert patched == {**settings, 'where': [_pending_filter('待提交')]}
    assert _transform(patched, FILTER) is None
    # A limit intentionally hides an output row. The evidence still reports the pre-limit filter size.
    output = transform_table(
        '.csv', TASKS, mapping=None, rules=issue['patch']['rules'], max_bytes=4096, check=lambda: None
    )
    assert len(read_tabular_records(output).rows) == 1


def test_absent_filter_has_a_unique_insertion():
    issue = _transform({'select': ['课程']}, FILTER)
    assert issue['before'] == '保留 3 行' and issue['after'] == '保留 2 行'
    assert json.loads(issue['patch']['rules']) == {'select': ['课程'], 'where': [_pending_filter('待提交')]}


def test_equivalent_filter_header_and_compatible_conditions_pass():
    raw = b'Status\nopen\nclosed\n'
    spec = {'kind': 'filter_eq', 'column': 'status', 'value': 'open'}
    settings = {
        'where': [
            {'column': 'ＳＴＡＴＵＳ', 'op': 'eq', 'value': 'open'},
            {'column': 'Status', 'op': 'is_not_null'},
        ]
    }
    assert _transform(settings, spec, raw=raw) is None


def test_correct_equality_cannot_hide_conflicting_same_column_condition():
    settings = {'where': [_pending_filter('待提交'), {'column': '提交状态', 'op': 'ne', 'value': '待提交'}]}
    issue = _transform(settings, FILTER)
    assert issue['kind'] == 'filter_eq' and '冲突' in issue['actual']
    assert 'patch' not in issue


def test_a_single_unrelated_condition_survives_the_additional_filter():
    data = b'status,course\nopen,A\nopen,B\nclosed,A\n'
    filter_a = {'column': 'course', 'op': 'eq', 'value': 'A'}
    required = {'kind': 'filter_eq', 'column': 'status', 'value': 'open'}
    issue = _transform({'where': [filter_a]}, required, raw=data)
    assert issue['before'] == '保留 2 行' and issue['after'] == '保留 1 行'
    assert json.loads(issue['patch']['rules'])['where'] == [
        filter_a,
        {'column': 'status', 'op': 'eq', 'value': 'open'},
    ]


def test_multiple_other_conditions_do_not_authorize_an_arbitrary_replacement():
    settings = {
        'where': [{'column': '课程', 'op': 'eq', 'value': 'A'}, {'column': '实际分钟', 'op': 'eq', 'value': '11'}]
    }
    issue = _transform(settings, FILTER)
    assert issue['kind'] == 'filter_eq'
    assert 'patch' not in issue


def test_sum_repair_preserves_output_name_and_adds_numeric_conversion():
    settings = _sum_rules()
    issue = _transform(settings, SUM)
    assert issue['kind'] == 'sum' and '实际分钟' in issue['actual'] and '预计分钟' in issue['expected']
    assert issue['before'] == '合计 121' and issue['after'] == '合计 141'
    patched = json.loads(issue['patch']['rules'])
    assert patched == {
        'types': {'预计分钟': 'number'},
        'group': {'by': [], 'measures': [{'operation': 'sum', 'column': '预计分钟', 'name': '总时长'}]},
        'select': ['总时长'],
    }
    assert _transform(patched, SUM) is None
    assert settings == _sum_rules()


def test_never_relabel_a_different_total_with_the_original_measure_name():
    settings = _sum_rules()
    settings['group']['measures'][0]['name'] = '实际分钟合计'
    settings['select'] = ['实际分钟合计']
    issue = _transform(settings, SUM)
    assert '合计列的名称' in issue['actual']
    assert 'patch' not in issue


def test_no_unnecessary_numeric_conversion_for_already_numeric_rows():
    raw = b'{"columns":["old","wanted"],"records":[{"old":4,"wanted":12}]}'
    settings = {'group': {'measures': [{'operation': 'sum', 'column': 'old', 'name': 'Total'}]}}
    issue = _transform(settings, {'kind': 'sum', 'column': 'wanted'}, raw=raw, suffix='.json')
    assert issue['before'] == '合计 4' and issue['after'] == '合计 12'
    assert json.loads(issue['patch']['rules']) == {
        'group': {'measures': [{'operation': 'sum', 'column': 'wanted', 'name': 'Total'}]}
    }


def test_grouped_sum_trial_exposes_actual_total_and_group_count():
    raw = ('课程,预计分钟,实际分钟\nA,35,44\nA,15,24\nB,25,34\nC,10,19\n').encode()
    settings = _sum_rules()
    settings['group']['by'] = ['课程']
    settings['select'] = ['课程', '总时长']
    issue = _transform(settings, SUM, raw=raw)
    assert issue['before'] == '合计 121 · 3 组' and issue['after'] == '合计 85 · 3 组'
    assert json.loads(issue['patch']['rules'])['group']['by'] == ['课程']


def test_grouped_sum_with_a_limit_does_not_claim_a_complete_total():
    raw = ('课程,预计分钟,实际分钟\nA,35,44\nB,25,34\nC,10,19\n').encode()
    settings = _sum_rules()
    settings['group']['by'] = ['课程']
    settings['select'] = ['课程', '总时长']
    settings['limit'] = 2
    issue = _transform(settings, SUM, raw=raw)
    assert issue['before'] == issue['after'] == '输出 2 组'


def test_old_numeric_conversion_is_preserved_when_other_source_operations_use_it():
    settings = {**_sum_rules(), 'where': [{'column': '实际分钟', 'op': 'gt', 'value': 10}]}
    issue = _transform(settings, SUM)
    patched = json.loads(issue['patch']['rules'])
    assert patched['types'] == {'实际分钟': 'number', '预计分钟': 'number'}
    assert patched['where'] == settings['where']


def test_use_existing_count_slot_for_a_sum_without_renaming_output():
    settings = {'group': {'measures': [{'operation': 'count', 'name': '总时长'}]}}
    issue = _transform(settings, SUM)
    assert issue['before'] == '计数 3' and issue['after'] == '合计 141'
    assert json.loads(issue['patch']['rules'])['group']['measures'] == [
        {'operation': 'sum', 'column': '预计分钟', 'name': '总时长'}
    ]


def test_all_conflicts_are_repaired_together_after_trialing_actual_rules():
    settings = {**_sum_rules(), 'where': [_pending_filter()]}
    issue = _transform(settings, FILTER, SUM)
    assert issue['kind'] == 'filter_eq'
    assert '提交状态' in issue['expected'] and '预计分钟' in issue['expected']
    assert issue['before'] == '保留 1 行，合计 90' and issue['after'] == '保留 2 行，合计 46'
    assert set(issue['patch']) == {'rules'}
    assert _transform(json.loads(issue['patch']['rules']), FILTER, SUM) is None


def test_a_repairable_filter_does_not_hide_an_ambiguous_sum():
    settings = {**_sum_rules(), 'where': [_pending_filter()]}
    settings['group']['measures'].append({'operation': 'sum', 'column': '实际分钟', 'name': '其他汇总'})
    issue = _transform(settings, FILTER, SUM)
    assert issue['kind'] == 'filter_eq' and '多项汇总' in issue['actual']
    assert 'patch' not in issue


def test_numeric_conversion_cannot_rewrite_an_independent_filter():
    settings = {**_sum_rules(), 'where': [{'column': '预计分钟', 'op': 'ne', 'value': '30'}]}
    assert 'patch' not in _transform(settings, SUM)


def test_matching_sum_must_be_visible_in_the_projection():
    settings = {
        'types': {'预计分钟': 'number'},
        'group': {'by': ['课程'], 'measures': [{'operation': 'sum', 'name': '总时长', 'column': '预计分钟'}]},
        'select': ['课程'],
    }
    issue = _transform(settings, SUM)
    assert '输出表' in issue['actual'] and 'patch' not in issue


@pytest.mark.parametrize('minutes', ['不可用', '1,000'])
def test_invalid_source_cells_cannot_produce_a_sum_repair(minutes):
    raw = f'预计分钟,实际分钟\n"{minutes}",1\n'.encode('utf-8')
    assert 'patch' not in _transform(_sum_rules(), SUM, raw=raw)


def test_invalid_original_operation_has_no_verified_before_result():
    settings = {'group': {'measures': [{'operation': 'sum', 'name': '总时长', 'column': '不存在'}]}}
    issue = _transform(settings, SUM)
    assert 'patch' not in issue and 'before' not in issue


@pytest.mark.parametrize(
    'raw, reason', [(b'Other\nopen\n', '未找到'), ('Status,ＳＴＡＴＵＳ\nopen,closed\n'.encode(), '歧义')]
)
def test_a_declared_missing_or_ambiguous_goal_column_requires_manual_review(raw, reason):
    goal = {'kind': 'filter_eq', 'column': 'status', 'value': 'open'}
    settings = {'where': [{'column': 'status', 'op': 'eq', 'value': 'open'}]}
    issue = _transform(settings, goal, raw=raw)
    assert reason in issue['actual'] and 'patch' not in issue


def test_non_tabular_material_keeps_ordinary_source_error():
    raw = b'{"nested":[{"status":"open"}]}'
    with pytest.raises(Denied) as failure:
        _transform({}, FILTER, raw=raw, suffix='.json')
    assert failure.value.user_failure_code == 'DATA_INPUT_INVALID'


def test_record_mapping_is_applied_to_the_verified_trial():
    raw = b'{"tasks":[{"st":"open"},{"st":"closed"},{"st":"open"}]}'
    mapping = '{"records_path":"/tasks","columns":{"Status":"st"}}'
    goal = {'kind': 'filter_eq', 'column': 'Status', 'value': 'open'}
    issue = _transform(
        {'where': [{'column': 'Status', 'op': 'eq', 'value': 'closed'}]},
        goal,
        raw=raw,
        suffix='.json',
        mapping=mapping,
    )
    assert issue['before'] == '保留 1 行' and issue['after'] == '保留 2 行'


def test_sensitive_unrelated_parameters_are_not_echoed_in_a_repair():
    secret = 'sk-example-token1234567890'
    settings = {'where': [_pending_filter(), {'column': '课程', 'op': 'eq', 'value': secret}]}
    issue = _transform(settings, FILTER)
    assert 'patch' not in issue and secret not in json.dumps(issue, ensure_ascii=False)


def _select(raw, current, wanted, **options):
    return _review(
        'json.select',
        {'selection': json.dumps(current)},
        [{'kind': 'selection', 'path': wanted}],
        {'source': ('.json', raw)},
        **options,
    )


def test_json_selection_repair_checks_both_subtrees_without_returning_content():
    raw = json.dumps(
        {'本学期': [{'credential': 'sensitive-cell'}, {'course': 'two'}], '上学期': {'one': 'value'}},
        ensure_ascii=False,
    ).encode()
    issue = _select(raw, ['上学期'], ['本学期'])
    assert issue['kind'] == 'selection'
    assert issue['before'] == '对象含 1 个字段' and issue['after'] == '数组含 2 项'
    assert json.loads(issue['patch']['selection']) == ['本学期']
    assert 'sensitive-cell' not in json.dumps(issue, ensure_ascii=False)
    assert _select(raw, ['本学期'], ['本学期']) is None


def test_json_selection_uses_literal_integer_array_indices():
    raw = b'{"data":[{"title":"same"},{"title":"same"}]}'
    issue = _select(raw, ['data', 0], ['data', 1])
    assert json.loads(issue['patch']['selection']) == ['data', 1]
    # Equal subtree contents cannot make two different declared positions equivalent.
    assert issue['before'] == issue['after']


def test_requested_selection_must_exist_even_when_arguments_agree():
    issue = _select(b'{"records":[]}', ['other'], ['other'])
    assert issue['kind'] == 'selection' and 'patch' not in issue


@pytest.mark.parametrize('current, wanted', [(['absent'], ['good']), (['good'], ['absent']), ([], ['scalar'])])
def test_invalid_selection_trial_never_offers_a_parameter_patch(current, wanted):
    issue = _select(b'{"good":[],"scalar":1}', current, wanted)
    assert 'patch' not in issue


def test_selection_output_limit_applies_to_the_repair():
    issue = _select(b'{"small":[],"large":["012345678901"]}', ['small'], ['large'], max_bytes=10)
    assert 'patch' not in issue


def test_sensitive_actual_selection_is_not_displayed():
    secret = 'sk-example-token1234567890'
    issue = _select(json.dumps({secret: [], 'safe': []}).encode(), [secret], ['safe'])
    assert secret not in json.dumps(issue, ensure_ascii=False)
    assert json.loads(issue['patch']['selection']) == ['safe']


def _key_table(keys):
    return json.dumps({'columns': ['key'], 'records': [{'key': key} for key in keys]}).encode()


def _join(left, right):
    return _review(
        'data.join',
        {'left_key': 'key', 'right_key': 'key'},
        [{'kind': 'match_once'}],
        {'source': ('.json', _key_table(left)), 'second_source': ('.json', _key_table(right))},
    )


def test_match_once_counts_left_rows_and_reuses_exact_native_key_semantics():
    issue = _join([1, 1.0, True, '1', None, '', 2, 2], [1, True, '1', 2, 2, None, '', 3, 3])
    assert issue['kind'] == 'match_once'
    assert (issue['missing'], issue['multiple'], issue['total']) == (2, 2, 8)
    assert 'patch' not in issue
    # Duplicate left values and right duplicates unused by the left side are allowed.
    assert _join([1, 1, True, '1'], [1, True, '1', 3, 3]) is None


def test_record_ids_are_optional_and_do_not_impose_uniqueness_on_the_foreign_key():
    sources = {
        'source': ('.csv', b'course,id\nA,001\nA,002\nA,002\nA,\nB,   \n'),
        'second_source': ('.csv', b'course,name\nA,First\nB,Second\n'),
    }
    args = {'left_key': 'course', 'right_key': 'course'}
    plain = {'kind': 'match_once'}
    assert _review('data.join', args, [plain], sources) is None
    checked = {**plain, 'row_id': 'id'}
    issue = _review('data.join', args, [checked], sources)
    assert (issue['missing_ids'], issue['repeated_ids'], issue['missing'], issue['multiple']) == (2, 1, 0, 0)
    assert '002' not in json.dumps(issue) and 'patch' not in issue
    sources['source'] = ('.csv', b'course,id\nA,001\nA,002\n')
    assert _review('data.join', args, [checked], sources) is None
    sources['source'] = ('.csv', b'course,item\nA,001\nA,002\n')
    assert '记录编号列' in _review('data.join', args, [checked], sources)['actual']


def test_match_once_does_not_normalize_key_values():
    issue = _join([' A ', 'A', 'a', False, 0], ['A', 'a', False, 0])
    assert (issue['missing'], issue['multiple'], issue['total']) == (1, 0, 5)


def test_match_once_allows_empty_left_table_but_reports_missing_right_matches():
    assert _join([], [1, 1]) is None
    assert _join([], []) is None
    issue = _join([1, 2], [])
    assert (issue['missing'], issue['multiple'], issue['total']) == (2, 0, 2)


@pytest.mark.parametrize('error', [Conflict('material changed'), Denied('access denied'), FileNotFoundError()])
def test_material_loading_errors_propagate_without_a_goal_issue(error):
    def fail(_):
        raise error

    with pytest.raises(type(error)) as failure:
        review_goals('data.transform', {}, [FILTER], load=fail, max_bytes=4096, check=lambda: None)
    assert failure.value is error


@pytest.mark.parametrize(
    'error', [RunCancelled('cancelled'), Conflict('material changed'), Denied('access denied')]
)
def test_control_errors_during_a_trial_are_not_treated_as_failed_candidates(error):
    calls = 0

    def check():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise error

    with pytest.raises(type(error)) as failure:
        _transform({'where': [_pending_filter()]}, FILTER, check=check)
    assert failure.value is error
