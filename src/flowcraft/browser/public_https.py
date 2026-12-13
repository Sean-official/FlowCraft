"""Bounded, credential-free public reads. The host authorizes every redirect."""
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from functools import partial
import http.client
import ipaddress
import os
import socket
import ssl
from time import monotonic
from urllib.parse import urljoin, urlsplit

from .errors import PublicNetworkError, PublicPageUnavailable
from .resource_body import ACCEPT_ENCODING, decode_resource_body, resource_encoding
from .url_policy import is_public_address, require_public_url


MAX_BYTES = 512 * 1024
TIMEOUT = 15
REDIRECT_STATUS = (301, 302, 303, 307, 308)
_WINDOWS = os.name == 'nt'
_SYSTEM_ALIAS_RANGE = ipaddress.IPv4Network('198.18.0.0/15')
_RESOLVER = ThreadPoolExecutor(max_workers=4, thread_name_prefix='flowcraft-public-dns')
_RESOURCE_ACCEPT = {
    'document': 'text/html,application/xhtml+xml',
    'stylesheet': 'text/css',
    'script': 'text/javascript,application/javascript',
    'image': 'image/avif,image/webp,image/png,image/jpeg,image/svg+xml,image/gif,image/*;q=0.8',
    'font': 'font/woff2,font/woff,font/ttf,font/otf,*/*;q=0.1',
    'data': 'application/json,text/plain,application/xml,text/xml',
    'attachment': 'application/pdf,text/csv,application/json,application/octet-stream,*/*;q=0.5',
}


@dataclass(frozen=True)
class PublicResourceResponse:
    url: str
    content_type: str | None
    body: bytes
    allow_origin: str | None = None


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise PublicNetworkError('network_timeout')
    return seconds


