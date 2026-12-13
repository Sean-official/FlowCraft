"""Expose public browser reads to the legacy goal runner."""
from contextlib import contextmanager
from urllib.parse import urlencode
from xml.etree import ElementTree

from pydantic import Field

from flowcraft.browser.errors import PublicPageUnavailable
from flowcraft.browser.public_https import fetch_public_https
from flowcraft.browser.public_pages import MAX_OFFSETS, read_public_page
from flowcraft.browser.url_policy import PublicSiteScope, require_public_url
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.legacy.goal_executor import GoalObservation, GoalOperation, GoalSource, GoalUnavailable


class Search(FrozenModel):
    query: str = Field(min_length=2, max_length=300)


class PageExcerpt(FrozenModel):
    offset: int = Field(default=0, ge=0, le=MAX_OFFSETS, strict=True)


class OpenPage(PageExcerpt):
    url: str = Field(max_length=2048)


class OpenInput(PageExcerpt):
    name: str = Field(min_length=1, max_length=64)


def _search(context, args):
    query = args.query.strip()
    if len(query) < 2:
        raise GoalUnavailable('请提供搜索关键词')
    url = 'https://www.bing.com/search?' + urlencode({'q': query, 'format': 'rss'})
    try:
        _, media, xml = fetch_public_https(url, context.control.check)
    except PublicPageUnavailable as error:
        raise GoalUnavailable(str(error)) from None
    if 'xml' not in media or '<!DOCTYPE' in xml.upper():
        raise GoalUnavailable('公共搜索服务未提供可读取的结果')
    try:
        pairs = []
        for item in ElementTree.fromstring(xml).iterfind('./channel/item'):
            try:
                locator = require_public_url(item.findtext('link', ''))
            except PublicPageUnavailable:
                continue
            pairs.append({'title': item.findtext('title', '')[:240], 'url': locator})
            if len(pairs) >= 12:
                break
    except ElementTree.ParseError:
        raise GoalUnavailable('公共搜索服务未提供可读取的结果') from None
    return GoalObservation({'results': pairs}, backend='public_https_search')


def _open(context, args, *, scope=None):
    try:
        page, backend = read_public_page(args.url, offset=args.offset, check=context.control.check, scope=scope)
    except PublicPageUnavailable as error:
        raise GoalUnavailable(str(error)) from None
    source = GoalSource(kind='web', locator=page['url'], title=page['title'] or None,
                        anchor=f"chars {args.offset}–{args.offset + len(page['text'])}")
    return GoalObservation(page, (source,), backend)


@contextmanager
def public_browser(context):
    if not context.authorization.browser:
        yield ()
        return
    inputs = {}
    for name, value in context.frozen_inputs:
        if not value.startswith('https://'):
            continue
        try:
            inputs[name] = require_public_url(value)
        except PublicPageUnavailable:
            continue

    operations = [
        GoalOperation('browser.search', '搜索公开网页。搜索结果只作为候选来源。', Search, _search, 'browser',
                      external_request=True),
        GoalOperation('browser.open', '读取 HTTPS 公开页面或常见纯文本格式，返回正文片段、链接和继续读取的偏移量。',
                      OpenPage, _open, 'browser', external_request=True),
    ]
    if inputs:
        def open_input(ctx, args):
            if args.name not in inputs:
                raise GoalUnavailable('运行没有登记这个公开来源')
            # Only the exact frozen URL can reach the network. The offset
            # selects text locally after receiving the response.
            return _open(ctx, OpenPage(url=inputs[args.name], offset=args.offset),
                         scope=PublicSiteScope.legacy_origin(inputs[args.name]))

        operations.append(GoalOperation(
            'browser.open_input', '读取计划中已登记的公开来源，可用输入名：' + ', '.join(inputs),
            OpenInput, open_input, 'browser', external_request=True, bound_public_input=True,
        ))
    yield operations
