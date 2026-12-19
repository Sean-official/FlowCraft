"""Local pagination recovery. No live web page, provider credentials or model calls."""

import json
from contextlib import contextmanager
from io import BytesIO
from types import SimpleNamespace

import pytest
from page_fixture import COUNT, GONE, PAGE, START, CatalogReader, catalog_fixture
from PIL import Image

from flowcraft.browser.dynamic import BrowserObservation, DynamicBrowserBlocked
from flowcraft.execution.control import RuntimeControl
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows import runner
from flowcraft.workflows.purpose.definition import validate_purpose_editor
from flowcraft.workflows.replanning import pagination
from flowcraft.workflows.web_collection import BrowserCollection


def workflow():
    inputs = {
        'url': START,
        'target': 'events.csv',
        'task': 'List all event names',
        'coverage': 'exhausted',
        'max_records': '10',
        'columns': 'name',
        'key_column': 'name',
    }
    return validate_purpose_editor(
        {
            'schema_version': 5,
            'name': 'Public events',
            'nodes': [
                {'id': 'listing', 'tool': 'browser.collect', 'inputs': inputs},
                {'id': 'other', 'tool': 'text.write', 'inputs': {'body': 'ok', 'target': 'other.txt'}},
            ],
            'deliverables': [{'name': 'Events', 'source': {'node': 'listing', 'output': 'path'}}],
        }
    )


def run(tmp_path, collection, *, review=False):
    project = tmp_path / 'case'
    project.mkdir()
    return runner.run_workflow(
        workflow(),
        project,
        tmp_path / 'runs',
        browser_authorized=True,
        browser_collection_authorized=True,
        browser_collection=collection,
        review_plan_changes=review,
    )


def choose(report, folder, collection, choice=pagination.USE_PAGE):
    return runner.resume_workflow(
        folder,
        expected_version=report['version'],
        expected_checkpoint=report['checkpoint_id'],
        expected_plan_revision=report['plan_decision']['revision'],
        plan_choice=choice,
        browser_collection=collection,
    )[0]


def observations(*, alternate=PAGE, heading='Page 2 of 2', total=COUNT):
    png = BytesIO()
    Image.new('RGB', (20, 20), 'white').save(png, 'PNG')

    def frame(url, text, controls):
        return BrowserObservation(
            {'url': url, 'title': 'Events', 'text': text, 'frame_id': 'frame', 'controls': controls},
            png.getvalue(),
        )

    return {
        START: frame(
            START,
            '2 results\nLibrary Day\nPage 1 of 2',
            [
                {'id': 'next', 'role': 'link', 'href': GONE, 'label': 'Next'},
                {'id': 'two', 'role': 'link', 'href': alternate, 'label': '2'},
            ],
        ),
        PAGE: frame(PAGE, f'{total}\nClub Day\n{heading}', []),
    }


def simulated(monkeypatch, *, status=404, cleanup=True, **kwargs):
    pages = observations(**kwargs)
    opened = []

    @contextmanager
    def session(self, address, check, **options):
        opened.append(address)

        def click(action):
            assert address == START and action['target'] == 'next'
            raise DynamicBrowserBlocked('navigation_failed', http_status=status)

        try:
            yield SimpleNamespace(observe=lambda: pages[address], act=click)
        finally:
            if not cleanup:
                raise DynamicBrowserBlocked('cleanup_failed')

    monkeypatch.setattr(BrowserCollection, 'open', session)
    return BrowserCollection(CatalogReader(), fixtures={}), opened


def verify_resume(tmp_path, collection, *, review=False):
    report, folder = run(tmp_path, collection, review=review)
    assert report['status'] == 'NEEDS_REVIEW', report.get('failure')
    decision = report.get('plan_decision') or {}
    assert decision.get('kind') == 'browser_page', (decision, report.get('failure'))
    assert decision['options'] == [pagination.USE_PAGE] and decision['collected'] == 1
    assert decision['page_number'] == 2 and decision['total'] == 2 and not (tmp_path / 'case/events.csv').exists()
    assert decision['repair_scope']['retained'] == (0 if review else 1)
    assert not any(s in json.dumps(decision) for s in (START, PAGE, 'Library Day'))
    with pytest.raises(Conflict):
        choose(report, folder, collection, GONE)
    done = choose(report, folder, collection)
    assert done['status'] == 'SUCCEEDED', done.get('failure')
    assert collection.gateway.pages == [START, PAGE, PAGE]
    assert done['run_id'] == report['run_id'] and done['plan_revisions'][-1]['method'] == pagination.METHOD
    assert (tmp_path / 'case/events.csv').read_text('utf-8-sig').splitlines() == [
        'name',
        'Library Day',
        'Club Day',
    ]
    starts = [
        row['node']
        for row in map(json.loads, (folder / 'events.jsonl').read_bytes().splitlines())
        if row['kind'] == 'node_started'
    ]
    assert starts.count('other') == 1 and starts.count('listing') == 2
    with pytest.raises(Conflict):
        choose(report, folder, collection)


