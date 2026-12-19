"""Adversarial controls for the offline study. No private benchmark archive is needed."""

from dataclasses import replace
from io import BytesIO
from zipfile import ZipFile

import pytest

from scripts.orchestration_study.cases import example
from scripts.orchestration_study.delegation import choose_workers, route_case
from scripts.orchestration_study.policy import literal, resolve, table_paths
from scripts.orchestration_study.recount import audit, initial_plans, read_table
from scripts.orchestration_study.replay import (
    run_case,
    screening,
    structural_probes,
    summarize,
)
from scripts.orchestration_study.review import changed_step, review_case


def test_plan_arguments_are_resolved_only_from_declared_names():
    sample = example('orders', 'both')
    c = sample.contract
    paths = list(table_paths(sample.catalog))
    columns = list(sample.records[0])
    assert choose_workers(c, columns, paths, 'changed_only') == ['filter', 'select']
    plan = resolve(c, columns, paths)
    assert plan == replace(literal(c), field=c.alias, path=('资料', c.period))
    for fields, tables in (
        (columns + [c.status], paths),
        (columns, paths + [('backup', c.period)]),
        ([], paths),
        (columns, []),
    ):
        assert resolve(c, fields, tables) is None
        with pytest.raises(ValueError):
            choose_workers(c, fields, tables, 'specialists')
    with pytest.raises(ValueError):
        changed_step(plan, literal(c))


def test_same_count_can_mask_both_missing_and_repeated_records(tmp_path):
    raw, held = [run_case(tmp_path, 'courses', 'balanced_loss', a) for a in ('metadata', 'checked')]
    assert raw['outcome'] == 'invalid_delivery' and raw['left'] == raw['matched'] == 4
    assert raw['missing'] == raw['duplicate_keys'] == 1
    assert held['status'] == 'CANCELLED' and 'publish' not in held['steps']
    assert {'unmatched_rows', 'multiplied_rows'} <= set(held['reasons'])
    screens = screening([raw, held])
    assert screens['equal_row_counts']['bad_missed'] == screens['contract']['bad_flagged'] == 1
    counts = summarize([raw, held])
    assert counts['checked']['safe_stop'] == 1 and counts['checked']['correct'] == 0
    assert counts['metadata']['delivered_without_basis'] == 1


@pytest.mark.parametrize(
    'case,expected',
    [
        ('empty_selection', 'correct'),
        ('unused_duplicate', 'correct'),
        ('ambiguous', 'stopped'),
        ('wrong_source', 'invalid_delivery'),
        ('wrong_measure', 'stopped'),
    ],
)
def test_do_not_block_valid_controls_or_hide_unsupported_results(tmp_path, case, expected):
    row = run_case(tmp_path, 'orders', case, 'checked')
    assert row['outcome'] == expected
    if case == 'ambiguous':
        assert not row['steps'] and row['status'] == 'PRECHECK'
    if case == 'wrong_measure':
        assert summarize([row])['checked']['stopped_with_reference'] == 1
    if case == 'wrong_source':
        assert row['status'] == 'SUCCEEDED' and not row['reasons']


def test_only_the_modified_reader_receives_material(tmp_path):
    routed = route_case(tmp_path, 'courses', 'nested', 'changed_only')
    local = route_case(tmp_path, 'courses', 'nested', 'rules')
    assert routed['calls'] == ['select'] and not local['calls']
    assert routed['output_sha256'] == local['output_sha256']
    graph = structural_probes(tmp_path)['graph']
    assert graph['critical_path_unit_cost'] == 5
    assert 'filter' not in graph['dependent_closure']['select']


def test_real_preview_spares_independent_work_and_cold_restart_agrees(tmp_path):
    early, late, fresh = [
        review_case(tmp_path, 'courses', 'wrong_period', t)
        for t in ('before_step', 'after_join', 'restart_before_write')
    ]
    assert not early['repeated']
    assert set(late['repeated']) == {'merge', 'select'}
    assert late['retained'] == ['filter']
    assert late['same_run'] and not fresh['same_run']
    assert early['starts'] < late['starts'] < fresh['starts']
    assert early['output_sha256'] == late['output_sha256'] == fresh['output_sha256']


def test_trial_costs_include_shared_plans_but_total_counts_each_receipt_once():
    rows = [
        dict(
            arm=arm,
            cell=arm,
            key='one',
            apps='1',
            passed=str(arm != 'react'),
            status='FINISHED',
            steps='2',
            repairs='0',
            calls='1',
            tokens='8',
            own_calls=str(int(arm == 'react')),
            shared_calls=str(int(arm != 'react')),
        )
        for arm in ('react', 'static', 'adaptive')
    ]
    receipts = [
        dict(key=k, status='VERIFIED', total_tokens='8', input_tokens='6', output_tokens='2')
        for k in ('react', 'one')
    ]
    result = audit(rows, receipts, 'key', 1)
    assert result['distinct_request_tokens'] == 16
    assert sum(a['tokens'] for a in result['arms'].values()) == 24
    assert result['arms']['react']['finished_but_failed'] == 1
    assert result['union'] == result['best_observed'] == 1
    for trials, requests in [
        (rows[:-1], receipts),
        (rows + [rows[0]], receipts),
        (rows, [receipts[0], dict(receipts[1], status='UNKNOWN')]),
        (rows, [dict(receipts[0], output_tokens='3'), receipts[1]]),
        ([dict(rows[0], apps='2'), *rows[1:]], receipts),
    ]:
        with pytest.raises(ValueError):
            audit(trials, requests, 'key', 1)


def test_empty_plan_is_a_paired_observation_not_two_independent_decisions():
    rows = [dict(arm=arm, instance='one', steps='0', passed='False') for arm in ('react', 'static', 'adaptive')]
    with ZipFile(BytesIO(), 'w') as data:
        data.writestr(
            'toolmaze-repair/live/run/one_plan/response1.json',
            '{"value":{"required":["goal"],"actions":[],"done":true}}',
        )
        assert initial_plans(data, rows) == {'nonempty_goals_no_actions': 1, 'react_passes_on_these': 0}
        rows[-1]['steps'] = '2'
        with pytest.raises(ValueError):
            initial_plans(data, rows)
        with pytest.raises(ValueError):
            read_table(data, 'missing.csv')
