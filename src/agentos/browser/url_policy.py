"""Pure URL and IP checks shared by workflow validation and public browsing."""
from dataclasses import dataclass
from functools import lru_cache
import ipaddress
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import idna

from .errors import PublicPageUnavailable


NAT64 = ipaddress.IPv6Network('64:ff9b::/96')
PUBLIC_SITE_POLICY_VERSION = 'psl-5eac4012-v1'
_LEGACY_ORIGIN_VERSION = 'legacy-origin-v0'
_SUFFIX_LIST = Path(__file__).with_name('public_suffix_list.dat')


def is_public_address(ip):
    if getattr(ip, 'ipv4_mapped', None):
        ip = ip.ipv4_mapped
    special_ipv6 = ip.version == 6 and (ip.is_site_local or ip.sixtofour or ip.teredo or ip in NAT64)
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or special_ipv6)


def normalize_public_url(url: str, *, legacy_idna: bool = False) -> str:
    """Normalize an HTTPS locator without resolving DNS or making a request."""
    try:
        if (not isinstance(url, str) or len(url) > 2048
                or any(ord(char) < 33 or ord(char) == 127 or char.isspace() for char in url) or '\\' in url):
            raise ValueError
        parts = urlsplit(url)
        if (parts.scheme != 'https' or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.port not in {None, 443}):
            raise ValueError
        host = parts.hostname.rstrip('.')
        if not host or '%' in host:
            raise ValueError
        bracketed = parts.netloc.startswith('[')
        if bracketed:
            if parts.netloc.partition(']')[2] not in {'', ':443'}:
                raise ValueError
        elif not host.isascii():
            if legacy_idna:
                host = host.encode('idna').decode('ascii').lower()
            else:
                try:
                    host = idna.encode(host, uts46=True).decode('ascii').rstrip('.')
                except idna.IDNAError:
                    # Older definitions can contain Unicode names that the modern
                    # codec rejects. Keep their original ASCII spelling available.
                    host = host.encode('idna').decode('ascii').lower()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            address = None
        if address is not None:
            if bracketed != (address.version == 6) or not is_public_address(address):
                raise ValueError
            host = f'[{address}]' if address.version == 6 else str(address)
        else:
            labels = host.split('.')
            last_label = labels[-1]
            numeric_tail = last_label.isdigit() or (last_label.startswith('0x')
                           and all(char in '0123456789abcdef' for char in last_label[2:]))
            if bracketed or len(labels) < 2 or len(host) > 253 or numeric_tail:
                raise ValueError
            if any(not part or len(part) > 63 or not part[0].isalnum() or not part[-1].isalnum()
                   or any(not (char.isalnum() or char == '-') for char in part) for part in labels):
                raise ValueError
        if host.endswith(('.local', '.localhost', '.internal', '.test', '.invalid', '.onion', '.home.arpa')):
            raise ValueError
        target = parts.path or '/'
        if not target.startswith('/') or target.startswith('//'):
            raise ValueError
        normalized = urlunsplit(('https', host, quote(target, safe="/:@!$&'()*+,;=%"),
                                 quote(parts.query, safe="/?:@!$&'()*+,;=%"), ''))
        if len(normalized) > 2048:
            raise ValueError
        return normalized
    except ValueError:
        raise ValueError('Expected a public HTTPS URL') from None


def require_public_url(url: str) -> str:
    """Normalize an HTTPS locator before every transport and redirect."""
    try:
        return normalize_public_url(url)
    except ValueError:
        raise PublicPageUnavailable('网页操作只接受公开 HTTPS 地址') from None


@lru_cache(maxsize=1)
def _suffix_rules():
    """Read the bundled ICANN and PRIVATE rules once, without a network lookup."""
    exact, wildcards, exceptions = set(), set(), set()
    for line in _SUFFIX_LIST.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('//'):
            continue
        rule = line.split()[0]
        if rule.startswith('!'):
            rules, domain = exceptions, rule[1:]
        elif rule.startswith('*.'):
            rules, domain = wildcards, rule[2:]
        else:
            rules, domain = exact, rule
        rules.add(idna.encode(domain, uts46=True).decode('ascii'))
    return frozenset(exact), frozenset(wildcards), frozenset(exceptions)


def _registrable_domain(host):
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return None
    labels = host.split('.')
    exact, wildcards, exceptions = _suffix_rules()
    public_labels = 0
    for start in range(len(labels)):
        suffix = '.'.join(labels[start:])
        if suffix in exceptions:
            public_labels = len(labels) - start - 1
            break
        if suffix in exact:
            public_labels = max(public_labels, len(labels) - start)
        if start and suffix in wildcards:
            public_labels = max(public_labels, len(labels) - start + 1)
    # An unlisted suffix cannot widen a grant. IPs and public suffixes themselves
    # also remain exact-host grants.
    if 0 < public_labels < len(labels):
        return '.'.join(labels[-(public_labels + 1):])
    return None


class PublicSiteBlocked(PublicPageUnavailable):
    code = 'scope'

    def __init__(self):
        super().__init__('网页操作离开已授权的公开站点')


@dataclass(frozen=True)
class PublicSiteScope:
    """A grant for one normalized public HTTPS origin or registrable site."""

    kind: str
    value: str
    version: str = PUBLIC_SITE_POLICY_VERSION

    @classmethod
    def from_url(cls, url):
        parts = urlsplit(require_public_url(url))
        site = _registrable_domain(parts.hostname)
        return cls('site', site) if site else cls('origin', parts.netloc)

    @classmethod
    def exact_origin(cls, url):
        return cls('origin', urlsplit(require_public_url(url)).netloc)

    @classmethod
    def legacy_origin(cls, url):
        """Recover the exact host an older workflow would have requested."""
        try:
            origin = urlsplit(normalize_public_url(url, legacy_idna=True)).netloc
        except ValueError:
            raise PublicSiteBlocked() from None
        return cls('origin', origin, _LEGACY_ORIGIN_VERSION)

    @classmethod
    def from_record(cls, record):
        if (not isinstance(record, dict) or set(record) != {'kind', 'value', 'version'}
                or not isinstance(record['value'], str)):
            raise PublicSiteBlocked()
        url = 'https://' + record['value'] + '/'
        if record['version'] == _LEGACY_ORIGIN_VERSION and record['kind'] == 'origin':
            scope = cls.legacy_origin(url)
        elif record['version'] == PUBLIC_SITE_POLICY_VERSION:
            scope = cls.exact_origin(url) if record['kind'] == 'origin' else cls.from_url(url)
        else:
            raise PublicSiteBlocked()
        if scope.to_record() != record:
            raise PublicSiteBlocked()
        return scope

    def to_record(self):
        return {'kind': self.kind, 'value': self.value, 'version': self.version}

    def require(self, url):
        try:
            canonical = normalize_public_url(url, legacy_idna=self.version == _LEGACY_ORIGIN_VERSION)
        except ValueError:
            raise PublicSiteBlocked() from None
        parts = urlsplit(canonical)
        if (self.kind == 'origin' and self.version in {PUBLIC_SITE_POLICY_VERSION, _LEGACY_ORIGIN_VERSION}
                and parts.netloc == self.value):
            return canonical
        if (self.kind == 'site' and self.version == PUBLIC_SITE_POLICY_VERSION and self.value
                and _registrable_domain(parts.hostname) == self.value):
            return canonical
        raise PublicSiteBlocked()
