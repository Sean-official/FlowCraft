"""Access one operator-configured CalDAV collection through standard DAV requests."""
from dataclasses import dataclass, field
from hashlib import sha256
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from xml.etree import ElementTree as ET

from flowcraft.artifacts.calendar_event import MAX_ICAL, appointment, timestamp
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied

DAV = 'DAV:'
CAL = 'urn:ietf:params:xml:ns:caldav'
MAX_RESPONSE = 2 * 1024 * 1024


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TransportError(RuntimeError):
    pass


class PeerResponse(RuntimeError):
    def __init__(self, status):
        self.status = status
        super().__init__('Configured calendar returned an HTTP error')


@dataclass(frozen=True)
class CalendarConnection:
    collection: str
    account: str
    token: str = field(repr=False)
    local_test: bool = False

    @classmethod
    def from_project(cls, workspace):
        project = os.environ.get('FLOWCRAFT_CALDAV_PROJECT', '')
        location = os.environ.get('FLOWCRAFT_CALDAV_COLLECTION', '')
        account = os.environ.get('FLOWCRAFT_CALDAV_ACCOUNT', '')
        token = os.environ.get('FLOWCRAFT_CALDAV_TOKEN', '')
        missing = tagged(Denied('A calendar collection is not configured for this project'), 'APPLICATION_UNAVAILABLE')
        if not project or not location or not account or Path(project).resolve() != Path(workspace).resolve():
            raise missing
        try:
            url = urlsplit(location)
            port = url.port
        except ValueError:
            raise missing from None
        local_test = (url.scheme == 'http' and url.hostname in ('127.0.0.1','::1')
                      and os.environ.get('FLOWCRAFT_CALDAV_LOCAL_TEST') == '1' and not token)
        if (not url.hostname or url.username is not None or url.password is not None or url.query or url.fragment
                or (url.scheme != 'https' and not local_test) or '%' in url.netloc
                or any(ord(c) < 33 for c in location) or not location.isascii()
                or any(c in location for c in ('\\','\r','\n')) or not 1 <= len(account) <= 80
                or any(ord(c) < 32 for c in account) or any(ord(c)<33 or ord(c)>126 for c in token)):
            raise missing
        host = url.hostname.lower()
        netloc = '['+host+']' if ':' in host else host
        if port is not None and port != (443 if url.scheme == 'https' else 80):
            netloc += ':' + str(port)
        path = url.path.rstrip('/') + '/'
        if any(seg in ('.','..') for seg in path.split('/')) or '%2f' in path.lower() or '%2e' in path.lower():
            raise missing
        return cls(urlunsplit((url.scheme,netloc,path,'','')), account,token,local_test)

    def request(self, method, *, body=None, member=None, headers=None, limit=MAX_RESPONSE):
        url = self.collection if member is None else self.collection+quote(member,safe='')+'.ics'
        fields = {'Accept':'application/xml, text/calendar', **(headers or {})}
        if self.token:
            fields['Authorization'] = 'Bearer '+self.token
        opener = build_opener(*([ProxyHandler({})] if self.local_test else []), _NoRedirect())
        try:
            with opener.open(Request(url, data=body, headers=fields, method=method), timeout=8) as response:
                content = response.read(limit+1)
                if len(content) > limit:
                    raise TransportError('Calendar response exceeds its bound')
                return response.status,content
        except HTTPError as error:
            error.close()
            raise PeerResponse(error.code) from None
        except (OSError, URLError, ValueError) as error:
            raise TransportError('Calendar service response was unavailable') from None

    def prop_values(self, method, body, depth, prop):
        status,raw = self.request(method, body=body, headers={'Depth':str(depth),'Content-Type':'application/xml; charset=utf-8'})
        if status != 207 or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
            raise TransportError('Calendar returned an invalid multistatus response')
        try:
            tree = ET.fromstring(raw.decode('utf-8-sig'))
        except (ET.ParseError, UnicodeError):
            raise TransportError('Calendar response was malformed') from None
        if tree.tag != '{DAV:}multistatus':
            raise TransportError('Expected a DAV multistatus response')
        responses = tree.findall('{DAV:}response')
        if len(responses) > 512:
            raise TransportError('Calendar query returned too many items; use a shorter interval')
        result = []
        for response in responses:
            values = [item for part in response.findall('{DAV:}propstat')
                      if (part.findtext('{DAV:}status') or '').split()[1:2] == ['200']
                      for item in part.findall('{DAV:}prop/'+prop)]
            result.append(values[0] if len(values) == 1 else None)
        return result

    def principal(self):
        body = b'<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>'
        values = self.prop_values('PROPFIND', body, 0, '{DAV:}current-user-principal')
        href = values[0].findtext('{DAV:}href') if len(values)==1 and values[0] is not None else None
        if not href or len(href)>2048:
            raise Conflict('The configured calendar account could not be verified')
        return href

    def query(self, start, end, check):
        start,end = timestamp(start),timestamp(end)
        if start >= end:
            raise Denied('Calendar query needs a nonempty time interval')
        body = (f'<c:calendar-query xmlns:c="{CAL}" xmlns:d="{DAV}"><d:prop><c:calendar-data/></d:prop>'
                '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
                f'<c:time-range start="{start}" end="{end}"/></c:comp-filter></c:comp-filter></c:filter>'
                '</c:calendar-query>').encode()
        values = self.prop_values('REPORT', body, 1, '{'+CAL+'}calendar-data')
        events, unsupported = [],0
        for entry in values:
            check()
            try:
                if entry is None or not entry.text:
                    raise Denied('Calendar response item was unavailable')
                events.append(appointment(entry.text.encode(), strict=False))
            except Denied:
                unsupported += 1
        return {'start':start,'end':end,'events':events,'returned_items':len(values),
                'unreadable_or_unsupported':unsupported,'complete':not unsupported}

    def resource(self, uid):
        return 'caldav:' + sha256((self.collection+'\0'+uid).encode()).hexdigest()

    def identity(self):
        principal = self.principal()
        return sha256((self.collection+'\0'+self.account+'\0'+principal).encode()).hexdigest()

    def verify_created(self, expected):
        status,raw = self.request('GET', member=expected['UID'], limit=MAX_ICAL)
        if status != 200:
            raise TransportError('Created appointment readback unavailable')
        actual = appointment(raw, strict=False)
        # Servers may update DTSTAMP when storing an otherwise equivalent event.
        if any(actual.get(key) != expected.get(key) for key in ('UID','DTSTART','DTEND','SUMMARY','LOCATION','DESCRIPTION','RRULE')):
            raise Conflict('Remote calendar appointment differs from the approved content')
