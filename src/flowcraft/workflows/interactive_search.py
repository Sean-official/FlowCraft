"""Check search progress against trusted browser observations."""
import re
from urllib.parse import parse_qsl, unquote, urlsplit
import unicodedata

from flowcraft.browser.errors import PublicPageUnavailable


DETAIL_DECISION_STRATEGY = 'observed-detail-v1'


def _compact(value):
    return ''.join(char for char in unicodedata.normalize('NFKC', value).casefold() if char.isalnum())


_HAN = r'\u3400-\u9fff\U00020000-\U000323af'
_WORDS = re.compile(rf'[{_HAN}]+|[^\W_{_HAN}]+')
_HAN_WORD = re.compile(rf'[{_HAN}]+')
# An observed canonical link corroborates additions in common attribution namespaces.
# The selected link's own query remains part of the document identity.
_ATTRIBUTION_PARAMETER = re.compile(
    r'(?:utm_[a-z0-9_]+|spm(?:_[a-z0-9_]+)?|(?:tracking|attribution)_[a-z0-9_]+|gclid|dclid|fbclid|msclkid)')


def query_related(query, text):
    """Require every query term, with token boundaries for Latin search terms."""
    terms = _WORDS.findall(unicodedata.normalize('NFKC', query).casefold())
    words = _WORDS.findall(unicodedata.normalize('NFKC', text).casefold())
    unspaced = _compact(text)
    return bool(terms) and all(term in unspaced if _HAN_WORD.fullmatch(term) else term in words for term in terms)


def _results(page, query, scope):
    controls = {}
    current = scope.require(page['url'])
    search_labels = {_compact(prefix + query) for prefix in ('搜索', 'Search', 'Search for')}
    for control in page['controls']:
        label, href = control.get('label'), control.get('href')
        if (control.get('role') != 'link' or control.get('blocked') or not href or not label
                or not query_related(query, label) or _compact(label) in search_labels):
            continue
        try:
            target = scope.require(href)
        except PublicPageUnavailable:
            continue
        if target == current:
            continue
        controls[control['id']] = {'href': target, 'label': label}
    return controls


def _active_tab(page):
    return next((tab['id'] for tab in page.get('tabs', ()) if tab.get('active') is True), None)


def _tab_ids(page):
    return {tab['id'] for tab in page.get('tabs', ())}


def _only_attribution_added(expected, actual):
    if expected[:3] != actual[:3]:
        return False
    try:
        original = parse_qsl(expected.query, keep_blank_values=True, strict_parsing=True, max_num_fields=64, errors='strict')
        landed = parse_qsl(actual.query, keep_blank_values=True, strict_parsing=True, max_num_fields=64, errors='strict')
    except ValueError:
        return False
    original_keys = {key.casefold() for key, _ in original}
    retained = [pair for pair in landed if pair[0].casefold() in original_keys]
    added = [key.casefold() for key, _ in landed if key.casefold() not in original_keys]
    return (retained == original and bool(added) and len(set(added)) == len(added)
            and all(_ATTRIBUTION_PARAMETER.fullmatch(key) for key in added))


