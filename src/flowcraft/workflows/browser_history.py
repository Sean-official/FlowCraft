"""Durable local receipts for public-browser observations and bounded actions."""
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import re
import unicodedata
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import UUID

from PIL import Image

from flowcraft.browser.errors import PublicNetworkError, PublicPageUnavailable, public_http_error_status
from flowcraft.browser.url_policy import normalize_public_url
from flowcraft.execution.control import BudgetExceeded, RunCancelled
from flowcraft.execution.file_policy import Conflict, ReplayBlocked
from flowcraft.records import utc


_SCHEMA = '''
CREATE TABLE IF NOT EXISTS browser_cu_history (
  node TEXT NOT NULL, turn INTEGER NOT NULL, receipt TEXT NOT NULL,
  PRIMARY KEY (node, turn)
);
CREATE TABLE IF NOT EXISTS browser_cu_frames (
  sha256 TEXT PRIMARY KEY, width INTEGER NOT NULL, height INTEGER NOT NULL, data BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS browser_cu_frame_nodes (
  node TEXT NOT NULL, sha256 TEXT NOT NULL REFERENCES browser_cu_frames(sha256),
  PRIMARY KEY (node, sha256)
);
'''
_MAX_FRAME_BYTES = 4 * 1024 * 1024
_MAX_RECEIPT_CHARS = 192 * 1024
_HEX_DIGEST = re.compile(r'[0-9a-f]{64}')
_SENSITIVE = re.compile(r'(?:(?<![a-z0-9])(?:access[_ -]?token|passw(?:or)?d|token|session[_ -]?id|signature|'
                        r'api[_ -]?key|secret|cookie|credential|csrf|bearer)(?![a-z0-9])|密钥|密码|凭据)', re.I)
_OPAQUE = re.compile(r'[A-Za-z0-9_+=./-]{33,}')
_ADDRESS = re.compile(r'https?://[^\s<>"\']+', re.I)
_REDACTED = '[已省略]'
_KINDS = {'act', 'record', 'capture', 'skip', 'finish', 'blocked'}
_ACTIONS = {'click', 'search', 'fill_query', 'press_enter', 'switch_tab', 'scroll', 'back', 'wait'}
_EVIDENCE = {'navigation', 'document', 'tab', 'pixels', 'input'}
_OUTCOMES = {'observed', 'stale'}
_ROLES = re.compile(r'[a-zA-Z_-]{1,32}')
_NETWORK_COUNTER = re.compile(r'[a-z][a-z_]{0,31}')


def _address(value):
    if not isinstance(value, str):
        return None
    try:
        parts = urlsplit(normalize_public_url(value))
    except ValueError:
        return None
    segments = []
    sensitive_path = False
    for segment in parts.path.split('/'):
        decoded = unquote(segment)
        sensitive_path |= _SENSITIVE.search(decoded) is not None
        if decoded and (sensitive_path or re.fullmatch(r'[\w.~-]{1,32}', decoded) is None):
            segments.append('%5Bredacted%5D')
        else:
            segments.append(segment)
    return urlunsplit((parts.scheme, parts.netloc, '/'.join(segments), '', ''))


def _label(value):
    if isinstance(value, str):
        value = ' '.join(''.join(' ' if unicodedata.category(ch).startswith('C') else ch for ch in value).split())[:180]
        value = _ADDRESS.sub(lambda match: _address(match.group()) or _REDACTED, value)
        return _REDACTED if _SENSITIVE.search(value) else _OPAQUE.sub(_REDACTED, value)
    return ''


def _identity(value):
    if isinstance(value, str) and len(value) == 36:
        try:
            if str(UUID(value)) == value:
                return value
        except ValueError:
            pass
    return None


def _bounds(value):
    if (isinstance(value, (list, tuple)) and len(value) == 4 and all(type(part) is int and 0 <= part <= 4096 for part in value)
            and value[2] > 0 and value[3] > 0):
        return list(value)
    return None


