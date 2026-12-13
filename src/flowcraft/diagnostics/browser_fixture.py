"""Experimental screenshot/coordinate CU on an owned, offline headless Edge page.

This is deliberately absent from the production tool registry. Only the helper's
fixed interaction fixture is available; arbitrary URLs, HTML and JavaScript are
not accepted. Browser input is page input, never Windows mouse/keyboard input.
"""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid

from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, Unsupported
from flowcraft.records import replace_record_file
from flowcraft.execution.process_environment import helper_environment


from flowcraft.paths import PROJECT_ROOT
WORKER = PROJECT_ROOT / 'scripts/browser_cu_worker.mjs'
VIEWPORT = (1024, 768)
FRAME_MAX_AGE = 5.0
MAX_PNG_BYTES = 4 * 1024 * 1024
KEYS = frozenset({'Enter', 'Backspace', 'Delete', 'ArrowLeft', 'ArrowRight',
                  'ArrowUp', 'ArrowDown', 'Home', 'End'})
COUNTERS = frozenset({'pointerdown', 'pointerup', 'click', 'keydown', 'keyup',
                     'keypress', 'beforeinput', 'input', 'button_clicks',
                     'canvas_clicks', 'canvas_keys', 'untrusted'})
ELEMENTS = frozenset({'input', 'button', 'editor', 'canvas'})


def _uuid(value):
    try:
        if not isinstance(value, str) or str(uuid.UUID(value)) != value:
            raise ValueError
    except (ValueError, AttributeError, TypeError):
        raise Denied('Browser CU identity must be a canonical UUID') from None
    return value


def _directory(value):
    path = Path(value).absolute()
    root = PROJECT_ROOT / '.runtime' / 'background-cu'
    if path.name != 'browser' or path.parent.parent != root:
        raise Denied('Browser CU is restricted to its experimental runtime directory')
    _uuid(path.parent.name)
    for item in (path, *path.parents):
        if item.is_symlink() or getattr(item, 'is_junction', lambda: False)():
            raise Denied('Browser CU paths cannot be links')
    if path.resolve() != path:
        raise Denied('Browser CU paths must be canonical')
    return path


def _write_record(path, value, *, new=False):
    """Commit intent before sending any action, including a data flush/fsync."""
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')
    temporary = path if new else path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    with temporary.open('xb') as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    if not new:
        try:
            replace_record_file(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode('utf-8')).hexdigest()


def _text(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 128
            or len(value.encode('utf-8', errors='surrogatepass')) > 1024
            or any(unicodedata.category(c) in {'Cc', 'Cf', 'Cs'} for c in value)):
        raise Denied('Browser CU text must be bounded literal printable text')
    return 'keys' if all(32 <= ord(c) <= 126 for c in value) else 'insert_text'


def _validate_state(state):
    if (not isinstance(state, dict) or set(state.get('counters', {})) != COUNTERS
            or any(type(v) is not int or v < 0 for v in state['counters'].values())
            or state['counters']['untrusted'] != 0
            or state.get('active') not in ELEMENTS | {'body'}
            or not all(isinstance(state.get(name), str) and len(state[name]) <= 2048 for name in ('input', 'editor'))
            or not isinstance(state.get('canvas'), dict)
            or any(type(state['canvas'].get(k)) is not int for k in ('x', 'y'))):
        raise Conflict('Browser CU page state is invalid')
    selection = state.get('selection')
    if selection is not None and (not isinstance(selection, list) or len(selection) != 2
                                  or any(type(v) is not int or not 0 <= v <= 4096 for v in selection)
                                  or selection[0] > selection[1]):
        raise Conflict('Browser CU selection state is invalid')
    return state


def _insert(value, selection, text):
    # DOM selections use UTF-16 code units, while Python strings use code points.
    raw = value.encode('utf-16-le')
    start, end = selection
    return (raw[:2 * start] + text.encode('utf-16-le') + raw[2 * end:]).decode('utf-16-le')


