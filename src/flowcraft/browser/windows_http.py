"""Bounded, read-only HTTPS requests through the Windows network client."""

import ctypes
import ipaddress
from contextlib import ExitStack
from ctypes import wintypes as win
from dataclasses import dataclass
from email.message import Message
from functools import lru_cache, partial
from itertools import count
from threading import Event
from time import monotonic
from urllib.parse import urlsplit

from .errors import PublicNetworkCleanupUnconfirmed, PublicNetworkError
from .resource_body import ACCEPT_ENCODING, decode_resource_body, resource_encoding
from .url_policy import is_public_address, require_public_url


_HANDLE = ctypes.c_void_p
_DWORD_PTR = ctypes.c_size_t
_AUTOMATIC_PROXY = 4
_SECURE_DEFAULTS = 0x30000000  # Secure defaults also enable asynchronous requests.
_SECURE = 0x00800000
_DISABLE_FEATURE = 63
_DISABLE_COOKIES_REDIRECTS_AUTH = 0x1 | 0x2 | 0x4
_AUTOLOGON_POLICY = 77
_AUTOLOGON_HIGH = 2
_CONTEXT_VALUE = 45
_CLIENT_CERT_CONTEXT = 47
_RESOLUTION_HOSTNAME = 165
_DISABLE_GLOBAL_POOLING = 195
_HANDLE_CLOSING = 0x00000800
_HEADERS_AVAILABLE = 0x00020000
_READ_COMPLETE = 0x00080000
_REQUEST_ERROR = 0x00200000
_SEND_COMPLETE = 0x00400000
_CALLBACK_FLAGS = (_HANDLE_CLOSING | _HEADERS_AVAILABLE | _READ_COMPLETE |
                   _REQUEST_ERROR | _SEND_COMPLETE)
_INVALID_CALLBACK = ctypes.c_void_p(-1).value
_IO_PENDING = 997
_INSUFFICIENT_BUFFER = 122
_HEADER_NOT_FOUND = 12150
_QUERY_NUMBER = 0x20000000
_CONTENT_TYPE = 1
_STATUS_CODE = 19
_CONTENT_ENCODING = 29
_LOCATION = 33
_CONTENT_DISPOSITION = 47
_QUERY_CUSTOM = 65535
_REDIRECTS = {301, 302, 303, 307, 308}
_HEADER_LIMIT = 65536
_BLOCK_BYTES = 16384
_SYSTEM_ALIAS_NETWORK = ipaddress.IPv4Network('198.18.0.0/15')
_HEADERS = ('Accept: text/html,text/plain,application/json,application/rss+xml,*/*;q=0.1\r\n'
            'Accept-Encoding: identity\r\n')
_NETWORK_ERRORS = {
    12002: 'network_timeout',
    12007: 'network_dns',
    12015: 'network_auth',
    12029: 'network_connect',
    12030: 'network_connect',
    12037: 'network_tls',
    12038: 'network_tls',
    12044: 'network_auth',
    12045: 'network_tls',
    12057: 'network_tls',
    12152: 'network_response',
    12157: 'network_tls',
    12169: 'network_tls',
    12170: 'network_tls',
    12175: 'network_tls',
    12179: 'network_tls',
    12181: 'network_response_limit',
    12182: 'network_response_limit',
    12184: 'network_response_limit',
    12187: 'network_proxy_auth',
    12188: 'network_tls',
}


@dataclass(frozen=True)
class WindowsResponse:
    status: int
    location: str | None = None
    media: str = ''
    content: str = ''
    body: bytes | None = None
    content_type: str | None = None
    allow_origin: str | None = None


class _AsyncResult(ctypes.Structure):
    _fields_ = [('operation', _DWORD_PTR), ('error', win.DWORD)]


class _PendingRequest:
    def __init__(self):
        self.event = Event()
        self.closed = Event()
        self.registered = False
        self.buffer = ctypes.create_string_buffer(_BLOCK_BYTES)
        self.status = 0
        self.size = 0
        self.error = 0


