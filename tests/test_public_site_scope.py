"""Frozen site grants admit only the same public HTTPS registrable domain."""
from ipaddress import IPv4Address

import pytest

from flowcraft.browser import public_https
from flowcraft.browser.errors import PublicPageUnavailable
from flowcraft.browser.url_policy import PublicSiteBlocked, PublicSiteScope


@pytest.mark.parametrize(('entry', 'expected', 'allowed', 'blocked'), [
    ('https://www.example.co.uk/start?q=1', 'example.co.uk',
     'https://search.example.co.uk/results?q=2', 'https://another.co.uk/'),
    ('https://team.github.io/', 'team.github.io', 'https://docs.team.github.io/', 'https://peer.github.io/'),
    ('https://a.tenant.kawasaki.jp/', 'a.tenant.kawasaki.jp',
     'https://docs.a.tenant.kawasaki.jp/', 'https://b.tenant.kawasaki.jp/'),
    ('https://a.city.kawasaki.jp/', 'city.kawasaki.jp', 'https://b.city.kawasaki.jp/', 'https://tenant.kawasaki.jp/'),
    ('https://faß.de/', 'xn--fa-hia.de', 'https://www.xn--fa-hia.de/', 'https://fass.de/'),
])
def test_private_suffix_wildcard_exception_and_idn_grants(entry, expected, allowed, blocked):
    scope = PublicSiteScope.from_url(entry)
    assert scope.kind == 'site' and scope.value == expected
    assert PublicSiteScope.from_record(scope.to_record()) == scope
    assert scope.require(allowed) == allowed
    with pytest.raises(PublicSiteBlocked):
        scope.require(blocked)


@pytest.mark.parametrize(('entry', 'blocked'), [
    ('https://github.io/', 'https://tenant.github.io/'),
    ('https://example.unlistedsuffix/', 'https://docs.example.unlistedsuffix/'),
    ('https://8.8.8.8/', 'https://8.8.4.4/'),
    ('https://[2606:4700:4700::1111]/', 'https://[2606:4700:4700::1001]/'),
])
def test_unregistrable_scope_remains_exact(entry, blocked):
    scope = PublicSiteScope.from_url(entry)
    assert scope.kind == 'origin'
    assert scope.require(entry) == entry
    assert PublicSiteScope.from_record(scope.to_record()) == scope
    with pytest.raises(PublicSiteBlocked):
        scope.require(blocked)


def test_unknown_policy_version_and_legacy_origin_do_not_widen():
    start = 'https://example.org/'
    scope = PublicSiteScope.exact_origin(start)
    assert PublicSiteScope.from_record(scope.to_record()) == scope
    with pytest.raises(PublicSiteBlocked):
        scope.require('https://www.example.org/')
    with pytest.raises(PublicSiteBlocked):
        PublicSiteScope.from_record({**scope.to_record(), 'version': 'unknown-psl'})


def test_legacy_grant_keeps_historical_idna_host():
    entry = 'https://faß.de/open?q=1'
    scope = PublicSiteScope.legacy_origin(entry)
    assert scope.kind == 'origin' and scope.value == 'fass.de'
    assert scope.require(entry) == 'https://fass.de/open?q=1'
    assert PublicSiteScope.from_record(scope.to_record()) == scope
    with pytest.raises(PublicSiteBlocked):
        scope.require('https://xn--fa-hia.de/')


@pytest.mark.parametrize(('entry', 'redirect', 'reason'), [
    ('https://example.org/', 'https://example.org.other.org/', '授权'),
    ('https://example.org/', 'https://127.0.0.1/', '授权'),
    ('https://example.org/', 'https://[::1]/', '授权'),
    ('https://tenant.github.io/', 'https://other.github.io/', '授权'),
    ('https://example.org/', 'https://example.org/#repeat', '循环'),
])
def test_rejected_redirect_stops_before_destination_resolution(monkeypatch, entry, redirect, reason):
    resolved, dispatched = [], []

    def addresses(host, deadline, check):
        resolved.append(host)
        return (IPv4Address('93.184.216.34'),)

    def read(url, address, deadline, check):
        dispatched.append(url)
        return 303, redirect, None, ''

    monkeypatch.setattr(public_https, '_system_addresses', addresses)
    monkeypatch.setattr(public_https, '_read_once', read)
    with pytest.raises(PublicPageUnavailable, match=reason):
        public_https.fetch_public_https(entry, lambda: None, scope=PublicSiteScope.from_url(entry))
    assert resolved == [entry.removeprefix('https://').removesuffix('/')]
    assert dispatched == [entry]