def _code(error):
    from flowcraft.browser.dynamic import BLOCK_MESSAGES

    if isinstance(error, RunCancelled):
        return 'cancelled'
    if isinstance(error, BudgetExceeded):
        return 'budget'
    if isinstance(error, ReplayBlocked):
        return 'unconfirmed'
    code = getattr(error, 'code', None)
    if isinstance(code, str) and (code in BLOCK_MESSAGES or code in PublicNetworkError._MESSAGES
                                  or code in {'coverage', 'model_decision', 'search_unavailable', 'search_detail_unverified', 'no_progress'}):
        return code
    return 'unavailable' if isinstance(error, PublicPageUnavailable) else 'internal'


def _status(error, *, dispatched):
    if isinstance(error, (RunCancelled, BudgetExceeded)):
        return 'unknown' if dispatched else 'stopped'
    incomplete = getattr(error, 'code', None) in ('browser_timeout', 'browser_unavailable', 'capture_failed', 'navigation_failed')
    if isinstance(error, ReplayBlocked) or (dispatched and (incomplete or not isinstance(error, PublicPageUnavailable))):
        return 'unknown'
    return 'failed'


def _put_frame(db, node, observation):
    raw = observation.png
    if not isinstance(raw, bytes) or not 0 < len(raw) <= _MAX_FRAME_BYTES:
        raise Conflict('Public browser frame exceeds the history capture bounds')
    with Image.open(BytesIO(raw)) as image:
        width, height = image.size
        if image.format != 'PNG' or not (0 < width <= 4096 and 0 < height <= 4096):
            raise Conflict('Public browser frame has invalid format or dimensions')
        image.verify()
    digest = sha256(raw).hexdigest()
    db.execute('INSERT OR IGNORE INTO browser_cu_frames VALUES (?, ?, ?, ?)', (digest, width, height, raw))
    db.execute('INSERT OR IGNORE INTO browser_cu_frame_nodes VALUES (?, ?)', (node, digest))
    return {'sha256': digest, 'width': width, 'height': height}


def _reference(db, node, observation):
    page = observation.page
    result = {'url': _address(page.get('url')), 'frame_id': _identity(page.get('frame_id')),
              'frame': _put_frame(db, node, observation)}
    if counters := network_counts(page):
        result['network'] = counters
    return result


def network_counts(page):
    network = page.get('network')
    if not isinstance(network, dict):
        return None
    counters = {}
    for key in ('accepted', 'refused'):
        counts = network.get(key)
        if isinstance(counts, dict):
            counters[key] = {name: count for name, count in list(counts.items())[:32]
                             if isinstance(name, str) and _NETWORK_COUNTER.fullmatch(name)
                             and type(count) is int and 0 <= count <= 10000}
    size = network.get('bytes')
    if type(size) is int and 0 <= size <= 1024 ** 3:
        counters['bytes'] = size
    return counters


def _controls(page, actual):
    geometry = {item['id']: item.get('bounds') for item in actual.get('controls', ())}
    result = []
    for item in page.get('controls', ()):
        if (identity := _identity(item.get('id'))) is None:
            continue
        role = item.get('role')
        control = {'id': identity, 'role': role if isinstance(role, str) and _ROLES.fullmatch(role) else 'control',
                   'label': _label(item.get('label'))}
        if not item.get('blocked') and (href := _address(item.get('href'))) is not None:
            control['href'] = href
        if type(item.get('selected')) is bool:
            control['selected'] = item['selected']
        for field in ('query_input', 'query_filled', 'focused', 'query_trigger', 'query_submit'):
            if type(item.get(field)) is bool:
                control[field] = item[field]
        if placeholder := _label(item.get('placeholder')):
            control['placeholder'] = placeholder
        if item.get('rel') == 'next':
            control['rel'] = 'next'
        if item.get('blocked') in ('scope', 'read_only', 'authentication', 'download', 'file_picker', 'popup_scope'):
            control['blocked'] = item['blocked']
        if (bounds := _bounds(geometry.get(identity))) is not None:
            control['bounds'] = bounds
        result.append(control)
    return result