_requests = {}
_contexts = count(1)


def _status_callback(_handle, context, status, information, size):
    if status == _HANDLE_CLOSING:
        pending = _requests.pop(context, None)
        if pending is not None:
            pending.closed.set()
        return
    pending = _requests.get(context)
    if pending is None:
        return
    pending.status = status
    if status == _REQUEST_ERROR:
        pending.error = -1
        if information and size >= ctypes.sizeof(_AsyncResult):
            error = ctypes.cast(information, ctypes.POINTER(_AsyncResult)).contents.error
            pending.error = error or -1
    elif status == _READ_COMPLETE:
        pending.size = size
    pending.event.set()


# WinHTTP owns asynchronous callbacks and may finish closing after we return.
# Keep the callback and each registered memory buffer valid until HANDLE_CLOSING.
_callback = (ctypes.WINFUNCTYPE(None, _HANDLE, _DWORD_PTR, win.DWORD, ctypes.c_void_p,
                                win.DWORD)(_status_callback)
             if hasattr(ctypes, 'WINFUNCTYPE') else None)


def _function(dll, name, result, *args):
    function = getattr(dll, 'WinHttp' + name)
    function.restype = result
    function.argtypes = args
    return function


class _WinHTTP:
    def __init__(self):
        dll = ctypes.WinDLL('winhttp.dll', use_last_error=True, winmode=0x800)
        self.open_session = _function(dll, 'Open', _HANDLE, win.LPCWSTR, win.DWORD,
                                      win.LPCWSTR, win.LPCWSTR, win.DWORD)
        self.close = _function(dll, 'CloseHandle', win.BOOL, _HANDLE)
        self.set_timeouts = _function(dll, 'SetTimeouts', win.BOOL, _HANDLE,
                                      ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int)
        self.connect = _function(dll, 'Connect', _HANDLE, _HANDLE, win.LPCWSTR, win.WORD,
                                 win.DWORD)
        self.open_request = _function(dll, 'OpenRequest', _HANDLE, _HANDLE, win.LPCWSTR,
                                      win.LPCWSTR, win.LPCWSTR, win.LPCWSTR,
                                      ctypes.POINTER(win.LPCWSTR), win.DWORD)
        self.set_option = _function(dll, 'SetOption', win.BOOL, _HANDLE, win.DWORD,
                                     ctypes.c_void_p, win.DWORD)
        self.set_callback = _function(dll, 'SetStatusCallback', ctypes.c_void_p,
                                       _HANDLE, ctypes.c_void_p, win.DWORD, _DWORD_PTR)
        self.send = _function(dll, 'SendRequest', win.BOOL, _HANDLE, win.LPCWSTR, win.DWORD,
                               ctypes.c_void_p, win.DWORD, win.DWORD, _DWORD_PTR)
        self.receive = _function(dll, 'ReceiveResponse', win.BOOL, _HANDLE, ctypes.c_void_p)
        self.query_headers = _function(dll, 'QueryHeaders', win.BOOL, _HANDLE, win.DWORD,
                                        win.LPCWSTR, ctypes.c_void_p, ctypes.POINTER(win.DWORD),
                                        ctypes.POINTER(win.DWORD))
        self.read = _function(dll, 'ReadData', win.BOOL, _HANDLE, ctypes.c_void_p, win.DWORD,
                               ctypes.POINTER(win.DWORD))


@lru_cache(maxsize=1)
def _api():
    try:
        return _WinHTTP()
    except (AttributeError, OSError):
        raise PublicNetworkError('network_client') from None


def _network_error(error):
    return PublicNetworkError(_NETWORK_ERRORS.get(error, 'network_client'))


def _require(result):
    if not result:
        raise _network_error(ctypes.get_last_error())
    return result


def _remaining(check, deadline):
    check()
    remaining = deadline - monotonic()
    if remaining <= 0:
        raise PublicNetworkError('network_timeout')
    return remaining


