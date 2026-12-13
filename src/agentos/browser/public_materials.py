"""Search public RSS/Atom endpoints and return a verified attachment from a scoped GET."""
import csv
from io import BytesIO, StringIO
import json
import posixpath
from time import monotonic
import unicodedata
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from .errors import PublicMaterialError, PublicPageUnavailable
from .public_https import fetch_public_resource, TIMEOUT
from .url_policy import require_public_url


def _fetch(url, scope, check, kind, limit):
    return fetch_public_resource(url, check, require=scope.require, kind=kind,
                                 deadline=monotonic() + TIMEOUT, max_bytes=limit,
                                 request_started=check, read_bytes=lambda _: check())


def search_public(url, query, *, scope, check):
    parts = urlsplit(url)
    params = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.casefold() != 'q']
    if parts.hostname == 'www.bing.com':
        params = [(k, v) for k, v in params if k.casefold() != 'format'] + [('format', 'rss')]
    address = urlunsplit(parts._replace(query=urlencode([*params, ('q', query)]), fragment=''))
    reply = _fetch(address, scope, check, 'data', 512 * 1024)
    try:
        xml = reply.body.decode('utf-8-sig')
        if '<!DOCTYPE' in xml.upper() or '<!ENTITY' in xml.upper():
            raise ValueError
        feed = ET.fromstring(xml)
        if feed.tag.rsplit('}', 1)[-1] not in {'rss', 'feed', 'RDF'}:
            raise ValueError
    except (ValueError, ET.ParseError) as error:
        raise PublicMaterialError('search_feed', '搜索入口未返回可读取的 RSS 或 Atom 来源清单') from error
    results = {}
    truncated = False
    for item in feed.iter():
        if item.tag.rsplit('}', 1)[-1] not in {'item', 'entry'}:
            continue
        check()
        title, summary, locator = '', '', ''
        for child in item:
            field = child.tag.rsplit('}', 1)[-1]
            value = ''.join(child.itertext()).strip()
            if field == 'title':
                title = value[:500]
            elif field in {'summary', 'description'}:
                summary = value[:1200]
            elif field == 'link' and child.get('rel', 'alternate') == 'alternate':
                locator = child.get('href') or value
        if not locator:
            continue
        try:
            link = require_public_url(urljoin(reply.url, locator))
        except PublicPageUnavailable:
            continue
        if link not in results:
            if len(results) >= 50:
                truncated = True
                break
            results[link] = {'text': title, 'url': link, 'summary': summary}
    return {'url': reply.url, 'query': query, 'links': list(results.values()), 'truncated': truncated}


def select_link(raw, match, *, scope):
    def normalize(value):
        return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())
    try:
        links = json.loads(raw)['links']
        if not isinstance(links, list):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        raise PublicMaterialError('link_evidence', '来源文件缺少可读取的链接清单') from error
    query = normalize(match)
    literal_urls, exact, partial = set(), set(), set()
    for entry in links:
        if not isinstance(entry, dict) or not isinstance(entry.get('url'), str):
            continue
        if match.strip() == entry['url']:
            literal_urls.add(entry['url'])
        label = entry.get('text')
        names = [normalize(entry['url']), normalize(label) if isinstance(label, str) else '']
        if query in names:
            exact.add(entry['url'])
        elif any(query in name for name in names):
            partial.add(entry['url'])
    candidates = literal_urls or exact or partial
    if len(candidates) != 1:
        raise PublicMaterialError('link_ambiguous' if candidates else 'link_missing',
                                  f'链接匹配到 {len(candidates)} 个目标，需要明确要读取的附件')
    return scope.require(next(iter(candidates)))


def download_public(url, format, *, scope, check, limit):
    reply = _fetch(url, scope, check, 'attachment', limit)
    raw = reply.body
    try:
        media = (reply.content_type or '').split(';')[0].strip().lower()
        if media in {'text/html', 'application/xhtml+xml'}:
            raise ValueError
        if format == 'pdf':
            from pypdf import PdfReader
            from pypdf.errors import PdfReadError
            try:
                if not raw.startswith(b'%PDF-'):
                    raise ValueError
                PdfReader(BytesIO(raw))
            except PdfReadError:
                raise ValueError from None
        elif format in {'xlsx', 'docx'}:
            with ZipFile(BytesIO(raw)) as package:
                _check_office_format(package,format,check)
        elif format == 'json':
            json.loads(raw)
        else:
            text = raw.decode('utf-8-sig')
            if '\x00' in text or text.lstrip().casefold().startswith(('<!doctype html', '<html')):
                raise ValueError
            if format == 'csv':
                rows = csv.reader(StringIO(text, newline=''), strict=True)
                if not next(rows, None):
                    raise ValueError
                for index, _ in enumerate(rows):
                    if index % 256 == 0:
                        check()
    except (ValueError, KeyError, ET.ParseError, BadZipFile, csv.Error, RecursionError, NotImplementedError) as error:
        raise PublicMaterialError('attachment_format','下载内容与所选文件格式不符') from error
    check()
    return raw, {'reader': 'public_attachment', 'source_url': reply.url, 'content_type': media}


def _check_office_format(package, format, check):
    """Read only package metadata and required document parts. Never follow an external link."""
    names = package.namelist()
    if len(names) > 4096 or len(set(names)) != len(names):
        raise ValueError
    def xml(name):
        check()
        part = package.getinfo(name)
        if part.file_size > 8 * 1024 * 1024 or part.flag_bits & 1:
            raise ValueError
        body = package.read(part)
        if b'<!DOCTYPE' in body.upper() or b'<!ENTITY' in body.upper():
            raise ValueError
        return ET.fromstring(body)

    def internal_target(base, rel):
        if not rel.get('Target') or rel.get('TargetMode', 'Internal') != 'Internal':
            raise ValueError
        target = posixpath.normpath(posixpath.join(base, rel.attrib['Target'])).lstrip('/')
        if target.startswith('../') or ':' in target or '\\' in target:
            raise ValueError
        return target

    rels = xml('_rels/.rels')
    main = [rel for rel in rels if rel.get('Type', '').endswith('/officeDocument')]
    if len(main) != 1:
        raise ValueError
    name = internal_target('',main[0])
    document = format == 'docx'
    expected = 'wordprocessingml.document' if document else 'spreadsheetml.sheet'
    media = 'application/vnd.openxmlformats-officedocument.' + expected + '.main+xml'
    types = xml('[Content_Types].xml')
    if not any(item.get('PartName') == '/' + name and item.get('ContentType') == media for item in types):
        raise ValueError
    root = xml(name)
    family, tag = ('wordprocessingml','document') if document else ('spreadsheetml','workbook')
    valid = {f'{{http://schemas.openxmlformats.org/{family}/2006/main}}{tag}',
             f'{{http://purl.oclc.org/ooxml/{family}/main}}{tag}'}
    if root.tag not in valid:
        raise ValueError
    if document:
        if root.find('{*}body') is None:
            raise ValueError
        return
    directory, filename = posixpath.split(name)
    sheets = root.findall('{*}sheets/{*}sheet')
    if not sheets:
        raise ValueError
    links = {rel.get('Id'):rel for rel in xml(posixpath.join(directory,'_rels',filename+'.rels'))}
    for sheet in sheets:
        key = next((v for k,v in sheet.attrib.items() if k.endswith('}id')), None)
        if key not in links or not links[key].get('Type','').endswith(('/worksheet','/chartsheet','/dialogsheet')):
            raise ValueError
        package.getinfo(internal_target(directory,links[key]))
