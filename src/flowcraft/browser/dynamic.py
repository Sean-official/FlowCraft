"""Owned offline browser sessions with optional host-mediated public resources."""
from __future__ import annotations

import base64
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
import json
import os
from queue import Empty, Full, Queue
import re
import shutil
import subprocess
from threading import Event, Lock, Thread
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from PIL import Image

from flowcraft.execution.file_policy import ReplayBlocked
from flowcraft.execution.process_environment import helper_environment
from flowcraft.paths import PROJECT_ROOT

from .errors import PublicNetworkCleanupUnconfirmed, PublicNetworkError, PublicPageUnavailable
from .live_resources import LiveResourceBroker, RESOURCE_TIMEOUT, ResourceRefused
from .public_https import fetch_public_https
from .url_policy import PublicSiteBlocked, PublicSiteScope, require_public_url


WORKER = PROJECT_ROOT / 'scripts/dynamic_browser_worker.mjs'
MAX_ROUTES = 128
MAX_ROUTE_BYTES = 512 * 1024
MAX_SITE_BYTES = 8 * 1024 * 1024
MAX_WIRE_CHARS = 6 * 1024 * 1024
ACTION_TIMEOUT = 15
LIVE_ACTION_TIMEOUT = 20
CLEANUP_TIMEOUT = 22
MAX_PENDING_RESOURCES = 512
VIEWPORT = (1152, 768)
HTML_TYPES = {'text/html', 'application/xhtml+xml'}
_FORM_FIELD = re.compile(r'[A-Za-z0-9_.\[\]-]{1,120}')
_SENSITIVE_FIELD = re.compile(r'method|password|passwd|csrf|token|auth|secret|session|api[-_]?key', re.I)
FIXTURE_TYPES = HTML_TYPES | {
    'text/plain', 'application/json', 'text/css', 'text/javascript',
    'application/javascript', 'image/svg+xml',
}
BLOCK_MESSAGES = {
    'authentication': '页面出现需要身份验证的表面',
    'browser_dialog': '浏览器出现原生脚本对话框，当前只读操作已停止',
    'browser_unavailable': '本地后台浏览器组件不可用',
    'browser_timeout': '后台浏览器处理超时',
    'capture_failed': '本次后台页面无法可靠观察',
    'download': '后台网页只读会话不允许下载',
    'file_picker': '后台网页只读会话不允许选择本地文件',
    'fixture_unavailable': '没有已授权的动态测试页面，公网动态访问未启用',
    'invalid_action': '后台网页操作参数无效',
    'invalid_site': '后台网页环境配置无效或超出容量限制',
    'navigation_failed': '授权范围内的页面无法加载',
    'popup_scope': '无法核实新标签页来源或地址',
    'read_only': '网页发起了当前只读授权之外的操作',
    'resource_limit': '后台网页会话已达到页面或资源上限',
    'resource_type': '网页响应类型超出当前只读授权',
    'scope': '页面操作离开已授权的页面范围',
    'snapshot_unavailable': '公开 HTTPS 地址无法提供可读取的 HTML 快照',
}


class DynamicBrowserBlocked(PublicPageUnavailable):
    """The read session stopped or rejected an operation for a bounded reason."""

    def __init__(self, code: str, *, http_status=None):
        self.code = code if code in BLOCK_MESSAGES else 'capture_failed'
        self.http_status = http_status
        super().__init__(BLOCK_MESSAGES[self.code])


@dataclass(frozen=True)
class BrowserFixture:
    """One response of an installed, trusted synthetic HTTPS site."""

    body: str
    content_type: str = 'text/html; charset=utf-8'
    status: int = 200


@dataclass(frozen=True)
class BrowserObservation:
    page: dict
    png: bytes


def _search_url(form, query, scope):
    """Construct a GET from a fresh observation and authorized task keywords."""
    action = urlsplit(scope.require(form['action']))
    field = form['field']
    fixed = form['fixed']
    if (not isinstance(fixed, list) or len(fixed) > 12
            or any(not isinstance(pair, list) or len(pair) != 2 for pair in fixed)):
        raise ValueError
    params = [(field, query)]
    params.extend((name, value) for name, value in fixed)
    seen = set()
    for name, value in params:
        if (not _FORM_FIELD.fullmatch(name) or _SENSITIVE_FIELD.search(name) or name in seen
                or not isinstance(value, str) or len(value) > 240 or any(ord(c) < 32 or ord(c) == 127 for c in value)):
            raise ValueError
        seen.add(name)
    return scope.require(urlunsplit(action._replace(query=urlencode(params), fragment='')))


