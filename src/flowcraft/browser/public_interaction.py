"""Verified public page interaction through the HTTPS broker and offline renderer."""
from urllib.parse import urlsplit

from .errors import PublicPageUnavailable
from .offline_renderer import public_page_renderer
from .public_https import fetch_public_https
from .public_pages import page_snapshot
from .url_policy import PublicSiteScope


def _action_url(candidate, scope, missing):
    if not isinstance(candidate, str):
        raise PublicPageUnavailable(missing)
    return scope.require(candidate)


def interact_public_page(url, *, filter_name=None, filter_value=None, next_pages=0, check, scope=None):
    """Apply an observed GET filter and walk an observed sequence of HTML pages."""
    discovery = {'filter_name': filter_name, 'filter_value': filter_value, 'need_next': next_pages > 0}

    def fetch_html(requested, origin=None):
        boundary = {'scope': scope} if scope is not None else {'origin': origin}
        source, media, markup = fetch_public_https(requested, check, **boundary)
        if scope is not None:
            source = scope.require(source)
        if media not in {'text/html', 'application/xhtml+xml'}:
            raise PublicPageUnavailable('网页操作需要可读回的 HTML 页面')
        return source, markup

    source, markup = fetch_html(url)
    origin = urlsplit(source).netloc
    actions_scope = scope if scope is not None else PublicSiteScope.exact_origin(source)
    visited = {source}
    actions = []
    applied = None

    def verify_filter(page):
        if applied is None:
            return
        observed = page.get('filter') or {}
        if (observed.get('selected') is not True or observed.get('field') != applied['field']
                or observed.get('value') != applied['value']):
            raise PublicPageUnavailable('结果页未显示已选择的筛选值')

    with public_page_renderer(check) as render:
        page = render(markup, source, interaction=discovery)
        if filter_name is not None:
            offer = page.get('filter') or {}
            requested = _action_url(offer.get('href'), actions_scope, '当前页没有唯一可用的公开 GET 筛选项')
            applied = {key: offer[key] for key in ('field', 'value', 'label')}
            discovery.update(filter_name=applied['field'], filter_value=applied['value'], value_only=True)
            source, markup = fetch_html(requested, origin)
            page = render(markup, source, interaction=discovery)
            verify_filter(page)
            actions.append({'kind': 'filter', 'requested_url': requested, 'source_url': source, **applied})
            visited.update({requested, source})

        for page_index in range(next_pages):
            requested = _action_url(page.get('next_page'), actions_scope, '当前页没有唯一可用的下一页链接')
            if requested in visited:
                raise PublicPageUnavailable('下一页链接指向已读取的页面')
            source, markup = fetch_html(requested, origin)
            if source in visited:
                raise PublicPageUnavailable('下一页重定向回已读取的页面')
            request = {**discovery, 'need_next': page_index + 1 < next_pages}
            page = render(markup, source, interaction=request)
            verify_filter(page)
            actions.append({'kind': 'next_page', 'requested_url': requested, 'source_url': source})
            visited.update({requested, source})

    check()
    return {**page_snapshot(source, page, scope=scope), 'state': {'filter': applied, 'pages_advanced': next_pages},
            'actions': actions}, 'isolated_edge'