class BrowserComputerUse:
    """Single-use experimental session with fresh-frame and action ledgers.

    Every successful observation supersedes the previous frame. Every action
    consumes its frame and UUID once, even if its outcome becomes UNKNOWN.
    """
    def __init__(self, directory: Path, *, check=lambda: None, timeout_s=30):
        if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (float, int))
                or not math.isfinite(timeout_s) or not 0 < timeout_s <= 120):
            raise ValueError('Browser CU timeout must be finite and bounded')
        self.directory = _directory(directory)
        self.check, self.timeout_s = check, float(timeout_s)
        self.process = None
        self.messages = queue.Queue()
        self.deadline = None
        self.last_frame = None
        self.unknown = False
        self.cleanup_confirmed = False
        self.closed = False
        self.version = None
        self.action_count = 0
        self.owned = False

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.close()
        return False

    def _reader(self):
        try:
            while True:
                line = self.process.stdout.readline(131073)
                if not line:
                    break
                if len(line.encode('utf-8')) > 131072 or not line.endswith('\n'):
                    self.messages.put(Conflict('Browser CU metadata exceeds its bound'))
                    break
                try:
                    value = json.loads(line)
                    if not isinstance(value, dict): raise ValueError
                    self.messages.put(value)
                except (ValueError, TypeError):
                    self.messages.put(Conflict('Browser CU helper returned invalid metadata'))
                    break
        except (OSError, ValueError):
            pass
        finally:
            self.messages.put(None)

    def start(self):
        if self.process is not None or self.closed:
            raise ReplayBlocked('Browser CU sessions cannot be restarted')
        self.check()
        if self.directory.exists() and any(self.directory.iterdir()):
            raise ReplayBlocked('Existing Browser CU evidence cannot be replayed or overwritten')
        node = shutil.which('node')
        if not node or not WORKER.is_file() or not (PROJECT_ROOT / 'frontend/node_modules/playwright/index.mjs').is_file():
            raise Unsupported('The local Browser CU helper is unavailable')
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / 'actions').mkdir()
        (self.directory / 'frames').mkdir()
        _write_record(self.directory / 'session.json', {'state': 'STARTING', 'fixture': 'offline-controls-v1'}, new=True)
        self.owned = True
        self.deadline = time.monotonic() + self.timeout_s
        try:
            self.process = subprocess.Popen([node, str(WORKER)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding='utf-8', cwd=PROJECT_ROOT,
                env=helper_environment(), creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            threading.Thread(target=self._reader, name='browser-cu-output', daemon=True).start()
            result = self._rpc({'op': 'start', 'directory': str(self.directory),
                                'timeout_ms': max(1, int(self.timeout_s * 1000))})
            if not isinstance(result.get('version'), str) or not 1 <= len(result['version']) <= 100:
                raise Conflict('Browser CU version was not confirmed')
            self.version = result['version']
            _write_record(self.directory / 'session.json', {'state': 'ACTIVE', 'fixture': 'offline-controls-v1',
                                                          'version': self.version})
        except Exception:
            self.unknown = True
            self.close()
            raise

    def _rpc(self, command):
        self.check()
        if self.process is None or self.closed:
            raise Conflict('Browser CU session is not active')
        request_id = str(uuid.uuid4())
        try:
            self.process.stdin.write(json.dumps({**command, 'request_id': request_id}, ensure_ascii=False) + '\n')
            self.process.stdin.flush()
        except (OSError, ValueError):
            raise Conflict('Browser CU helper request was not confirmed') from None
        while True:
            self.check()
            if time.monotonic() >= self.deadline:
                raise TimeoutError('Browser CU experiment exceeded its deadline')
            try:
                value = self.messages.get(timeout=0.03)
            except queue.Empty:
                continue
            if value is None: raise Conflict('Browser CU helper exited without confirming its request')
            if isinstance(value, Exception): raise value
            if value.get('request_id') != request_id:
                raise Conflict('Browser CU response identity differs')
            if value.get('ok') is not True:
                raise Conflict('Browser CU helper did not confirm the operation')
            return value

    def observe(self):
        self.last_frame = None
        result = self._rpc({'op': 'observe'})
        frame_id = _uuid(result.get('frame_id'))
        path = self.directory / 'frames' / (frame_id + '.png')
        if not path.is_file() or path.stat().st_size > MAX_PNG_BYTES:
            raise Conflict('Browser CU screenshot is missing or oversized')
        raw = path.read_bytes()
        from PIL import Image
        try:
            with Image.open(io.BytesIO(raw)) as picture:
                if picture.format != 'PNG' or picture.size != VIEWPORT: raise ValueError
                picture.verify()
        except (OSError, ValueError):
            raise Conflict('Browser CU screenshot is not a valid viewport PNG') from None
        sha256 = hashlib.sha256(raw).hexdigest()
        if result.get('sha256') != sha256:
            raise Conflict('Browser CU screenshot fingerprint differs')
        boxes = result.get('boxes')
        if not isinstance(boxes, dict) or set(boxes) != ELEMENTS:
            raise Conflict('Browser CU control coordinates are invalid')
        for box in boxes.values():
            if (not isinstance(box, dict) or set(box) != {'x', 'y', 'width', 'height'}
                    or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in box.values())
                    or min(box.values()) < 0 or box['width'] <= 0 or box['height'] <= 0
                    or box['x'] + box['width'] > VIEWPORT[0] or box['y'] + box['height'] > VIEWPORT[1]):
                raise Conflict('Browser CU control coordinates are outside its viewport')
        state = _validate_state(result.get('state'))
        self.last_frame = {'frame_id': frame_id, 'sha256': sha256, 'path': str(path),
                           'boxes': boxes, 'state': state, 'observed': time.monotonic()}
        return {key: value for key, value in self.last_frame.items() if key != 'observed'}

    def _action(self, op, parameters, *, frame_id, action_id):
        self.check()
        if self.closed:
            raise ReplayBlocked('Closed Browser CU sessions cannot accept actions')
        _uuid(action_id)
        if self.unknown:
            raise ReplayBlocked('An UNKNOWN Browser CU action requires review before any further action')
        frame = self.last_frame
        if (not frame or frame_id != frame['frame_id']
                or time.monotonic() - frame['observed'] >= FRAME_MAX_AGE):
            raise Conflict('Browser CU requires the latest unconsumed fresh frame')
        if hashlib.sha256(Path(frame['path']).read_bytes()).hexdigest() != frame['sha256']:
            raise Conflict('Browser CU frame changed before its action')
        journal = self.directory / 'actions' / (action_id + '.json')
        if journal.exists():
            raise ReplayBlocked('Browser CU action identities are single-use')
        intent_parameters = dict(parameters)
        if 'text' in intent_parameters:
            text = intent_parameters.pop('text')
            intent_parameters.update(text_sha256=hashlib.sha256(text.encode('utf-8')).hexdigest(), text_length=len(text))
        binding = {'op': op, 'frame_id': frame_id, 'frame_sha256': frame['sha256'], 'parameters': intent_parameters}
        intent = {'state': 'IN_FLIGHT', 'action_id': action_id, 'binding': binding}
        _write_record(journal, intent, new=True)
        self.last_frame = None
        try:
            result = self._rpc({'op': op, **parameters, 'frame_id': frame_id,
                                'frame_sha256': frame['sha256'], 'action_id': action_id})
            self.check()
            after = _validate_state(result.get('state'))
            delta = self._verify_event_delta(op, parameters, frame, after)
            _write_record(journal, {**intent, 'state': 'VERIFIED', 'state_sha256': _digest(after), 'event_delta': delta})
            self.action_count += 1
            return {'action_id': action_id, 'frame_id': frame_id, 'state': after, 'event_delta': delta,
                    'mode': parameters.get('mode'), 'verified': True}
        except Exception as error:
            self.unknown = True
            _write_record(journal, {**intent, 'state': 'UNKNOWN', 'error_type': type(error).__name__})
            raise

    @staticmethod
    def _verify_event_delta(op, parameters, frame, after):
        before = frame['state']
        delta = {name: after['counters'][name] - before['counters'][name] for name in COUNTERS}
        if min(delta.values()) < 0 or delta['untrusted']:
            raise Conflict('Browser CU event counters are inconsistent')
        if op == 'click':
            target = next((name for name, box in frame['boxes'].items()
                           if box['x'] <= parameters['x'] < box['x'] + box['width']
                           and box['y'] <= parameters['y'] < box['y'] + box['height']), None)
            if (target is None or any(delta[name] != 1 for name in ('pointerdown', 'pointerup', 'click'))
                    or delta['button_clicks'] != int(target == 'button')
                    or delta['canvas_clicks'] != int(target == 'canvas') or after['active'] != target
                    or delta['keydown'] or delta['keyup'] or delta['input']):
                raise Conflict('Browser CU click did not produce its independent page events')
        elif op == 'type_text':
            target = before['active']
            count = len(parameters['text']) if parameters['mode'] == 'keys' else 1
            key_count = len(parameters['text']) if parameters['mode'] == 'keys' else 0
            if (target not in {'input', 'editor'} or after['active'] != target
                    or delta['input'] != count or delta['keydown'] != key_count
                    or delta['keyup'] != key_count or delta['keypress'] != key_count
                    or any(delta[name] for name in ('click', 'pointerdown', 'pointerup', 'button_clicks', 'canvas_clicks'))):
                raise Conflict('Browser CU text event semantics differ from the selected mode')
            if target == 'input' and after['input'] != _insert(before['input'], before['selection'], parameters['text']):
                raise Conflict('Browser CU input value differs from the literal text action')
        elif op == 'press_key':
            if delta['keydown'] != 1 or delta['keyup'] != 1 or delta['pointerdown'] or delta['pointerup']:
                raise Conflict('Browser CU key did not produce one down/up event pair')
        return delta

    def click(self, x, y, *, frame_id, action_id):
        if (any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) for v in (x, y))
                or not 0 <= x < VIEWPORT[0] or not 0 <= y < VIEWPORT[1]):
            raise Denied('Browser CU click coordinates must be viewport CSS pixels')
        return self._action('click', {'x': x, 'y': y}, frame_id=frame_id, action_id=action_id)

    def type_text(self, text, *, frame_id, action_id):
        mode = _text(text)
        return self._action('type_text', {'text': text, 'mode': mode}, frame_id=frame_id, action_id=action_id)

    def press_key(self, key, *, frame_id, action_id):
        if key not in KEYS:
            raise Denied('Browser CU key is outside the finite key allowlist')
        return self._action('press_key', {'key': key}, frame_id=frame_id, action_id=action_id)

    def close(self):
        if self.closed:
            if not self.cleanup_confirmed: raise ReplayBlocked('Browser CU cleanup was not confirmed')
            return
        self.closed = True
        confirmed = self.process is None
        if self.process is not None:
            request_id = str(uuid.uuid4())
            try:
                self.process.stdin.write(json.dumps({'op': 'close', 'request_id': request_id}) + '\n')
                self.process.stdin.flush()
                self.process.wait(timeout=6)
                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    try: value = self.messages.get(timeout=0.03)
                    except queue.Empty: continue
                    if isinstance(value, dict) and value.get('request_id') == request_id:
                        confirmed = value.get('cleanup_confirmed') is True
                    if value is None: break
            except (OSError, ValueError, subprocess.SubprocessError):
                # Only the exact Popen Node helper may be terminated. There is
                # intentionally no Edge PID enumeration or process termination.
                try:
                    if self.process.poll() is None: self.process.kill(); self.process.wait(timeout=3)
                except (OSError, subprocess.SubprocessError): pass
            finally:
                for stream in (self.process.stdin, self.process.stdout):
                    try: stream.close()
                    except (OSError, ValueError): confirmed = False
        self.cleanup_confirmed = confirmed
        if self.owned and self.directory.is_dir() and (self.directory / 'session.json').exists():
            _write_record(self.directory / 'session.json', {'state': 'UNKNOWN' if self.unknown or not confirmed else 'CLOSED',
                'fixture': 'offline-controls-v1', 'version': self.version, 'cleanup_confirmed': confirmed,
                'verified_actions': self.action_count})
        if not confirmed:
            raise ReplayBlocked('Browser CU cleanup could not be confirmed; do not replay')


