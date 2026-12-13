"""A bounded RFC 5545 UTC appointment, with no scheduling invitations or alarms."""
from datetime import datetime, timezone
from hashlib import sha256
import json
import re

from flowcraft.execution.file_policy import Denied

_STAMP = '%Y%m%dT%H%M%SZ'
_UID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._@+-]{0,199}\Z')
MAX_ICAL = 32768


def timestamp(value):
    try:
        moment = datetime.fromisoformat(value.replace('Z','+00:00'))
        if moment.tzinfo is None:
            raise ValueError
        return moment.astimezone(timezone.utc).strftime(_STAMP)
    except (ValueError, OverflowError):
        raise Denied('Calendar timestamps require an ISO date/time and explicit timezone') from None


def _escape(value):
    if any(ord(c) < 32 and c not in '\n\t' for c in value):
        raise Denied('Calendar text contains unsupported control characters')
    return value.replace('\\','\\\\').replace('\n','\\n').replace(';','\\;').replace(',','\\,')


def _unescape(value):
    return re.sub(r'\\([nN\\;,])', lambda m:'\n' if m[1].lower() == 'n' else m[1], value)


def _fold(line):
    chunks = []
    current = bytearray()
    for char in line:
        encoded = char.encode('utf8')
        if len(current) + len(encoded) > 75:
            chunks.append(bytes(current))
            current = bytearray(b' ')
        current.extend(encoded)
    return b'\r\n'.join([*chunks, bytes(current)])


def calendar_draft(args, created):
    start,end = timestamp(args['start']),timestamp(args['end'])
    if start >= end or not args['summary'].strip():
        raise Denied('An appointment requires a title and an end later than its start')
    fields = {'SUMMARY':args['summary'],'LOCATION':args.get('location') or '', 'DESCRIPTION':args.get('description') or ''}
    uid = args.get('uid') or sha256(json.dumps([start,end,fields],sort_keys=True).encode()).hexdigest()+'@flowcraft'
    if not _UID.fullmatch(uid):
        raise Denied('Calendar UID contains unsupported characters')
    lines = ['BEGIN:VCALENDAR','VERSION:2.0','PRODID:-//FlowCraft//Calendar//EN','BEGIN:VEVENT','UID:'+uid,
             'DTSTAMP:'+timestamp(created),'DTSTART:'+start,'DTEND:'+end]
    lines.extend(key+':'+_escape(v) for key,v in fields.items() if v)
    data = b'\r\n'.join(_fold(line) for line in [*lines,'END:VEVENT','END:VCALENDAR'])+b'\r\n'
    appointment(data, strict=True)
    return data


def appointment(raw, *, strict):
    if not 0 < len(raw) <= MAX_ICAL or b'\x00' in raw:
        raise Denied('Calendar entry exceeds the accepted appointment format')
    try:
        text = raw.decode('utf-8-sig').replace('\r\n','\n')
    except UnicodeDecodeError:
        raise Denied('Calendar entry requires UTF-8') from None
    if '\r' in text:
        raise Denied('Malformed calendar line endings')
    logical = re.sub(r'\n[ \t]', '', text).strip('\n').split('\n')
    stack, calendar, event = [], {}, {}
    events = 0
    envelopes = 0
    for line in logical:
        key, sep, value = line.partition(':')
        if not sep or any(ord(c) < 32 and c != '\t' for c in line):
            raise Denied('Malformed calendar property')
        name, _, params = key.upper().partition(';')
        if name == 'BEGIN':
            if strict and (params or (stack, value.upper()) not in [([], 'VCALENDAR'), (['VCALENDAR'],'VEVENT')]):
                raise Denied('Submitted calendar files support a single appointment without invitation or alarm components')
            stack.append(value.upper())
            envelopes += int(stack == ['VCALENDAR'])
            events += int(stack == ['VCALENDAR','VEVENT'])
        elif name == 'END':
            if not stack or stack.pop() != value.upper():
                raise Denied('Calendar component nesting is invalid')
        elif stack == ['VCALENDAR','VEVENT']:
            if strict and (params or name not in {'UID','DTSTAMP','DTSTART','DTEND','SUMMARY','DESCRIPTION','LOCATION'}):
                raise Denied('Appointment contains unsupported properties or scheduling instructions')
            if name in {'UID','DTSTAMP','DTSTART','DTEND','SUMMARY','DESCRIPTION','LOCATION','RRULE'}:
                if name in event:
                    raise Denied('Duplicate calendar event property')
                event[name] = _unescape(value) if name in ('SUMMARY','DESCRIPTION','LOCATION') else value
                if params:
                    event[name+'_PARAMETERS'] = params
        elif stack == ['VCALENDAR']:
            if strict and (params or name not in {'PRODID','VERSION','CALSCALE'} or name in calendar):
                raise Denied('Unsupported calendar envelope')
            calendar[name] = value
        elif strict:
            raise Denied('Unexpected calendar content')
    if stack or envelopes != 1 or events != 1 or calendar.get('VERSION') != '2.0' or 'UID' not in event or 'DTSTART' not in event:
        raise Denied('Calendar result requires one complete VEVENT')
    if strict:
        if not _UID.fullmatch(event['UID']) or not event.get('SUMMARY','').strip() or not calendar.get('PRODID'):
            raise Denied('Calendar event requires a valid UID, calendar producer and title')
        try:
            for key in ('DTSTART','DTEND','DTSTAMP'):
                if not re.fullmatch(r'\d{8}T\d{6}Z', event[key]):
                    raise ValueError
                datetime.strptime(event[key], _STAMP)
        except (KeyError, ValueError):
            raise Denied('This connector creates appointments using UTC timestamps') from None
        if event['DTSTART'] >= event['DTEND']:
            raise Denied('Appointment ends before its start')
    return event
