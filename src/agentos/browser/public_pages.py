"""Read and normalize excerpts and links from public pages."""
from .errors import PublicPageUnavailable
from .offline_renderer import MAX_TEXT, public_page_renderer
from .public_https import fetch_public_https
from .static_html import static_excerpt
from .url_policy import require_public_url


MAX_OFFSETS = 150000


def page_snapshot(url, page, offset=0, *, scope=None):
    links = []
    admit = scope.require if scope is not None else require_public_url
    for link in page['links']:
        try:
            locator = admit(link['url'])
        except PublicPageUnavailable:
            continue
        links.append({'text': link['text'], 'url': locator})
    end = offset + MAX_TEXT
    length = page['length']
    return {'url': url, 'title': page['title'], 'offset': offset, 'text': page['text'], 'links': links,
            'next_offset': end if end < min(length, MAX_OFFSETS) else None, 'truncated': end < length}


def read_public_page(url, *, offset=0, check, scope=None):
    """Read an excerpt of a public page and return its canonical address and backend."""
    boundary = {'scope': scope} if scope is not None else {}
    url, media, content = fetch_public_https(url, check, **boundary)
    if scope is not None:
        url = scope.require(url)
    if media in {'text/html', 'application/xhtml+xml'}:
        page = static_excerpt(content, url, offset, MAX_TEXT, check)
        backend = 'local_html'
        if page is None:
            with public_page_renderer(check) as render:
                page = render(content, url, offset)
            backend = 'isolated_edge'
    elif media in {'text/plain', 'text/csv', 'text/markdown', 'application/json', 'application/xml', 'text/xml'}:
        page = {'title': '', 'text': content[offset:offset + MAX_TEXT], 'length': len(content), 'links': []}
        backend = 'public_https_read'
    else:
        raise PublicPageUnavailable('该公开资源的格式尚无法读取')
    snapshot = page_snapshot(url, page, offset, scope=scope)
    check()
    return snapshot, backend
