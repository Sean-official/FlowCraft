"""Extract a plain, well-structured HTML document without starting a browser."""
import re
from html import unescape
from html.entities import html5
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


# Match the static Edge reader's TreeWalker and URL/link budgets. A DOMParser
# uses HTML5 insertion modes for some elements and repairs malformed nesting.
# Delegate those cases instead of guessing a different document tree.
_SKIP = {'script', 'style', 'template', 'noscript', 'svg', 'iframe', 'object'}
_VOID = set('area base br col embed hr img input link meta param source track wbr'.split())
_HEAD = {'base', 'link', 'meta', 'noscript', 'script', 'style', 'template', 'title'}
_SPECIAL = set('textarea math frameset frame noframes plaintext xmp listing noembed '
               'nobr isindex image keygen ruby rb rt rtc rp'.split())
_TABLE_CHILDREN = {'table': {'caption', 'colgroup', 'thead', 'tbody', 'tfoot', 'tr'},
                   'tbody': {'tr'}, 'thead': {'tr'}, 'tfoot': {'tr'}, 'tr': {'th', 'td'}, 'colgroup': {'col'}}
_TABLE_PARTS = set().union(*_TABLE_CHILDREN.values())
_SELECT_CHILDREN = {'select': {'option', 'optgroup', 'hr'}, 'optgroup': {'option'}, 'option': set()}
_SVG = set('g path circle rect polygon polyline line ellipse title desc defs symbol use lineargradient '
           'radialgradient stop clippath mask'.split())
_CLOSES_P = set('address article aside blockquote center details dialog dir div dl fieldset figcaption figure '
                'footer form h1 h2 h3 h4 h5 h6 header hgroup hr main menu nav ol p pre search section ul '
                'table li dt dd'.split())
_HEADINGS = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
_JS_SPACE = '\t\n\v\f\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000\ufeff'
_INLINE_SPACE = re.compile('[' + _JS_SPACE.replace('\n', '') + ']+')
_AMBIGUOUS_ENTITY = re.compile('&(?:' + '|'.join(re.escape(name) for name in html5 if not name.endswith(';')) +
                               r')(?=[a-zA-Z0-9=])')
_REFERENCE = re.compile(r'&#(?:[xX]([0-9a-fA-F]+)|([0-9]+))')
_SCHEME = re.compile(r'^[A-Za-z][A-Za-z0-9+.-]*:')


class _NeedsDOM(Exception):
    """Use the existing offline Edge parser for this particular source."""


def _clip(value, units):
    # JavaScript slice counts UTF-16 units. Keep the last character whole so
    # a capped title or label can still be encoded as UTF-8 in the artifact.
    return value.encode('utf-16-le')[:units * 2].decode('utf-16-le', 'ignore')


def _link_url(base, href):
    href = href.strip(' \t\r\n\f')
    if (scheme := _SCHEME.match(href)) and scheme[0].lower() != 'https:':
        return None
    if (scheme and not href[scheme.end():].startswith('//') or href.startswith('///')
            or any(ord(ch) < 32 or ch in '\\<>"`{}^|' for ch in href)
            or href.endswith(('?', '#')) or re.search(r'%2e', href, re.I)):
        raise _NeedsDOM
    try:
        parts = urlsplit(href)
        base_path = urlsplit(base).path
        if ('//' in parts.path or (parts.netloc and not parts.netloc.isascii())
                or parts.netloc and {'.', '..'}.intersection(parts.path.split('/'))
                or (scheme or href.startswith('//')) and not parts.netloc
                or '//' in base_path or '%2e' in base_path.lower()
                or {'.', '..'}.intersection(base_path.split('/'))):
            raise _NeedsDOM
        parts = urlsplit(urljoin(base, href))
        host = parts.hostname
        if (not host or not re.fullmatch(r'[a-z0-9.-]+', host) or parts.username is not None
                or re.search(r'(?:^|\.)(?:\d+|0x[0-9a-f]*)\.?$', host)):
            raise _NeedsDOM
        port = parts.port
        if port is not None and port != 443:
            host += f':{port}'
        # The WHATWG special-query encode set also percent-encodes apostrophes.
        path = quote(parts.path or '/', safe="/%:@!$&'()*+,;=-._~[]")
        query = quote(parts.query, safe="/%?:@!$&()*+,;=-._~[]")
        fragment = quote(parts.fragment, safe="/%?:@!$&'()*+,;=-._~[]#")
        return urlunsplit(('https', host, path, query, fragment))
    except ValueError:
        raise _NeedsDOM from None