def _decision(answer, controls, tabs):
    kind = answer.get('kind') if isinstance(answer, dict) else None
    decision = {'kind': kind if isinstance(kind, str) and kind in _KINDS else 'invalid'}
    raw = answer.get('action') if isinstance(answer, dict) else None
    name = raw.get('action') if isinstance(raw, dict) else None
    if not isinstance(name, str) or name not in _ACTIONS:
        return decision
    action = {'action': name}
    decision['action'] = action
    if name in {'click', 'search', 'fill_query', 'press_enter', 'switch_tab'}:
        target = raw.get('target')
        available = tabs if name == 'switch_tab' else controls
        selected = next((item for item in available if item['id'] == target), None)
        if selected is None:
            action['target_unverified'] = True
        else:
            action['target'] = target
            decision['target'] = selected
    if name == 'scroll':
        if raw.get('direction') in ('up', 'down', 'left', 'right'):
            action['direction'] = raw['direction']
        if type(raw.get('amount')) is int and 1 <= raw['amount'] <= 3:
            action['amount'] = raw['amount']
    return decision


class BrowserHistory:
    def __init__(self, control, node):
        self.control = control
        self.node = node
        with control.db() as db:
            db.executescript(_SCHEMA)
            # An interrupted process may have left an intent without a receipt.
            db.execute('''UPDATE browser_cu_history SET receipt=json_set(receipt, '$.result',
                json_object('status', CASE WHEN json_extract(receipt,'$.result.phase') IN ('open','action')
                                          THEN 'unknown' ELSE 'stopped' END, 'code', 'interrupted'))
                WHERE node=? AND json_extract(receipt,'$.result.status')='pending' ''', (node,))

    def has_unknown(self):
        with self.control.db(read_only=True) as db:
            return db.execute('''SELECT 1 FROM browser_cu_history
                                 WHERE node=? AND json_extract(receipt, '$.result.status')='unknown' LIMIT 1''',
                              (self.node,)).fetchone() is not None

    def cleanup_confirmed(self):
        with self.control.db(read_only=True) as db:
            latest = db.execute('''SELECT json_extract(receipt, '$.kind'), json_extract(receipt, '$.result.status')
                                   FROM browser_cu_history WHERE node=? ORDER BY turn DESC LIMIT 1''', (self.node,)).fetchone()
        return latest is not None and tuple(latest) == ('close', 'observed')

    def start(self, kind, *, address=None, page=None, observation=None, model_turn=None, decision_source=None):
        with self.control.db() as db:
            db.execute('BEGIN IMMEDIATE')
            turn = db.execute('SELECT COALESCE(MAX(turn), 0) + 1 FROM browser_cu_history WHERE node=?', (self.node,)).fetchone()[0]
            receipt = {'turn': turn, 'time': utc(), 'kind': kind, 'result': {'status': 'pending', 'phase': kind}}
            tabs = []
            if observation is not None:
                receipt['observation'] = {**_reference(db, self.node, observation),
                                          'controls': _controls(page, observation.page)}
                for tab in page.get('tabs', ()):
                    if (identity := _identity(tab.get('id'))) and (url := _address(tab.get('url'))):
                        tabs.append({'id': identity, 'role': 'tab', 'label': '', 'href': url,
                                     'active': tab.get('active') is True})
                if tabs:
                    receipt['observation']['tabs'] = tabs
            elif address is not None:
                receipt['observation'] = {'url': _address(address)}
            if model_turn is not None:
                receipt['model_turn'] = model_turn
            if decision_source is not None:
                receipt['decision_source'] = decision_source
            db.execute('INSERT INTO browser_cu_history VALUES (?, ?, ?)', (self.node, turn, json.dumps(receipt, ensure_ascii=False)))
        source_url = observation.page.get('url') if observation is not None else None
        return _Turn(self, receipt, tabs, source_url)

    @contextmanager
    def turn(self, kind, **kwargs):
        turn = self.start(kind, **kwargs)
        try:
            yield turn
        except Exception as error:
            turn.fail(error)
            raise
        else:
            if turn.pending:
                turn.finish('no_action')