def _fixture_routes(start: str, fixtures: Mapping[str, BrowserFixture] | None) -> dict:
    if fixtures is None:
        raise DynamicBrowserBlocked('fixture_unavailable')
    if not isinstance(fixtures, Mapping) or len(fixtures) > MAX_ROUTES:
        raise DynamicBrowserBlocked('invalid_site')
    origin = urlsplit(start).netloc
    total = 0
    routes = {}
    for requested, fixture in fixtures.items():
        if not isinstance(requested, str) or not isinstance(fixture, BrowserFixture):
            raise DynamicBrowserBlocked('invalid_site')
        try:
            url = require_public_url(requested)
        except PublicPageUnavailable:
            raise DynamicBrowserBlocked('invalid_site') from None
        if (urlsplit(url).netloc != origin or url in routes or not isinstance(fixture.body, str)
                or not isinstance(fixture.content_type, str) or type(fixture.status) is not int
                or not 200 <= fixture.status <= 599 or 300 <= fixture.status < 400):
            raise DynamicBrowserBlocked('invalid_site')
        content_type = fixture.content_type.partition(';')[0].strip().lower()
        if content_type not in FIXTURE_TYPES:
            raise DynamicBrowserBlocked('invalid_site')
        try:
            size = len(fixture.body.encode('utf-8'))
        except UnicodeError:
            raise DynamicBrowserBlocked('invalid_site') from None
        total += size
        if size > MAX_ROUTE_BYTES or total > MAX_SITE_BYTES:
            raise DynamicBrowserBlocked('invalid_site')
        routes[url] = {'body': fixture.body, 'content_type': content_type + '; charset=utf-8',
                       'status': fixture.status}
    if start not in routes:
        raise DynamicBrowserBlocked('fixture_unavailable')
    return routes


class _ResourceStopped(Exception):
    pass


