"""An unavailable renderer can only change presentation with operator consent."""

import json
from hashlib import sha256

import pytest
from PIL import Image

from flowcraft.artifacts.chart import bar_chart
from flowcraft.execution.control import RuntimeControl
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import (
    compile_purpose,
    validate_purpose_editor,
)
from flowcraft.workflows.replanning import revisions

ROWS = b'category,value\nA,4\nB,6\n'
NEGATIVE = ROWS.replace(b'B,6', b'B,-6')


def chart_run(tmp_path, data=ROWS, *, value='value', review=False, title='Sales'):
    work = tmp_path / 'case'
    work.mkdir(parents=True)
    (work / 'source.csv').write_bytes(data)
    chart = {
        'source': {'path': 'source.csv', 'sha256': sha256(data).hexdigest()},
        'label_column': 'category',
        'value_column': value,
        'chart_type': 'pie',
        'target': 'result.png',
        'title': title,
    }
    spec = validate_purpose_editor(
        {
            'schema_version': 5,
            'name': 'Report',
            'nodes': [
                {'id': 'chart', 'tool': 'data.chart', 'inputs': chart},
                {'id': 'other', 'tool': 'text.write', 'inputs': {'body': 'ok', 'target': 'other.txt'}},
            ],
            'deliverables': [{'name': 'Report', 'source': {'node': 'chart', 'output': 'path'}}],
        }
    )
    report, folder = runner.run_workflow(spec, work, tmp_path / 'runs', review_plan_changes=review)
    return spec, report, folder


def choose(report, folder, answer):
    return runner.resume_workflow(
        folder,
        expected_version=report['version'],
        expected_checkpoint=report['checkpoint_id'],
        expected_plan_revision=report['plan_decision']['revision'],
        plan_choice=answer,
    )[0]


def unavailable(monkeypatch):
    from types import SimpleNamespace

    from flowcraft.artifacts import chart

    def blocked(*args, **kwargs):
        raise FileNotFoundError()

    monkeypatch.setattr(chart, 'subprocess', SimpleNamespace(Popen=blocked, DEVNULL=-3))


@pytest.mark.parametrize('review', [True, False])
@pytest.mark.parametrize('renderer_failure', [True, False])
def test_confirmed_chart_preserves_all_values_and_partial_work(tmp_path, monkeypatch, renderer_failure, review):
    if renderer_failure:
        unavailable(monkeypatch)
    data = ROWS if renderer_failure else NEGATIVE
    spec, report, folder = chart_run(tmp_path, data, review=review)
    assert report['status'] == 'NEEDS_REVIEW', report.get('failure')
    decision = report['plan_decision']
    assert decision['kind'] == 'chart_type' and decision['options'] == ['bar']
    assert decision['repair_scope']['retained'] == (0 if review else 1)
    target = tmp_path / 'case' / 'result.png'
    assert not target.exists()
    with pytest.raises(Conflict):
        choose(report, folder, 'pie')
    done = choose(report, folder, 'bar')
    assert done['status'] == 'SUCCEEDED' and done['run_id'] == report['run_id']
    assert done['runtime']['model_calls'] == 0
    assert done['plan_revisions'][-1]['method'] == 'chart.bar'
    assert spec.nodes[0].inputs['chart_type'] == 'pie'
    expected = bar_chart(
        '.csv',
        data,
        {'title': 'Sales', 'label_column': 'category', 'value_column': 'value'},
        limit=1_000_000,
        check=lambda: None,
    )
    assert target.read_bytes() == expected
    with Image.open(target) as im:
        im.verify()
    starts = [
        row['node']
        for row in map(json.loads, (folder / 'events.jsonl').read_bytes().splitlines())
        if row['kind'] == 'node_started'
    ]
    assert starts.count('other') == 1 and starts.count('chart') == 2
    with pytest.raises(Conflict):
        choose(report, folder, 'bar')


def test_decline_chart_is_terminal(tmp_path):
    _, report, folder = chart_run(tmp_path, NEGATIVE)
    declined = choose(report, folder, 'decline_chart')
    assert declined['status'] == 'REJECTED' and declined['repair_declined'] == 'chart_type'
    with pytest.raises(Denied):
        runner.resume_workflow(folder)
    assert not (tmp_path / 'case' / 'result.png').exists()


def test_changed_source_and_incompatible_chart_cannot_be_accepted(tmp_path):
    _, report, folder = chart_run(tmp_path, NEGATIVE)
    (tmp_path / 'case' / 'source.csv').write_bytes(ROWS)
    with pytest.raises(Conflict):
        choose(report, folder, 'bar')
    assert not (tmp_path / 'case' / 'result.png').exists()
    assert not chart_run(tmp_path / 'title', NEGATIVE, title='地区饼图')[1].get('plan_decision')
    assert not chart_run(tmp_path / 'text', ROWS.replace(b'B,6', b'B,invalid'))[1].get('plan_decision')


def test_chart_repair_preserves_first_confirmed_binding_and_replay(tmp_path, monkeypatch):
    unavailable(monkeypatch)
    spec, report, folder = chart_run(tmp_path, ROWS, value='old')
    first = choose(report, folder, 'value')
    assert first['plan_decision']['kind'] == 'chart_type'
    done = choose(first, folder, 'bar')
    assert done['status'] == 'SUCCEEDED'
    assert [r['method'] for r in done['plan_revisions']] == ['column_binding', 'chart.bar']
    entries = json.loads(RuntimeControl.for_execution(folder).setting('plan_revisions'))['entries']
    base = compile_purpose(spec).execution
    active = revisions.rebuild_execution_graph(base, entries)
    assert active.nodes[0].inputs == {**base.nodes[0].inputs, 'chart_type': 'bar', 'value_column': 'value'}
    entries[-1]['replacement']['inputs']['value_column'] = 'category'
    with pytest.raises(Conflict):
        revisions.rebuild_execution_graph(base, entries)


def test_legacy_plans_do_not_gain_a_new_delivery_choice():
    manifest = {'adaptive_planning': revisions.COLUMN_STRATEGY}
    assert revisions.supports_columns(manifest)
    assert revisions.repairable_failure(manifest, 'TABLE_COLUMN_MISSING')
    assert not revisions.repairable_failure(manifest, 'PIE_RENDERER_UNAVAILABLE')