class _Article(HTMLParser):
    CDATA_CONTENT_ELEMENTS = (*HTMLParser.CDATA_CONTENT_ELEMENTS, 'iframe')

    def __init__(self, base, check):
        super().__init__()
        self.base = base
        self.check = check
        self.stack = []
        self.hidden_at = None
        self.in_body = False
        self.body_ended = False
        self.title = None
        self.anchor = None
        self.parts = []
        self.links = []
        self.seen = set()
        self.link_budget = 6000
        self.next_check = monotonic() + 0.1
        self.line_starts = None

    def tick(self):
        if monotonic() >= self.next_check:
            self.check()
            self.next_check = monotonic() + 0.1

    def handle_starttag(self, tag, attrs):
        self.tick()
        parent = self.stack[-1] if self.stack else None
        # A nested list opens an independent scope; adjacent unclosed list
        # items instead trigger HTML5's implicit closing rules.
        if tag == 'li':
            closest = next((name for name in reversed(self.stack) if name in {'li', 'ul', 'ol', 'menu'}), None)
            if closest == 'li':
                raise _NeedsDOM
        if (len(self.stack) >= 256 or self.body_ended or tag in _SPECIAL
                or 'svg' in self.stack and tag not in _SVG
                or 'title' in self.stack or tag in _CLOSES_P and 'p' in self.stack
                or tag in _HEADINGS and _HEADINGS.intersection(self.stack)
                or tag in {'dt', 'dd'} and {'dt', 'dd'}.intersection(self.stack)
                or tag in {'a', 'button', 'form'} and tag in self.stack
                or tag == 'pre' and self.anchor is not None
                or not self.in_body and 'noscript' in self.stack and tag not in {'link', 'meta', 'style'}
                or parent in _SELECT_CHILDREN and tag not in _SELECT_CHILDREN[parent]
                or (parent in _TABLE_CHILDREN or tag in _TABLE_PARTS)
                and tag not in {'script', 'style', 'template'} and tag not in _TABLE_CHILDREN.get(parent, ())):
            raise _NeedsDOM
        # Duplicate attributes use the first occurrence in an HTML document.
        attrs = dict(reversed(attrs))
        if tag in {'html', 'body'} and 'hidden' in attrs:
            raise _NeedsDOM
        if tag == 'html':
            if self.stack or self.in_body:
                raise _NeedsDOM
        elif tag == 'head':
            if self.in_body or self.stack not in ([], ['html']):
                raise _NeedsDOM
        elif not self.in_body and self.hidden_at is None and tag not in _HEAD:
            if 'head' in self.stack:
                raise _NeedsDOM
            self.in_body = True
        elif tag == 'body':
            raise _NeedsDOM
        if tag in _VOID:
            return
        if self.hidden_at is None:
            if tag in _SKIP or 'hidden' in attrs:
                self.hidden_at = len(self.stack)
            elif tag == 'title':
                if self.in_body or self.title is not None:
                    raise _NeedsDOM
                self.title = []
            elif tag == 'a' and 'href' in attrs and len(self.links) < 16:
                if _AMBIGUOUS_ENTITY.search(self.get_starttag_text()):
                    raise _NeedsDOM
                self.anchor = (attrs['href'] or '', [])
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        if tag not in _VOID and tag != 'svg' and 'svg' not in self.stack:
            raise _NeedsDOM
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        self.tick()
        if not self.stack or self.stack[-1] != tag:
            raise _NeedsDOM
        self.stack.pop()
        if self.hidden_at is not None:
            if self.hidden_at == len(self.stack):
                self.hidden_at = None
        elif tag == 'a' and self.anchor is not None:
            self.finish_link()
        if tag in {'html', 'body'}:
            self.body_ended = True

    def finish_link(self):
        href, parts = self.anchor
        self.anchor = None
        label = _clip(''.join(parts).strip(_JS_SPACE), 160)
        if not label:
            return
        target = _link_url(self.base, href)
        if target is None or target in self.seen or len(target) > 2048:
            return
        cost = len(target) + 4 * len(label)
        if cost <= self.link_budget:
            self.seen.add(target)
            self.link_budget -= cost
            self.links.append({'text': label, 'url': target})

    def handle_data(self, data):
        self.tick()
        if self.stack and self.stack[-1] in _TABLE_CHILDREN and data.strip(' \t\n\r\f'):
            raise _NeedsDOM
        if not self.in_body and self.stack and self.stack[-1] == 'noscript' and data.strip(' \t\n\r\f'):
            raise _NeedsDOM
        if self.hidden_at is not None:
            return
        if '<' in data:
            # Escaped angle brackets are ordinary text (common in technical
            # articles). A raw '<' delivered as text can instead be malformed
            # markup on which HTMLParser and the HTML5 tokenizer disagree.
            if self.line_starts is None:
                self.line_starts = [0, *(match.end() for match in re.finditer('\n', self.rawdata))]
            line, column = self.getpos()
            if self.rawdata[self.line_starts[line - 1] + column] == '<':
                raise _NeedsDOM
        if self.stack and self.stack[-1] == 'title':
            self.title.append(data)
            return
        if not self.in_body:
            if not data.strip(' \t\r\n\f'):
                return
            if 'head' in self.stack:
                raise _NeedsDOM
            self.in_body = True
        if self.body_ended and data.strip(' \t\r\n\f'):
            raise _NeedsDOM
        if self.anchor is not None:
            self.anchor[1].append(data)
        if part := data.strip(_JS_SPACE):
            self.parts.append(part)

    def unknown_decl(self, data):
        raise _NeedsDOM

    def parse_marked_section(self, i, report=1):
        # The stdlib parser raises AssertionError on unknown marked sections.
        # Delegate this token, leaving similarly spelled script strings alone.
        raise _NeedsDOM

    def handle_decl(self, data):
        if not re.fullmatch(r'''doctype\s+html(?:\s+(?:public|system)\s+(?:"[^"]*"|'[^']*')(?:\s+(?:"[^"]*"|'[^']*'))?)?\s*''',
                            data, re.I):
            raise _NeedsDOM