@contextmanager
def _worker(check, broker=None):
    node = shutil.which('node')
    playwright = PROJECT_ROOT / 'frontend/node_modules/playwright/index.mjs'
    if not node or not WORKER.is_file() or not playwright.is_file():
        raise DynamicBrowserBlocked('browser_unavailable')
    check()
    try:
        process = subprocess.Popen(
            [node, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, cwd=PROJECT_ROOT, env=helper_environment(),
            text=True, encoding='utf-8',
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0,
        )
    except OSError:
        raise DynamicBrowserBlocked('browser_unavailable') from None
    receipts = Queue()
    outgoing = Queue(maxsize=64)
    cleanup = []
    stopped = Event()
    network_cleanup = Event()
    active = set()
    resources_lock = Lock()
    pools = {}
    if broker is not None:
        for lane, workers in (('page', 8), ('image', 4)):
            pools[lane] = ThreadPoolExecutor(max_workers=workers, thread_name_prefix='flowcraft-browser-' + lane)
    last_resource_id = 0

    def send(message):
        try:
            outgoing.put_nowait(message)
        except Full:
            raise DynamicBrowserBlocked('resource_limit') from None

    def write_messages():
        with process.stdin as stream:
            try:
                while (message := outgoing.get()) is not None:
                    if stopped.is_set() and message.get('op') == 'resource_result':
                        continue
                    stream.write(json.dumps(message, ensure_ascii=False) + '\n')
                    stream.flush()
                    if message.get('op') == 'close':
                        break
            except (OSError, ValueError):
                receipts.put(None)

    def resource_check():
        if stopped.is_set():
            raise _ResourceStopped()
        check()

    def read_resource(message, deadline):
        try:
            return broker.request(message, resource_check, deadline)
        except PublicNetworkCleanupUnconfirmed:
            network_cleanup.set()
            raise ReplayBlocked('后台网页网络请求回收未确认，需要核对') from None

    def resource_done(future, request_id):
        try:
            if not future.cancelled():
                reply = future.result()
                if not stopped.is_set():
                    send({'op': 'resource_result', 'id': request_id, **reply})
        except _ResourceStopped:
            pass
        except Exception as error:
            receipts.put(error)
        finally:
            with resources_lock:
                active.discard(future)

    def start_resource(message):
        nonlocal last_resource_id
        if stopped.is_set():
            return
        request_id = message.get('id')
        if not pools or type(request_id) is not int or not last_resource_id < request_id <= 2**31 - 1:
            raise ValueError
        last_resource_id = request_id
        pool = pools['image' if message.get('resource_type') == 'image' else 'page']
        with resources_lock:
            if stopped.is_set():
                return
            if len(active) >= MAX_PENDING_RESOURCES:
                raise ValueError
            future = pool.submit(read_resource, message, monotonic() + RESOURCE_TIMEOUT)
            active.add(future)
        future.add_done_callback(lambda result: resource_done(result, request_id))

    def read_receipts():
        try:
            with process.stdout as stream:
                while (line := stream.readline(MAX_WIRE_CHARS)) and line.endswith('\n'):
                    message = json.loads(line)
                    if not isinstance(message, dict):
                        break
                    if 'cleanup_confirmed' in message:
                        cleanup.append(message['cleanup_confirmed'])
                    elif message.get('event') == 'resource':
                        start_resource(message)
                    else:
                        receipts.put(message)
        except (OSError, ValueError):
            pass
        finally:
            receipts.put(None)

    def request(message):
        check()
        deadline = monotonic() + (LIVE_ACTION_TIMEOUT if broker is not None else ACTION_TIMEOUT)
        send(message)
        while monotonic() < deadline:
            check()
            try:
                receipt = receipts.get(timeout=0.05)
            except Empty:
                continue
            if receipt is None:
                raise DynamicBrowserBlocked('browser_unavailable')
            if isinstance(receipt, Exception):
                raise receipt
            if 'blocked' in receipt:
                error = PublicNetworkError.from_receipt(receipt.get('network_error'))
                if error:
                    if broker is not None:
                        raise error
                    if receipt['blocked'] == 'navigation_failed' and error.code == 'network_response' and error.http_status in {404, 410}:
                        raise DynamicBrowserBlocked('navigation_failed', http_status=error.http_status)
                raise DynamicBrowserBlocked(receipt['blocked'])
            return receipt
        raise DynamicBrowserBlocked('browser_timeout')

    reader = Thread(target=read_receipts, daemon=True)
    writer = Thread(target=write_messages, daemon=True)
    writer.start()
    reader.start()
    try:
        yield request
    finally:
        with resources_lock:
            stopped.set()
        for pool in pools.values():
            pool.shutdown(wait=False, cancel_futures=True)
        try:
            try:
                outgoing.put({'op': 'close'}, timeout=1)
            except Full:
                pass  # Cleanup remains unconfirmed if the helper cannot acknowledge.
            process.wait(timeout=CLEANUP_TIMEOUT)
        except subprocess.TimeoutExpired:
            # The Popen handle identifies only this helper. The browser still needs reconciliation.
            with suppress(OSError, subprocess.SubprocessError):
                process.kill()
                process.wait(timeout=2)
            raise ReplayBlocked('后台网页资源回收未确认，需要核对') from None
        finally:
            with suppress(Full):
                outgoing.put_nowait(None)
            writer.join(timeout=2)
            reader.join(timeout=2)
            if pools:
                with resources_lock:
                    pending = set(active)
                _, unfinished = wait(pending, timeout=2)
                if unfinished or network_cleanup.is_set():
                    raise ReplayBlocked('后台网页网络请求回收未确认，需要核对') from None
        if (reader.is_alive() or writer.is_alive() or len(cleanup) != 1
                or cleanup[0] is not True or process.returncode != 0):
            raise ReplayBlocked('后台网页资源回收未确认，需要核对')


class _BrowserSession:
    def __init__(self, request, check, *, start, mode, scope, query, broker=None):
        self._request = request
        self._check = check
        self._scope = scope if scope is not None else PublicSiteScope.exact_origin(start)
        self._boundary = {'scope': scope} if scope is not None else {'origin': self._scope.value}
        self._mode = mode
        self._query = query
        self._broker = broker
        self._frame = None
        self._links = {}
        self._searches = {}
        self._blocked = {}
        self._snapshots = {}
        self._snapshot_bytes = 0

    def _snapshot(self, url):
        try:
            requested = self._scope.require(url)
        except PublicPageUnavailable:
            raise DynamicBrowserBlocked('scope') from None
        if requested in self._snapshots:
            return self._snapshots[requested], {}
        try:
            source, media, body = fetch_public_https(requested, self._check, **self._boundary)
            source = self._scope.require(source)
        except PublicSiteBlocked:
            raise DynamicBrowserBlocked('scope') from None
        except PublicPageUnavailable as error:
            if getattr(error, 'code', None) is not None:
                raise
            raise DynamicBrowserBlocked('snapshot_unavailable') from None
        if media not in HTML_TYPES:
            raise DynamicBrowserBlocked('snapshot_unavailable')
        loaded = datetime.now(timezone.utc).isoformat()
        routes = {}
        size = len(body.encode('utf-8'))
        if self._snapshots.get(source) != source:
            routes[source] = {'body': body, 'content_type': media + '; charset=utf-8', 'status': 200,
                              'collected_at': loaded}
        additions = {source: source, requested: source}
        if (len(self._snapshots.keys() | additions.keys()) > MAX_ROUTES or size > MAX_ROUTE_BYTES
                or self._snapshot_bytes + (size if source in routes else 0) > MAX_SITE_BYTES):
            raise DynamicBrowserBlocked('resource_limit')
        self._snapshot_bytes += size if source in routes else 0
        self._snapshots.update(additions)
        return source, routes

    def start(self, url, routes):
        if self._mode == 'snapshot':
            url, routes = self._snapshot(url)
        options = {'scope_value': self._scope.value, 'query': self._query} if self._mode == 'live' else {}
        message = self._request({
            'op': 'open', 'url': url, 'mode': self._mode, 'routes': routes,
            'site_scope': self._scope.kind == 'site', 'search_enabled': self._query is not None, **options,
        })
        if message.get('ready') is not True:
            raise DynamicBrowserBlocked('browser_unavailable')

    def _observe(self, request):
        receipt = self._request(request)
        try:
            page = receipt['page']
            if not isinstance(page, dict) or not isinstance(page['frame_id'], str):
                raise ValueError
            source = self._scope.require(page['url'])
            declared = page.pop('canonical_url', None)
            if self._mode == 'live' and isinstance(declared, str) and len(declared) <= 2048:
                try:
                    parts = urlsplit(declared)
                    query_fields = parse_qsl(parts.query, keep_blank_values=True, max_num_fields=24)
                    if (not parts.fragment and parts.netloc == urlsplit(source).netloc
                            and all(_FORM_FIELD.fullmatch(key) and not _SENSITIVE_FIELD.search(key) for key, _ in query_fields)):
                        page['canonical_url'] = self._scope.require(declared)
                except (ValueError, PublicPageUnavailable):
                    pass
            png = base64.b64decode(receipt['png'], validate=True)
            with Image.open(BytesIO(png)) as image:
                if image.format != 'PNG' or image.size != VIEWPORT:
                    raise ValueError
                image.verify()
            links, searches, blocked = self._observed_targets(page, receipt.get('search_forms', {}))
        except (TypeError, KeyError, AttributeError, ValueError, OSError, PublicPageUnavailable):
            raise DynamicBrowserBlocked('capture_failed') from None
        self._frame = page['frame_id']
        self._links = links
        self._searches = searches
        self._blocked = blocked
        if self._broker is not None:
            page['network'] = self._broker.diagnostics()
        return BrowserObservation(page, png)

    def _observed_targets(self, page, forms):
        links, searches, blocked = {}, {}, {}
        for control in page['controls']:
            target = control['id']
            href = control['href']
            if href:
                try:
                    self._scope.require(href)
                except PublicPageUnavailable:
                    control.update(href=None, blocked='scope')
                else:
                    links[target] = href
            if self._mode == 'snapshot' and self._query is not None and control['role'] == 'search':
                form = forms.get(target)
                try:
                    searches[target] = (form, _search_url(form, self._query, self._scope))
                except PublicPageUnavailable:
                    control['blocked'] = 'scope'
                except (TypeError, ValueError, KeyError):
                    control['blocked'] = 'read_only'
            if control['blocked']:
                blocked[target] = control['blocked']
        return links, searches, blocked

    def observe(self) -> BrowserObservation:
        return self._observe({'op': 'observe'})

    def act(self, action: dict) -> BrowserObservation:
        """Dispatch one bounded action against the latest observation."""
        if not isinstance(action, dict):
            raise DynamicBrowserBlocked('invalid_action')
        kind = action.get('action')
        fields = {
            'click': {'target'}, 'search': {'target'}, 'switch_tab': {'target'}, 'scroll': {'direction', 'amount'},
            'wait': set(), 'back': set(),
        }
        if self._mode == 'live':
            del fields['search']
            fields.update(fill_query={'target'}, press_enter={'target'})
        if kind == 'wait' and 'text' in action:
            text = action['text']
            if (not isinstance(text, str) or not 1 <= len(text.strip()) <= 160 or len(text) > 160
                    or any(ord(char) < 32 for char in text)):
                raise DynamicBrowserBlocked('invalid_action')
            fields['wait'] = {'text'}
        if (not isinstance(kind, str) or kind not in fields
                or set(action) != fields[kind] | {'action', 'frame_id'}
                or not isinstance(action['frame_id'], str) or len(action['frame_id']) > 64):
            raise DynamicBrowserBlocked('invalid_action')
        if 'target' in action and (not isinstance(action['target'], str) or not 1 <= len(action['target']) <= 64):
            raise DynamicBrowserBlocked('invalid_action')
        if kind == 'scroll' and (action['direction'] not in ('up', 'down', 'left', 'right')
                                 or type(action['amount']) is not int or not 1 <= action['amount'] <= 3):
            raise DynamicBrowserBlocked('invalid_action')
        if kind == 'search' and self._query is None:
            raise DynamicBrowserBlocked('invalid_action')
        if kind in {'fill_query', 'press_enter'}:
            return self._observe({'op': 'act', 'action': action, 'query': self._query})
        routes = {}
        navigation = None
        if self._mode == 'snapshot' and action['frame_id'] == self._frame and kind in ('click', 'search'):
            target = action['target']
            if target in self._blocked:
                raise DynamicBrowserBlocked(self._blocked[target])
            if kind == 'search':
                search = self._searches.get(target)
                if search is None:
                    raise DynamicBrowserBlocked('invalid_action')
                form, href = search
                binding = {'search': form}
            else:
                href = self._links.get(target)
                binding = {'href': href}
            if href is not None:
                # Confirm the live binding before issuing even a credential-free broker GET.
                offer = self._request({'op': 'prepare_snapshot', 'action': action})
                if offer == binding:
                    source, routes = self._snapshot(href)
                    fragment = urlsplit(href).fragment
                    navigation = {**binding, 'url': source + ('#' + fragment if fragment else '')}
        return self._observe({'op': 'act', 'action': action, 'routes': routes, 'navigation': navigation})


@contextmanager
def dynamic_browser(start_url, *, check, fixtures=None, mode='fixture', scope=None, query=None):
    """Open an owned session under the mode explicitly admitted by its caller."""
    if (mode not in ('fixture', 'snapshot', 'live') or (mode != 'fixture' and fixtures is not None)
            or (mode == 'live' and (not isinstance(scope, PublicSiteScope) or query is None))
            or (mode == 'fixture' and (scope is not None or query is not None))):
        raise DynamicBrowserBlocked('invalid_site')
    if query is not None and (not isinstance(query, str) or not query.strip() or len(query) > 240
                              or any(ord(c) < 32 or ord(c) == 127 for c in query)):
        raise DynamicBrowserBlocked('invalid_action')
    if not isinstance(start_url, str):
        raise DynamicBrowserBlocked('scope')
    try:
        start = scope.require(start_url) if scope is not None else require_public_url(start_url)
    except (TypeError, PublicPageUnavailable):
        raise DynamicBrowserBlocked('scope') from None
    routes = _fixture_routes(start, fixtures) if mode == 'fixture' else None
    broker = LiveResourceBroker(scope) if mode == 'live' else None
    if broker is not None:
        try:
            prepared = broker.initial_document(start, check)['response']
        except PublicNetworkCleanupUnconfirmed:
            raise ReplayBlocked('后台网页网络请求回收未确认，需要核对') from None
        except ResourceRefused as error:
            raise DynamicBrowserBlocked(error.code) from None
        start = prepared['url']
        routes = {start: prepared}
    with (_worker(check, broker) if broker is not None else _worker(check)) as request:
        session = _BrowserSession(request, check, start=start, mode=mode, scope=scope, query=query, broker=broker)
        session.start(start, routes)
        yield session
