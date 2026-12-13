"""Mechanical read-only navigation towards the requested ranking evidence."""
import re
import unicodedata

from flowcraft.browser.errors import PublicPageUnavailable


def _words(label):
    return ' '.join(unicodedata.normalize('NFKC', label).casefold().split())


def _requested_sort(label, metric, direction):
    name = _words(metric)
    text = _words(label)
    if not name:
        return False
    metric = re.escape(name)
    order = (r'descending|desc|high(?:est)?\s+to\s+low(?:est)?|从高到低|由高到低|降序'
             if direction == 'desc' else
             r'ascending|asc|low(?:est)?\s+to\s+high(?:est)?|从低到高|由低到高|升序')
    form = rf'(?:sort(?:ed)? by\s+|按)?{metric}[\s,:(-]*(?:{order})\)?(?:排序)?'
    if re.fullmatch(form, text):
        return True
    short = name
    if name.endswith(('量', '数')) and len(name) > 2:
        short = name[:-1]
    emphases = ('最高', '最多') if direction == 'desc' else ('最低', '最少')
    labels = {value + emphasis for value in (name, short) for emphasis in emphases}
    labels.update(emphasis + value for value in (name, short) for emphasis in emphases)
    english = ('most', 'highest') if direction == 'desc' else ('least', 'lowest')
    return text in labels or any(text == prefix + ' ' + name for prefix in english)


def rank_navigation(page, spec, state, scope, *, is_next):
    """Return only an observed, unambiguous link; the collector still proves the result."""
    if page.get('controls_truncated', page.get('truncated')) or len(state['records']) >= state['limit']:
        return None
    links = []
    for item in page['controls']:
        if item.get('role') != 'link' or not item.get('href') or item.get('blocked'):
            continue
        try:
            address = scope.require(item['href'])
        except PublicPageUnavailable:
            continue
        links.append((item, address))
    tried = {(entry['from'], entry['to']) for entry in state.get('rank_routes', ())}
    sort_links = [(item, address) for item, address in links
                  if _requested_sort(item.get('label', ''), spec.rank_by, spec.rank_direction)]
    candidates = sort_links
    method = 'sort'
    active = any(item.get('selected') or address == page['url'] for item, address in sort_links)
    if not sort_links or active or state['records']:
        coverage = state.get('coverage', {})
        handled = {row['url'] for row in state['records']} | set(state.get('skipped', ()))
        list_observed = (
            page.get('ranking') or page['url'] == state.get('search_result_url')
            or any(entry['to'] == page['url'] for entry in state.get('rank_routes', ()))
            or any(address in handled for _, address in links)
        )
        if not list_observed:
            return None
        handled.update(address for _, address in sort_links)
        if any(address != page['url'] and address not in handled and not is_next(item) for item, address in links):
            return None  # An unprocessed detail or another navigation route remains on this page.
        visited = set(coverage.get('visited_pages', ()))
        candidates = [(item, address) for item, address in links if is_next(item) and address not in visited]
        method = 'next'
    if len({address for _, address in candidates}) != 1:
        return None
    item, address = candidates[0]
    if address == page['url'] or (page['url'], address) in tried:
        return None
    return {'from': page['url'], 'to': address, 'method': method}, {'kind': 'act', 'action': {
        'action': 'click', 'target': item['id']}}