def static_excerpt(markup, url, offset, limit, check):
    """Return the existing static snapshot fields, or None when Edge must resolve the markup."""
    check()
    if '\x00' in markup:
        return None
    for reference in _REFERENCE.finditer(markup):
        digits = reference[1] or reference[2]
        if len(digits) > 7:
            return None
        cp = int(digits, 16 if reference[1] else 10)
        if cp > 0x10ffff or unescape(reference[0] + ';') != chr(cp) or cp < 32:
            return None
    article = _Article(url, check)
    try:
        article.feed(markup.replace('\r\n', '\n').replace('\r', '\n'))
        if article.rawdata:
            return None  # Partial token or raw-text section at EOF.
        article.close()
        if article.stack:
            # The DOM still closes open elements at EOF. Require Edge if this
            # includes a title or an excluded region whose boundary is unclear.
            if article.hidden_at is not None or 'title' in article.stack:
                return None
            if article.anchor is not None:
                article.finish_link()
    except _NeedsDOM:
        return None
    check()
    text = _INLINE_SPACE.sub(' ', '\n'.join(article.parts))
    title = re.sub(r'[ \t\n\r\f]+', ' ', ''.join(article.title or ())).strip(_JS_SPACE)
    return {'title': _clip(title, 240), 'text': text[offset:offset + limit],
            'length': len(text), 'links': article.links}
