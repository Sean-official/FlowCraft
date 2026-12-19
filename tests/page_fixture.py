"""A trusted local two-page catalogue and deterministic reader for browser tests."""

import json
from types import SimpleNamespace

from flowcraft.browser.dynamic import BrowserFixture
from flowcraft.workflows.web_collection import BrowserCollection

START = 'https://example.org/activities?term=fall'
GONE = 'https://example.org/activities/next'
PAGE = START + '&page=2'
COUNT = '2 results'


class CatalogReader:
    settings = SimpleNamespace(api_key='offline-fixture', model='fixture', reasoning_effort='low')

    def __init__(self):
        self.pages = []

    def complete_json(self, prompt, **options):
        task = json.loads(prompt)
        page = task['page']
        self.pages.append(page['url'])
        if page['url'] == START:
            (target,) = [item for item in page['controls'] if item['label'] == 'Next']
            answer = {
                'kind': 'record',
                'values': {'name': 'Library Day'},
                'action': {'action': 'click', 'target': target['id']},
            }
        elif 'Club Day' not in task['collected_keys']:
            answer = {'kind': 'record', 'values': {'name': 'Club Day'}}
        else:
            answer = {'kind': 'finish', 'evidence': 'Page 2 of 2'}
        return answer, {'usage': {'total_tokens': 50}}


def catalog_fixture():
    fixtures = {
        START: BrowserFixture(
            '<title>Events</title><p>2 results</p><p>Library Day</p><p>Page 1 of 2</p>'
            '<a href="/activities/next">Next</a><a href="?term=fall&amp;page=2">2</a>'
        ),
        GONE: BrowserFixture('Removed', status=410),
        PAGE: BrowserFixture('<title>Events</title><p>2 results</p><p>Club Day</p><p>Page 2 of 2</p>'),
    }
    return BrowserCollection(CatalogReader(), fixtures=fixtures)