def _system_addresses(host, deadline, check):
    check()
    _remaining(deadline)
    future = _RESOLVER.submit(socket.getaddrinfo, host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    try:
        while not future.done():
            check()
            wait((future,), timeout=min(.1, _remaining(deadline)))
        return tuple(dict.fromkeys(ipaddress.ip_address(entry[4][0]) for entry in future.result()))
    except (ValueError, OSError):
        raise PublicNetworkError('network_dns') from None
    finally:
        future.cancel()


def _destinations(host, deadline, check, *, scoped):
    addresses = _system_addresses(host, deadline, check)
    if not addresses:
        raise PublicNetworkError('network_dns')
    if all(is_public_address(address) for address in addresses):
        return tuple(map(str, addresses))
    # A Windows network can represent a named site by a synthetic destination.
    # Accept only a scoped DNS name, never a literal, mixed answer or LAN address.
    # The OS owns this translation; TLS still authenticates the original hostname.
    if _WINDOWS and scoped and all(address in _SYSTEM_ALIAS_RANGE for address in addresses):
        try:
            ipaddress.ip_address(host)
        except ValueError:
            return tuple(map(str, addresses))
    raise PublicNetworkError('network_destination')


class PinnedHTTPS(http.client.HTTPSConnection):
    """Portable direct reader for hosts without the Windows system client."""
    def __init__(self, host, address, timeout):
        super().__init__(host, port=443, timeout=timeout, context=ssl.create_default_context())
        self.address = address

    def connect(self):
        sock = socket.create_connection((self.address, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def _read_once(url, address, deadline, check, *, kind=None, max_bytes=MAX_BYTES, read_bytes=None):
    accept = _RESOURCE_ACCEPT.get(kind) if kind is not None else None
    if _WINDOWS:
        from .windows_http import read_windows_response
        resource = {'resource_accept': accept, 'read_bytes': read_bytes} if kind is not None else {}
        if kind == 'attachment':
            resource['allow_attachment'] = True
        response = read_windows_response(url, check=check, deadline=deadline, max_bytes=max_bytes,
                                         validated_address=address,
                                         system_alias=ipaddress.ip_address(address) in _SYSTEM_ALIAS_RANGE,
                                         **resource)
        if kind is not None:
            return (response.status, response.location, response.content_type,
                    response.body, response.allow_origin)
        return response.status, response.location, response.media, response.content

    parts = urlsplit(url)
    connection = PinnedHTTPS(parts.hostname, address, _remaining(deadline))

    def check_body():
        check()
        return _remaining(deadline)

    try:
        target = parts.path + ('?' + parts.query if parts.query else '')
        headers = {'User-Agent': 'FlowCraft Public Reader/1.0',
                   'Accept-Encoding': ACCEPT_ENCODING if kind is not None else 'identity'}
        if accept is not None:
            headers['Accept'] = accept
        connection.request('GET', target, headers=headers)
        with connection.getresponse() as response:
            if response.status in REDIRECT_STATUS:
                return response.status, response.getheader('Location'), None, ''
            if response.status != 200:
                code = ({401: 'network_auth', 407: 'network_proxy_auth'}.get(response.status, 'network_response')
                        if kind is not None else 'network_response')
                status = response.status
                raise PublicNetworkError(code, http_status=status if kind is not None or status in {404, 410} else None)
            content_encoding = resource_encoding(response.getheader('Content-Encoding'), live=kind is not None)
            if kind is not None and kind != 'attachment':
                disposition = response.getheader('Content-Disposition')
                if disposition and disposition.partition(';')[0].strip().lower() != 'inline':
                    raise PublicNetworkError('network_download')
            blocks = bytearray()
            while True:
                remaining = check_body()
                if connection.sock:
                    connection.sock.settimeout(remaining)
                block = response.read1(min(16384, max_bytes + 1 - len(blocks)))
                if not block:
                    break
                if read_bytes is not None:
                    read_bytes(len(block))
                blocks.extend(block)
                if len(blocks) > max_bytes:
                    raise PublicNetworkError('network_response_limit')
            if kind is not None:
                body = decode_resource_body(blocks, content_encoding, max_bytes=max_bytes,
                                            check=check_body, read_bytes=read_bytes)
                return (response.status, None, response.getheader('Content-Type'),
                        body, response.getheader('Access-Control-Allow-Origin'))
            encoding = response.headers.get_content_charset() or 'utf-8-sig'
            try:
                content = blocks.decode(encoding, 'replace')
            except LookupError:
                content = blocks.decode('utf-8-sig', 'replace')
            return response.status, None, response.headers.get_content_type(), content
    except ssl.SSLError:
        raise PublicNetworkError('network_tls') from None
    except TimeoutError:
        raise PublicNetworkError('network_timeout') from None
    except (OSError, http.client.HTTPException):
        raise PublicNetworkError('network_connect') from None
    finally:
        connection.close()


def fetch_public_https(url, check, *, origin=None, scope=None):
    """Return the final URL and bounded content after checking each destination."""
    def require(url):
        canonical = scope.require(url) if scope is not None else require_public_url(url)
        if origin is not None and urlsplit(canonical).netloc != origin:
            raise PublicPageUnavailable('网页操作离开已打开的公开站点')
        return canonical

    final, (_, _, media, content) = _fetch(url, check, require, _read_once,
                                           deadline=monotonic() + TIMEOUT,
                                           scoped=scope is not None or origin is not None)
    return final, media, content


def fetch_public_resource(url, check, *, require, kind, deadline, max_bytes, request_started, read_bytes):
    """Read one broker grant, validating every address and retaining response bytes."""
    if kind not in _RESOURCE_ACCEPT:
        raise ValueError('Unsupported public resource type')
    reader = partial(_read_once, kind=kind, max_bytes=max_bytes, read_bytes=read_bytes)
    final, (_, _, media, body, origin) = _fetch(url, check, require, reader, deadline=deadline,
                                                scoped=True, request_started=request_started)
    return PublicResourceResponse(final, media, body, origin)


def _fetch(url, check, require, reader, *, deadline, scoped, request_started=None):
    seen = set()
    for _ in range(5):
        check()
        _remaining(deadline)
        url = require(url)
        parts = urlsplit(url)
        if url in seen:
            raise PublicPageUnavailable('公开网页重定向形成循环')
        seen.add(url)
        addresses = _destinations(parts.hostname, deadline, check, scoped=scoped)
        for index, address in enumerate(addresses):
            check()
            _remaining(deadline)
            if request_started is not None:
                request_started()
            try:
                response = reader(url, address, deadline, check)
                break
            except PublicNetworkError as error:
                if error.code != 'network_connect' or index + 1 == len(addresses):
                    raise
        check()
        _remaining(deadline)
        status, location, *_ = response
        if status in REDIRECT_STATUS and location:
            try:
                url = urljoin(url, location)
            except ValueError:
                raise PublicNetworkError('network_response') from None
            continue
        if status != 200:
            raise PublicNetworkError('network_response', http_status=status if request_started is not None else None)
        return url, response
    raise PublicPageUnavailable('网页重定向次数超过上限')