def run_browser_cu(directory: Path, *, check=lambda: None, timeout_s=30) -> dict:
    """Run a closed control/event matrix; not a general website capability."""
    session = BrowserComputerUse(directory, check=check, timeout_s=timeout_s)
    matrix = []
    def perform(name, method, value=None, *, target=None, expected=None):
        frame = session.observe()
        arguments = {'frame_id': frame['frame_id'], 'action_id': str(uuid.uuid4())}
        if target:
            box = frame['boxes'][target]
            outcome = session.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2, **arguments)
        else:
            outcome = getattr(session, method)(value, **arguments)
        passed = expected is None or expected(outcome['state'])
        matrix.append({'name': name, 'passed': bool(passed), 'action_id': outcome['action_id'],
                       'frame_id': outcome['frame_id'], 'mode': outcome['mode'], 'event_delta': outcome['event_delta']})
        if not passed: raise Conflict('Browser CU fixed matrix state oracle failed')
        return outcome['state']
    try:
        with session:
            perform('input_coordinate_click', 'click', target='input')
            perform('ascii_down_up_input', 'type_text', 'ABCD', expected=lambda s: s['input'] == 'ABCD')
            perform('input_arrow_left', 'press_key', 'ArrowLeft', expected=lambda s: s['selection'] == [3, 3])
            perform('input_insert_at_caret', 'type_text', 'x', expected=lambda s: s['input'] == 'ABCxD')
            perform('input_backspace', 'press_key', 'Backspace', expected=lambda s: s['input'] == 'ABCD')
            perform('input_home', 'press_key', 'Home', expected=lambda s: s['selection'] == [0, 0])
            perform('input_delete', 'press_key', 'Delete', expected=lambda s: s['input'] == 'BCD')
            perform('input_end', 'press_key', 'End', expected=lambda s: s['selection'] == [3, 3])
            perform('input_arrow_left_again', 'press_key', 'ArrowLeft', expected=lambda s: s['selection'] == [2, 2])
            perform('input_arrow_right', 'press_key', 'ArrowRight', expected=lambda s: s['selection'] == [3, 3])
            perform('input_arrow_up', 'press_key', 'ArrowUp')
            perform('input_arrow_down', 'press_key', 'ArrowDown')
            perform('input_end_before_unicode', 'press_key', 'End')
            perform('chinese_emoji_insert_text_only_input', 'type_text', '中文🙂', expected=lambda s: s['input'] == 'BCD中文🙂')
            perform('input_enter', 'press_key', 'Enter', expected=lambda s: s['input'] == 'BCD中文🙂')
            perform('button_coordinate_click', 'click', target='button', expected=lambda s: s['counters']['button_clicks'] == 1)
            perform('button_enter', 'press_key', 'Enter', expected=lambda s: s['counters']['button_clicks'] == 2)
            perform('contenteditable_coordinate_click', 'click', target='editor')
            perform('contenteditable_ascii', 'type_text', 'Edit', expected=lambda s: s['editor'] == 'Edit')
            perform('contenteditable_chinese_emoji', 'type_text', '中文🙂', expected=lambda s: s['editor'] == 'Edit中文🙂')
            perform('contenteditable_enter', 'press_key', 'Enter')
            perform('contenteditable_second_line', 'type_text', 'Z', expected=lambda s: s['editor'] == 'Edit中文🙂\nZ')
            clicked = perform('canvas_coordinate_click', 'click', target='canvas', expected=lambda s: s['counters']['canvas_clicks'] == 1)
            point = dict(clicked['canvas'])
            for key, dx, dy in (('ArrowLeft', -5, 0), ('ArrowRight', 5, 0), ('ArrowUp', 0, -5), ('ArrowDown', 0, 5)):
                point = {'x': point['x'] + dx, 'y': point['y'] + dy}
                perform('canvas_' + key, 'press_key', key, expected=lambda s, p=point: s['canvas'] == p)
            final = session.observe()
            if final['state']['counters']['canvas_keys'] != 4:
                raise Conflict('Browser CU canvas did not receive its directional keys')
        report = {'passed': True, 'fixture': 'offline-controls-v1', 'execution': 'headless-browser-page-input',
                  'application': 'Microsoft Edge', 'version': session.version, 'cleanup_confirmed': session.cleanup_confirmed,
                  'model_calls': 0, 'action_count': session.action_count, 'matrix': matrix,
                  'final_frame_id': final['frame_id'], 'final_state_sha256': _digest(final['state']),
                  'input_semantics': {'ascii': 'keydown/keypress/input/keyup', 'unicode': 'insertText/input only; not an OS IME'},
                  'scope': 'fixed offline browser fixture only; no arbitrary websites or native applications'}
        _write_record(session.directory / 'report.json', report, new=True)
        return {**report, 'report': str(session.directory / 'report.json')}
    except Exception as error:
        if session.owned and session.directory.is_dir() and not (session.directory / 'report.json').exists():
            _write_record(session.directory / 'report.json', {'passed': False, 'error_type': type(error).__name__,
                'cleanup_confirmed': session.cleanup_confirmed, 'action_count': session.action_count, 'matrix': matrix}, new=True)
        raise
