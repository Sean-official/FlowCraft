"""Errors raised by the public browser operations."""


class PublicPageUnavailable(RuntimeError):
    """No page result is available and any owned browser cleanup was confirmed."""


class PublicMaterialError(PublicPageUnavailable):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def public_http_error_status(value):
    return value if type(value) is int and 400 <= value <= 599 else None


class PublicNetworkError(PublicPageUnavailable):
    """A public HTTPS failure with a stable, user-facing reason."""

    _MESSAGES = {
        'network_auth': 'Windows 网络客户端报告需要身份验证',
        'network_client': 'Windows 网络客户端不可用或无法完成请求',
        'network_connect': 'Windows 网络客户端连接失败',
        'network_destination': '无法确认网页目标使用公开网络地址',
        'network_dns': 'Windows 网络客户端无法解析网络地址',
        'network_download': '后台网页只读会话不允许下载',
        'network_encoding': '网页使用了当前读取器不支持的 HTTP 内容编码',
        'network_proxy_auth': 'Windows 网络客户端报告代理需要身份验证',
        'network_response': '网页未返回可读取的公开内容',
        'network_response_limit': '网页内容超过单次读取上限',
        'network_timeout': '网页读取超时',
        'network_tls': 'Windows 网络客户端无法建立受信任的 HTTPS 连接',
    }

    def __init__(self, code, *, http_status=None):
        self.code = code
        self.http_status = public_http_error_status(http_status)
        super().__init__(self._MESSAGES[code])

    def receipt(self):
        return {'code': self.code, **({'http_status': self.http_status} if self.http_status is not None else {})}

    @classmethod
    def from_receipt(cls, value):
        if isinstance(value, dict) and isinstance(code := value.get('code'), str) and code in cls._MESSAGES:
            return cls(code, http_status=value.get('http_status'))
        return None


class PublicNetworkCleanupUnconfirmed(RuntimeError):
    """The host could not confirm closure of an owned HTTPS request."""
