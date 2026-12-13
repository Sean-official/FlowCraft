"""Host authorization for requests from a network-isolated live browser."""

import base64
from collections import Counter
from datetime import datetime, timezone
from email.message import Message
from html.parser import HTMLParser
import re
from threading import Lock
from time import monotonic
from urllib.parse import parse_qsl, urljoin, urlsplit

from .errors import PublicNetworkError, PublicPageUnavailable
from .public_https import fetch_public_resource
from .url_policy import PublicSiteBlocked, require_public_url


MAX_REQUESTS = 384
MAX_DOCUMENTS = 24
MAX_BYTES = 48 * 1024 * 1024
MAX_REFERENCES = 4096
RESOURCE_TIMEOUT = 7
_MAX_KIB = {'document': 1024, 'stylesheet': 768, 'script': 3072, 'image': 1024, 'font': 1024, 'data': 1024}
_TYPES = {
    'document': {'text/html', 'application/xhtml+xml'},
    'stylesheet': {'text/css'},
    'script': {'text/javascript', 'application/javascript', 'application/ecmascript', 'text/ecmascript',
               'application/x-javascript'},
    'image': {'image/avif', 'image/webp', 'image/png', 'image/jpeg', 'image/svg+xml', 'image/gif',
              'image/x-icon', 'image/vnd.microsoft.icon', 'image/bmp'},
    'font': {'font/woff', 'font/woff2', 'font/ttf', 'font/otf', 'application/font-woff',
             'application/font-woff2', 'application/x-font-woff', 'application/x-font-ttf',
             'application/x-font-opentype', 'application/vnd.ms-fontobject'},
    'data': {'application/json', 'text/plain', 'application/xml', 'text/xml'},
}
_TYPES_FROM_REQUEST = {'xhr': 'data', 'fetch': 'data'}
_METHOD_OVERRIDES = {'_method', 'method', 'http_method', '_http_method', 'x-http-method-override'}
_FONT_EXTENSION = re.compile(r'\.(?:woff2?|[ot]tf|eot)$', re.I)
_CSS_COMMENT = re.compile(r'/\*.*?\*/', re.S)
_CSS_IMPORT = re.compile(r"""@import\s+(?:"([^"]+)"|'([^']+)')""", re.I)
_CSS_URL = re.compile(r"""(@import\s+)?url\(\s*(?:"([^"]+)"|'([^']+)'|([^()\s"']+))\s*\)""", re.I)
_CHARSET = re.compile(r'[A-Za-z0-9_.-]{1,40}')
_JSON_MEDIA = re.compile(r'application/[a-z0-9!#$&^_.-]+\+json')


class ResourceRefused(PublicPageUnavailable):
    def __init__(self, reason):
        self.code = reason
        super().__init__(reason)


def _origin(url):
    return 'https://' + urlsplit(url).netloc


def _readonly_url(url):
    try:
        canonical = require_public_url(url)
    except PublicPageUnavailable:
        raise PublicSiteBlocked() from None
    try:
        fields = parse_qsl(urlsplit(canonical).query, max_num_fields=128, keep_blank_values=True)
    except ValueError:
        raise ResourceRefused('read_only') from None
    if any(name.lower() in _METHOD_OVERRIDES for name, _ in fields):
        raise ResourceRefused('read_only')
    return canonical


def _css_references(source):
    source = _CSS_COMMENT.sub('', source)
    for match in _CSS_IMPORT.finditer(source):
        double_quoted, single_quoted = match.groups()
        yield 'stylesheet', double_quoted or single_quoted
    for match in _CSS_URL.finditer(source):
        imported, double_quoted, single_quoted, unquoted = match.groups()
        ref = double_quoted or single_quoted or unquoted
        try:
            path = urlsplit(ref).path
        except ValueError:
            continue
        kind = 'stylesheet' if imported else 'font' if _FONT_EXTENSION.search(path) else 'image'
        yield kind, ref


class _DocumentReferences(HTMLParser):
    def __init__(self):
        super().__init__()
        self.references = set()
        self.in_style = False

    def add(self, kind, value):
        if value and len(self.references) < MAX_REFERENCES:
            self.references.add((kind, value))

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'style':
            self.in_style = True
        elif tag == 'script':
            self.add('script', values.get('src'))
        elif tag in {'img', 'source'}:
            self.add('image', values.get('src'))
            for entry in (values.get('srcset') or '').split(','):
                ref = entry.strip().partition(' ')[0]
                self.add('image', ref)
        elif tag == 'link':
            rel = (values.get('rel') or '').lower().split()
            if 'stylesheet' in rel:
                self.add('stylesheet', values.get('href'))
            elif 'modulepreload' in rel:
                self.add('script', values.get('href'))
            elif 'icon' in rel:
                self.add('image', values.get('href'))
            elif 'preload' in rel and values.get('as') in {'script', 'style', 'image', 'font'}:
                self.add('stylesheet' if values['as'] == 'style' else values['as'], values.get('href'))
        for kind, ref in _css_references(values.get('style') or ''):
            self.add(kind, ref)

    def handle_endtag(self, tag):
        if tag == 'style':
            self.in_style = False

    def handle_data(self, data):
        if self.in_style:
            for kind, ref in _css_references(data):
                self.add(kind, ref)