class _Turn:
    def __init__(self, history, receipt, tabs, source_url):
        self.history = history
        self.receipt = receipt
        self.tabs = tabs
        self.source_url = source_url

    @property
    def pending(self):
        return self.receipt['result']['status'] == 'pending'

    @property
    def number(self):
        return self.receipt['turn']

    def select(self, answer):
        self.receipt['decision'] = _decision(answer, self.receipt['observation']['controls'], self.tabs)
        self._save()

    def dispatch(self):
        self.receipt['result']['phase'] = 'action'
        self._save()

    def finish(self, status, *, after=None, code=None, progress=None, http_status=None):
        prior = self.receipt['result']
        result = {'status': status}
        if code is not None:
            result['code'] = code
        if (http_status := public_http_error_status(http_status)) is not None:
            result['http_status'] = http_status
        if progress is not None:
            result['progress'] = progress
        self.receipt['result'] = result
        try:
            self._save(after=after)
        except Exception:
            self.receipt['result'] = prior
            raise

    def fail(self, error):
        code = _code(error)
        http_status = getattr(error, 'http_status', None)
        if self.pending:
            self.finish(_status(error, dispatched=self.receipt['result']['phase'] in {'action', 'open'}),
                        code=code, http_status=http_status)
        else:
            result = self.receipt['result']
            result['code'] = code
            if (http_status := public_http_error_status(http_status)) is not None:
                result['http_status'] = http_status
            else:
                result.pop('http_status', None)
            self._save()

    def _save(self, *, after=None):
        node, control = self.history.node, self.history.control
        with control.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if after is not None:
                result = self.receipt['result']
                result['after'] = _reference(db, node, after)
                after_url = after.page.get('url')
                if isinstance(self.source_url, str) and isinstance(after_url, str):
                    result['url_changed'] = self.source_url != after_url
                outcome = after.page.get('action_result') or {}
                if outcome.get('state') in _OUTCOMES:
                    result['outcome'] = outcome['state']
                if outcome.get('evidence') in _EVIDENCE:
                    result['evidence'] = outcome['evidence']
                if outcome.get('submitted_query') is True:
                    result['submitted_query'] = True
                if (outcome.get('wait_condition') in {'page_change','visible_text'}
                        and outcome.get('wait_outcome') in {'changed','matched','resample','timeout'}):
                    result.update(wait_condition=outcome['wait_condition'], wait_outcome=outcome['wait_outcome'])
                if any(item.get('query_filled') is True for item in after.page.get('controls', ())):
                    result['query_filled'] = True
            db.execute('UPDATE browser_cu_history SET receipt=? WHERE node=? AND turn=?',
                       (json.dumps(self.receipt, ensure_ascii=False), node, self.receipt['turn']))


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def history_page(control, node, *, after=0, limit=50):
    if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError('Invalid browser history page cursor or limit')
    with control.db(read_only=True) as db:
        rows = db.execute('''SELECT turn, CASE WHEN length(receipt)<=? THEN receipt END AS receipt
                              FROM browser_cu_history WHERE node=? AND turn>? ORDER BY turn LIMIT ?''',
                          (_MAX_RECEIPT_CHARS, node, after, limit + 1)).fetchall() if _has_table(db, 'browser_cu_history') else []
    if any(row['receipt'] is None for row in rows[:limit]):
        raise ValueError('Browser history receipt exceeds the storage bound')
    return {'turns': [json.loads(row['receipt']) for row in rows[:limit]],
            'next_after': rows[limit - 1]['turn'] if len(rows) > limit else None}


def history_frame(control, node, sha256_value):
    if not isinstance(sha256_value, str) or _HEX_DIGEST.fullmatch(sha256_value) is None:
        return None
    with control.db(read_only=True) as db:
        row = db.execute('''SELECT width,height,data FROM browser_cu_frames JOIN browser_cu_frame_nodes USING (sha256)
                            WHERE node=? AND sha256=? AND length(data) BETWEEN 1 AND ?''',
                         (node, sha256_value, _MAX_FRAME_BYTES)).fetchone() if _has_table(db, 'browser_cu_frame_nodes') else None
    if row is None or sha256(row['data']).hexdigest() != sha256_value:
        return None
    try:
        with Image.open(BytesIO(row['data'])) as image:
            if image.format != 'PNG' or image.size != (row['width'], row['height']):
                return None
            image.verify()
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None
    return {'data': row['data'], 'sha256': sha256_value, 'width': row['width'], 'height': row['height']}