class InteractiveSearch:
    def __init__(self, query, scope):
        self.query = query
        self.scope = scope
        self.submission = None
        self.result = None
        self.candidate = None
        self.candidate_tabs = set()
        self.detail = None
        self.no_progress = 0
        self.last_action = None
        self.fill_attempted = False
        self.opened_tab = None

    def host_decision(self, page):
        """Advance a single-detail search only where its latest receipt fixes the next action."""
        if self.detail and page['url'] == self.detail['url'] and _active_tab(page) in self.candidate_tabs:
            return {'kind': 'capture'}
        if self.opened_tab:
            return {'kind': 'act', 'action': {'action': 'switch_tab', 'target': self.opened_tab}}
        if self.submission or page.get('controls_truncated', page.get('truncated', False)):
            return None
        fields = [control for control in page['controls'] if control.get('query_input') and not control.get('blocked')]
        if len(fields) != 1:
            return None
        field = fields[0]
        if not self.fill_attempted and not field.get('query_filled'):
            return {'kind': 'act', 'action': {'action': 'fill_query', 'target': field['id']}}
        receipt = page.get('action_result') or {}
        if (self.last_action == 'fill_query' and receipt.get('state') == 'observed' and receipt.get('evidence') == 'input'
                and field.get('query_filled') and field.get('focused')):
            buttons = [c for c in page['controls'] if c.get('query_trigger') and not c.get('blocked')]
            if buttons:
                if len(buttons) == 1 and buttons[0].get('query_submit'):
                    return {'kind': 'act', 'action': {'action': 'click', 'target': buttons[0]['id']}}
                return None
            return {'kind': 'act', 'action': {'action': 'press_enter', 'target': field['id']}}
        return None

    def _new_tab(self, before, after, selected_url=None):
        """Only follow an unambiguous new scoped tab if the source is still active."""
        active = _active_tab(before)
        if not active or active != _active_tab(after) or before['url'] != after['url']:
            return None
        old_ids = _tab_ids(before)
        new = [tab for tab in after.get('tabs', ()) if tab['id'] not in old_ids]
        if len(new) != 1 or new[0].get('active') is not False:
            return None
        try:
            target = urlsplit(self.scope.require(new[0]['url']))
            if selected_url is not None:
                expected = urlsplit(selected_url)
                matches = target == expected or _only_attribution_added(expected, target)
            else:
                values = [v for _, v in parse_qsl(target.query, max_num_fields=64, errors='strict')]
                matches = self.query in values or self.query in unquote(target.path, errors='strict').split('/')
        except (KeyError, TypeError, ValueError, PublicPageUnavailable):
            return None
        return new[0]['id'] if matches else None

    def visible_results(self, page):
        if (self.result is None or page['url'] != self.result['url'] or _active_tab(page) != self.result['tab']
                or self.detail is not None):
            return {}
        return _results(page, self.query, self.scope)

    def update(self, before, after, action, state):
        outcome = after.get('action_result') or {}
        evidence = outcome.get('evidence')
        observed = outcome.get('state') == 'observed'
        self.last_action = action['action']
        self.fill_attempted = self.fill_attempted or action['action'] == 'fill_query'
        self.opened_tab = None
        before_filled = any(control.get('query_filled') is True for control in before['controls'])
        after_filled = any(control.get('query_filled') is True for control in after['controls'])
        if observed and evidence == 'input' and after_filled:
            state['search_filled'] = True
        if observed and outcome.get('submitted_query') is True:
            self.opened_tab = self._new_tab(before, after)
            self.submission = {'before_url': before['url'], 'before_links': {
                candidate['href'] for candidate in _results(before, self.query, self.scope).values()}}
            state['search_submitted_url'] = after['url']
        if observed and self.submission is not None and self.result is None:
            matches = _results(after, self.query, self.scope)
            original = self.submission
            new_links = {candidate['href'] for candidate in matches.values()} - original['before_links']
            if matches and (after['url'] != original['before_url'] or new_links):
                self.result = {'url': after['url'], 'title': after['title'], 'tab': _active_tab(after)}
                state['search_result_url'] = self.result['url']
                self.opened_tab = None
        if observed and self.result is not None and self.detail is None:
            if action['action'] == 'click':
                self.candidate = self.visible_results(before).get(action.get('target'))
                self.candidate_tabs = {_active_tab(before)} | (_tab_ids(after) - _tab_ids(before))
                if self.candidate:
                    self.opened_tab = self._new_tab(before, after, self.candidate['href'])
            candidate = self.candidate
            if candidate and _active_tab(after) in self.candidate_tabs:
                proof = self._detail_proof(after, candidate)
                if proof is not None:
                    self.detail = {**candidate, 'url': after['url'], 'title': after['title'], **proof}
                    state['search_detail'] = self.detail
        meaningful = observed and (evidence in {'navigation', 'document', 'tab'}
                                   or (evidence == 'input' and after_filled and not before_filled)
                                   or (evidence == 'pixels' and action['action'] == 'scroll'))
        self.no_progress = 0 if meaningful else self.no_progress + 1
        return {'outcome': 'stale' if outcome.get('state') == 'stale' else 'observed',
                'evidence': evidence, 'progress': bool(meaningful),
                'submitted_query': outcome.get('submitted_query') is True}

    def _detail_proof(self, page, candidate):
        url = self.scope.require(page['url'])
        if url == self.scope.require(self.result['url']) or not page['text'].strip():
            return None
        expected = urlsplit(candidate['href'])
        actual = urlsplit(url)
        label = _compact(candidate['label'])
        label_matches = bool(label and (label in _compact(page['title']) or label in _compact(page['text'])))
        if actual == expected:
            return {} if label_matches or query_related(self.query, page['title']) else None
        canonical = page.get('canonical_url')
        if not isinstance(canonical, str) or not canonical or not label_matches or not _only_attribution_added(expected, actual):
            return None
        try:
            if urlsplit(canonical).fragment or self.scope.require(canonical) != candidate['href']:
                return None
        except (PublicPageUnavailable, ValueError):
            return None
        return {'canonical_url': candidate['href']}