def _accepted_content_type(kind, value):
    if (not isinstance(value, str) or len(value) > 512 or not value.isascii()
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        raise ResourceRefused('resource_type')
    media = value.partition(';')[0].strip().lower()
    if media not in _TYPES[kind] and (kind != 'data' or not _JSON_MEDIA.fullmatch(media)):
        raise ResourceRefused('resource_type')
    headers = Message()
    headers['Content-Type'] = value
    charset = headers.get_content_charset()
    if charset is not None and _CHARSET.fullmatch(charset):
        return media + '; charset=' + charset, charset
    return media, 'utf-8-sig'


class LiveResourceBroker:
    def __init__(self, scope):
        self.scope = scope
        self._lock = Lock()
        self._requests = 0
        self._bytes = 0
        self._documents = 0
        self._origins = set()
        self._grants = set()
        self._accepted = Counter()
        self._refused = Counter()

    def diagnostics(self):
        with self._lock:
            return {'accepted': dict(self._accepted), 'refused': dict(self._refused), 'bytes': self._bytes}

    def initial_document(self, url, check):
        return self._read(url, 'document', None, check, monotonic() + RESOURCE_TIMEOUT)

    def request(self, event, check, deadline):
        """Interpret only the worker's browser request metadata."""
        try:
            if event.get('method') != 'GET':
                raise ResourceRefused('read_only')
            resource_type = event.get('resource_type')
            if not isinstance(resource_type, str) or type(event.get('navigation')) is not bool:
                raise ResourceRefused('invalid_action')
            kind = _TYPES_FROM_REQUEST.get(resource_type, resource_type)
            if kind not in _TYPES or event['navigation'] != (kind == 'document'):
                raise ResourceRefused('resource_type')
            return self._read(event.get('url'), kind, event.get('source_url'), check, deadline)
        except PublicPageUnavailable as error:
            reason = getattr(error, 'code', 'navigation_failed')
            with self._lock:
                self._refused[reason] += 1
            result = {'blocked': _worker_reason(reason)}
            if isinstance(error, PublicNetworkError):
                result['network_error'] = error.receipt()
            return result

    def _request_started(self):
        with self._lock:
            if self._requests >= MAX_REQUESTS or self._bytes >= MAX_BYTES:
                raise ResourceRefused('resource_limit')
            self._requests += 1

    def _read_bytes(self, size):
        with self._lock:
            self._bytes += size
            if self._bytes > MAX_BYTES:
                raise ResourceRefused('resource_limit')

    def _read(self, url, kind, source_url, check, deadline):
        check()
        requested = _readonly_url(url)
        requester = _origin(self.scope.require(source_url)) if source_url is not None else None
        with self._lock:
            if self._requests >= MAX_REQUESTS or self._bytes >= MAX_BYTES:
                raise ResourceRefused('resource_limit')
            if kind == 'document':
                if self._documents >= MAX_DOCUMENTS:
                    raise ResourceRefused('resource_limit')
                self._documents += 1
            elif requester not in self._origins:
                raise ResourceRefused('scope')
        require = self._authorize(requested, kind, requester)
        response = fetch_public_resource(
            requested, check, require=require, kind=kind, deadline=min(deadline, monotonic() + RESOURCE_TIMEOUT),
            max_bytes=_MAX_KIB[kind] * 1024, request_started=self._request_started, read_bytes=self._read_bytes,
        )
        check()
        content_type, charset = _accepted_content_type(kind, response.content_type)
        if kind == 'document':
            requester = _origin(response.url)
        references = self._references(kind, response.url, response.body, charset)
        with self._lock:
            if kind == 'document':
                self._origins.add(requester)
            for ref_type, ref in references:
                if len(self._grants) >= MAX_REFERENCES:
                    break
                self._grants.add((requester, ref_type, ref))
            self._accepted[kind] += 1
        cors = response.allow_origin
        return {'response': {'url': response.url, 'status': 200, 'content_type': content_type,
                             'body_base64': base64.b64encode(response.body).decode('ascii'),
                             'headers': {'access-control-allow-origin': cors} if cors in ('*', requester) and cors else {},
                             'collected_at': datetime.now(timezone.utc).isoformat()}}

    def _authorize(self, url, kind, requester):
        if kind == 'document':
            self.scope.require(url)
            return lambda target: self.scope.require(_readonly_url(target))
        try:
            self.scope.require(url)
        except PublicSiteBlocked:
            with self._lock:
                anchored = (requester, kind, url) in self._grants
            if kind == 'data' or not anchored:
                raise

        # Subresource bodies are replayed at their original URL in Edge. Limit
        # redirects to this base so relative URLs and CORS retain their meaning.
        base = urljoin(url, '.')

        def require(target):
            target = _readonly_url(target)
            if urljoin(target, '.') != base:
                raise PublicSiteBlocked()
            return target

        return require

    @staticmethod
    def _references(kind, source, body, charset):
        if kind not in {'document', 'stylesheet'}:
            return ()
        try:
            text = body.decode(charset, 'replace')
        except (LookupError, UnicodeError):
            text = body.decode('utf-8-sig', 'replace')
        if kind == 'document':
            parser = _DocumentReferences()
            parser.feed(text)
            references = parser.references
        else:
            references = _css_references(text)
        result = []
        for kind, value in references:
            if len(result) >= MAX_REFERENCES:
                break
            try:
                target = _readonly_url(urljoin(source, value))
            except (PublicPageUnavailable, ValueError):
                continue
            result.append((kind, target))
        return result


def _worker_reason(reason):
    return {
        'network_auth': 'authentication',
        'network_proxy_auth': 'authentication',
        'network_download': 'download',
        'network_response_limit': 'resource_type',
        'network_destination': 'scope',
    }.get(reason, reason if reason in {
        'resource_type', 'resource_limit', 'read_only', 'scope', 'invalid_action',
    } else 'navigation_failed')
