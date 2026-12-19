"""Propose an observed page-number link when the advertised next page is gone."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qsl, urlsplit

from flowcraft.browser.errors import PublicPageUnavailable
from flowcraft.browser.url_policy import PublicSiteScope
from flowcraft.execution.file_policy import Conflict
from flowcraft.records import json_digest
from flowcraft.workflows.browser_history import BrowserHistory
from flowcraft.workflows.definition import BrowserCollectionInputs

STRATEGY = 'observed-page-v1'
METHOD = 'browser.pagination'
USE_PAGE = 'use_observed_page'
DECLINE_PAGE = 'decline_observed_page'
POSITION_PATTERN = (
    r'第\s*(\d{1,4})\s*页\s*(?:[／/]\s*(?:共\s*)?|共\s*)(\d{1,4})\s*页'
    r'|\bpage\s+(\d{1,4})(?:\s+of\s+|\s*/\s*)(\d{1,4})\b'
)
_POSITION = re.compile(POSITION_PATTERN, re.I)
_PAGE_KEYS = {'page', 'p', 'pn', 'pageno', 'pagenum', 'pagenumber'}


def eligible(spec):
    # Search, rankings and explicit archive grants have their own proof rules.
    return (
        isinstance(spec, BrowserCollectionInputs)
        and spec.coverage == 'exhausted'
        and not spec.query
        and not spec.rank_by
        and not spec.archive_link_label
    )


def _position(page):
    pairs = {(int(a or c), int(b or d)) for a, b, c, d in _POSITION.findall(page['title'] + '\n' + page['text'])}
    return pairs.pop() if len(pairs) == 1 else None


def _parts(url):
    parts = urlsplit(url)
    numbers, filters = [], []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        if k.casefold() in _PAGE_KEYS:
            numbers.append((k, v))
        else:
            filters.append((k, v))
    return parts.path, filters, numbers


def _numbered_link(source, dest, current):
    """Never generate a URL. Only a page number may differ in the observed query."""
    path, filters, before = _parts(source)
    new_path, new_filters, after = _parts(dest)
    if len(after) != 1 or after[0][1] != str(current + 1):
        return False
    return (
        new_path == path
        and filters == new_filters
        and (before == [(after[0][0], str(current))] or not before and current == 1)
    )


def _retained_digest(state):
    return json_digest({k: state[k] for k in ('records', 'limit', 'turn', 'coverage', 'digest', 'skipped')})


def propose(state, spec, page, target, status, totals):
    if (
        status not in (404, 410)
        or not target
        or target.get('blocked')
        or target.get('role') != 'link'
        or page.get('truncated')
        or not state['records']
        or len(totals) != 1
    ):
        return None
    current, pages = _position(page) or (0, 0)
    (total,) = totals
    coverage = state['coverage']
    if (
        not 1 <= current < pages <= total <= state['limit']
        or len(state['records']) >= total
        or coverage['unreadable_pages']
        or any(values != [total] for values in coverage['reported_totals'].values())
    ):
        return None
    origin = PublicSiteScope.exact_origin(spec.url)
    try:
        source = origin.require(page['url'])
        failed = origin.require(target.get('href'))
        if coverage['pending_pages'] != [failed] or failed in coverage['visited_pages']:
            return None
        label = re.compile(rf'(?:{current + 1}|第\s*{current + 1}\s*页|page\s+{current + 1})', re.I)
        links = {
            origin.require(item.get('href'))
            for item in page['controls']
            if item.get('role') == 'link'
            and not item.get('blocked')
            and label.fullmatch((item.get('label') or '').strip())
        }
    except PublicPageUnavailable:
        return None
    if len(links) != 1:
        return None
    (link,) = links
    if link == failed or link in coverage['visited_pages'] or not _numbered_link(source, link, current):
        return None
    return {
        'source': source,
        'missing': failed,
        'link': link,
        'page': current + 1,
        'pages': pages,
        'total': total,
        'retained': len(state['records']),
        'retained_sha256': _retained_digest(state),
        'http_status': status,
    }


def stopped_offer(control, step, state):
    offer = state.get('page_offer')
    if (
        not offer
        or state.get('stop') != 'coverage'
        or state.get('end')
        or state.get('page_started')
        or state.get('browser_closed') is not True
    ):
        return None
    history = BrowserHistory(control, step)
    if (
        history.has_unknown()
        or not history.cleanup_confirmed()
        or _retained_digest(state) != offer['retained_sha256']
    ):
        raise Conflict('Browser records or session state changed before the page choice')
    return offer


def approved_page(control, step, state):
    journal = json.loads(control.setting('plan_revisions') or '{}')
    rows = [r for r in journal.get('entries', ()) if r['node_id'] == step and r['method'] == METHOD]
    if not rows and not state.get('page_offer'):
        return None
    offer = stopped_offer(control, step, state)
    if (
        not offer
        or len(rows) != 1
        or rows[0].get('selected') != USE_PAGE
        or rows[0]['evidence_sha256'] != json_digest(offer)
    ):
        raise Conflict('An unconfirmed or already attempted page cannot be reopened')
    return offer


def confirm_landing(offer, page, totals, coverage):
    if (
        page.get('truncated')
        or page['url'] != offer['link']
        or _position(page) != (offer['page'], offer['pages'])
        or totals != {offer['total']}
        or coverage['pending_pages'] != [offer['missing']]
    ):
        return False
    coverage['substituted_pages'] = [offer['missing']]
    coverage['pending_pages'] = []
    return True


def track_continuation(offer, page, coverage):
    """A detail page need not be numbered. A numbered list cannot skip a page or change its extent."""
    position = _position(page)
    if position is None:
        return True
    current, pages = position
    last = coverage.get('confirmed_through', offer['page'] - 1)
    if pages != offer['pages'] or not 1 <= current <= min(last + 1, pages):
        return False
    coverage['confirmed_through'] = max(last, current)
    return True


def reached_end(offer, page, coverage):
    return coverage.get('confirmed_through') == offer['pages'] and _position(page) == (
        offer['pages'],
        offer['pages'],
    )