def _wait_for(operation, args, pending, expected, *, check, deadline):
    _remaining(check, deadline)
    pending.event.clear()
    pending.status = pending.error = pending.size = 0
    if not operation(*args):
        error = ctypes.get_last_error()
        if error != _IO_PENDING:
            raise _network_error(error)
    while not pending.event.wait(min(0.05, _remaining(check, deadline))):
        pass
    _remaining(check, deadline)
    if pending.error:
        raise _network_error(pending.error)
    if pending.status != expected:
        raise PublicNetworkError('network_client')


def _set_option(api, request, option, value):
    _require(api.set_option(request, option, ctypes.byref(value), ctypes.sizeof(value)))


def _header(api, request, header, name=None):
    size = win.DWORD()
    if not api.query_headers(request, header, name, None, ctypes.byref(size), None):
        error = ctypes.get_last_error()
        if error == _HEADER_NOT_FOUND:
            return None
        if error != _INSUFFICIENT_BUFFER:
            raise _network_error(error)
    if not 0 < size.value <= _HEADER_LIMIT:
        raise PublicNetworkError('network_response_limit')
    unit = ctypes.sizeof(ctypes.c_wchar)
    buffer = ctypes.create_unicode_buffer((size.value + unit - 1) // unit)
    _require(api.query_headers(request, header, name, buffer, ctypes.byref(size), None))
    return buffer.value


def _response(api, request, pending, *, check, deadline, max_bytes, raw=False, read_bytes=None, allow_attachment=False):
    status = win.DWORD()
    size = win.DWORD(ctypes.sizeof(status))
    _require(api.query_headers(request, _STATUS_CODE | _QUERY_NUMBER, None,
                               ctypes.byref(status), ctypes.byref(size), None))
    if status.value in _REDIRECTS:
        return WindowsResponse(status.value, _header(api, request, _LOCATION))
    if status.value != 200:
        code = {401: 'network_auth', 407: 'network_proxy_auth'}.get(status.value, 'network_response')
        raise PublicNetworkError(code, http_status=status.value if raw or status.value in {404, 410} else None)
    encoding = resource_encoding(_header(api, request, _CONTENT_ENCODING), live=raw)
    content_type = _header(api, request, _CONTENT_TYPE)
    if raw and not allow_attachment:
        disposition = _header(api, request, _CONTENT_DISPOSITION)
        if disposition and disposition.partition(';')[0].strip().lower() != 'inline':
            raise PublicNetworkError('network_download')
    body = bytearray()
    while True:
        count = min(_BLOCK_BYTES, max_bytes + 1 - len(body))
        _wait_for(api.read, (request, pending.buffer, count, None), pending, _READ_COMPLETE,
                  check=check, deadline=deadline)
        if not pending.size:
            break
        if read_bytes is not None:
            read_bytes(pending.size)
        if pending.size > count or len(body) + pending.size > max_bytes:
            raise PublicNetworkError('network_response_limit')
        body.extend(pending.buffer[:pending.size])
    if raw:
        expanded = decode_resource_body(body, encoding, max_bytes=max_bytes,
                                        check=partial(_remaining, check, deadline), read_bytes=read_bytes)
        return WindowsResponse(status.value, body=expanded, content_type=content_type,
                               allow_origin=_header(api, request, _QUERY_CUSTOM, 'Access-Control-Allow-Origin'))
    headers = Message()
    if content_type:
        headers['Content-Type'] = content_type
    try:
        content = body.decode(headers.get_content_charset() or 'utf-8-sig', 'replace')
    except (LookupError, UnicodeError):
        content = body.decode('utf-8-sig', 'replace')
    return WindowsResponse(status.value, media=headers.get_content_type(), content=content)


def _resolution_address(url, address, system_alias):
    try:
        address = ipaddress.ip_address(address)
    except ValueError:
        raise PublicNetworkError('network_destination') from None
    if system_alias and address in _SYSTEM_ALIAS_NETWORK:
        try:
            ipaddress.ip_address(url.hostname)
        except ValueError:
            return address
    if is_public_address(address):
        return address
    raise PublicNetworkError('network_destination')


def _close_live_handle(api, handle, pending=None):
    if not api.close(handle) or (pending is not None and pending.registered and not pending.closed.wait(2)):
        raise PublicNetworkCleanupUnconfirmed('后台网页网络请求回收未确认，需要核对')


def read_windows_response(url, *, check, deadline, max_bytes, validated_address=None,
                          system_alias=False, resource_accept=None, read_bytes=None, allow_attachment=False):
    """Read one authorized URL, leaving redirect decisions to the caller."""
    if (resource_accept is not None and (not isinstance(resource_accept, str)
            or not resource_accept.isascii() or len(resource_accept) > 512
            or any(ord(char) < 32 or ord(char) == 127 for char in resource_accept))):
        raise PublicNetworkError('network_client')
    url = urlsplit(require_public_url(url))
    if validated_address is not None:
        validated_address = _resolution_address(url, validated_address, system_alias)
    remaining = _remaining(check, deadline)
    api = _api()
    with ExitStack() as stack:
        session = _require(api.open_session('FlowCraft Public Reader/1.0', _AUTOMATIC_PROXY,
                                            None, None, _SECURE_DEFAULTS))
        close_handle = api.close if resource_accept is None else lambda handle: _close_live_handle(api, handle)
        stack.callback(close_handle, session)
        _set_option(api, session, _DISABLE_GLOBAL_POOLING, win.BOOL(True))
        milliseconds = max(1, int(remaining * 1000))
        _require(api.set_timeouts(session, milliseconds, milliseconds, milliseconds,
                                  milliseconds))
        connection = _require(api.connect(session, url.hostname, 443, 0))
        stack.callback(close_handle, connection)
        target = (url.path or '/') + ('?' + url.query if url.query else '')
        request = _require(api.open_request(connection, 'GET', target, None, None, None,
                                            _SECURE))
        pending = _PendingRequest()
        if resource_accept is None:
            stack.callback(api.close, request)
        else:
            stack.callback(_close_live_handle, api, request, pending)
        _set_option(api, request, _DISABLE_FEATURE, win.DWORD(_DISABLE_COOKIES_REDIRECTS_AUTH))
        _set_option(api, request, _AUTOLOGON_POLICY, win.DWORD(_AUTOLOGON_HIGH))
        _require(api.set_option(request, _CLIENT_CERT_CONTEXT, None, 0))
        if validated_address is not None:
            # Pin client-side name resolution while preserving the original URL,
            # host, and TLS identity. Windows still controls system proxy routing.
            address = ctypes.create_unicode_buffer(str(validated_address))
            if not api.set_option(request, _RESOLUTION_HOSTNAME, address,
                                  ctypes.sizeof(address)):
                raise PublicNetworkError('network_destination')
        if api.set_callback(request, _callback, _CALLBACK_FLAGS, 0) == _INVALID_CALLBACK:
            raise _network_error(ctypes.get_last_error())
        context = next(_contexts)
        _set_option(api, request, _CONTEXT_VALUE, _DWORD_PTR(context))
        _requests[context] = pending
        pending.registered = True
        headers = (_HEADERS if resource_accept is None else
                   f'Accept: {resource_accept}\r\nAccept-Encoding: {ACCEPT_ENCODING}\r\n')
        _wait_for(api.send, (request, headers, len(headers), None, 0, 0, context),
                  pending, _SEND_COMPLETE, check=check, deadline=deadline)
        _wait_for(api.receive, (request, None), pending, _HEADERS_AVAILABLE,
                  check=check, deadline=deadline)
        response = _response(api, request, pending, check=check, deadline=deadline,
                             max_bytes=max_bytes, raw=resource_accept is not None, read_bytes=read_bytes,
                             allow_attachment=allow_attachment)
        _remaining(check, deadline)
        return response