@pytest.mark.parametrize('review', [False, True])
def test_collect_from_observed_alternate_in_original_run(tmp_path, monkeypatch, review):
    collection, opened = simulated(monkeypatch, status=410 if review else 404)
    verify_resume(tmp_path, collection, review=review)
    assert opened == [START, PAGE]


@pytest.mark.windows
def test_offline_edge_alternate_pagination(tmp_path):
    verify_resume(tmp_path, catalog_fixture())


@pytest.mark.parametrize(
    'settings',
    [
        {'status': 403},
        {'status': 429},
        {'status': 503},
        {'cleanup': False},
        {'alternate': PAGE.replace('fall', 'spring')},
        {'alternate': PAGE.replace('example.org', 'other.example.org')},
        {'alternate': PAGE.replace('activities', 'private')},
        {'alternate': PAGE.replace('page=2', 'page=3')},
        {'alternate': PAGE + '&page=1'},
        {'alternate': GONE},
    ],
)
def test_unproven_scope_or_resource_never_offers_new_route(tmp_path, monkeypatch, settings):
    collection, opened = simulated(monkeypatch, **settings)
    report, _ = run(tmp_path, collection)
    assert report['status'] != 'SUCCEEDED' and not (report.get('plan_decision') or {}).get('options')
    assert not (tmp_path / 'case/events.csv').exists() and opened == [START]


@pytest.mark.parametrize(
    'settings', [{'heading': 'Page 1 of 2'}, {'heading': 'Page 2 of 3'}, {'total': '3 results'}]
)
def test_recheck_landing_before_any_new_decision(tmp_path, monkeypatch, settings):
    collection, opened = simulated(monkeypatch, **settings)
    report, folder = run(tmp_path, collection)
    stopped = choose(report, folder, collection)
    assert stopped['status'] == 'NEEDS_REVIEW'
    assert not stopped['plan_decision']['options']
    assert opened == [START, PAGE] and collection.gateway.pages == [START]
    assert not (tmp_path / 'case/events.csv').exists()


def test_stale_records_cannot_be_reused(tmp_path, monkeypatch):
    collection, opened = simulated(monkeypatch)
    report, folder = run(tmp_path, collection)
    control = RuntimeControl.for_execution(folder)
    key = 'browser-collection:listing'
    state = json.loads(control.setting(key))
    state['records'][0]['values']['name'] = 'Other'
    with control.db() as db:
        db.execute('UPDATE settings SET value=? WHERE key=?', (json.dumps(state), key))
    with pytest.raises(Conflict):
        choose(report, folder, collection)
    assert opened == [START] and not (tmp_path / 'case/events.csv').exists()


def test_decline_page_keeps_partial_records_without_export(tmp_path, monkeypatch):
    collection, opened = simulated(monkeypatch)
    report, folder = run(tmp_path, collection)
    stopped = choose(report, folder, collection, pagination.DECLINE_PAGE)
    assert stopped['status'] == 'REJECTED' and stopped['repair_declined'] == 'browser_page'
    from flowcraft.workflows.web_collection import partial_row_sample

    sample = partial_row_sample(RuntimeControl.for_execution(folder), 'listing', stopped)
    assert sample['record_count'] == 1 and not sample['coverage_verified']
    with pytest.raises(Denied):
        runner.resume_workflow(folder, browser_collection=collection)
    assert not (tmp_path / 'case/events.csv').exists() and opened == [START]
    assert (
        len(json.loads(RuntimeControl.for_execution(folder).setting('browser-collection:listing'))['records'])
        == 1
    )


def test_continuation_needs_every_number_and_consistent_last_page():
    offer = {'page': 2, 'pages': 4}
    coverage = {}

    def page(position):
        return {'title': '活动列表', 'text': position}

    assert pagination.track_continuation(offer, page('第 2 页 / 共 4 页'), coverage)
    assert not pagination.reached_end(offer, page('最后一页'), coverage)
    assert not pagination.track_continuation(offer, page('Page 4 of 4'), coverage)
    assert not pagination.track_continuation(offer, page('第 3 页 / 共 5 页'), coverage)
    assert pagination.track_continuation(offer, page('活动详情'), coverage)
    assert pagination.track_continuation(offer, page('第3页／4页'), coverage)
    assert pagination.track_continuation(offer, page('Page 4/4'), coverage)
    assert pagination.reached_end(offer, page('第 4 页 共 4 页'), coverage)


def test_link_filters_and_page_index_must_be_identical_except_for_one_increment():
    matches = pagination._numbered_link
    assert matches(START, PAGE, 1)
    assert matches(PAGE, START + '&page=3', 2)
    assert not matches(PAGE, START + '&page=4', 2)
    assert not matches(PAGE, START + '&page=3&sort=recent', 2)
    assert not matches(PAGE, START + '&p=3', 2)
    assert not matches(START, START + '&page=3', 2)
