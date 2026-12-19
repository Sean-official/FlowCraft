"""Application-independent UIA/window-message backend for host-owned windows.

No HWND, process, application, command or desktop can be selected by an action.
The trusted supplier owns that authority. Input uses window messages or an
explicit semantic UIA operation; hardware input and script execution do not
exist in this backend.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
import copy
import hashlib
import io
import math
from pathlib import PureWindowsPath
import time
from typing import Callable, Mapping

from flowcraft.computer.control_query import ITEM_CONTAINERS, in_viewport, scope_complete
from flowcraft.computer.uia_subtree import ANCESTOR_FIELDS, control_ancestors, read_subtree, request_for
from flowcraft.execution.failures import tagged
from flowcraft.computer.diagnostic_stages import failure_point
from flowcraft.computer.screenshot_surface import ScreenshotAccess
from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.computer.window_messages import NativeWindow, WindowBinding, WindowRenderUnavailable, KEYS as VIRTUAL_KEYS
from flowcraft.computer.protocol import (Capture, ComputerAction, Control, KEYS, LIST_FOCUS_UNCONFIRMED,
                                      Observation, PreparedAction, VerificationEvidence)
from flowcraft.computer.session import ObservationChanged
from flowcraft.computer.shell_dialog import open_dialog_controls
from flowcraft.records import json_digest as digest


class OwnedWindowTransition(Conflict):
    """The trusted host has no unique ready modal during a window handoff."""


@dataclass(frozen=True)
class NativeContext:
    binding: WindowBinding
    native: NativeWindow
    check: Callable[[], None]
    scope: str
    close: Callable[[], dict] | None = None
    metadata: dict = field(default_factory=dict)
    # Trusted host evidence for commands whose effects are outside the target
    # (menus, dialogs, saved artifacts). Must bind the target and establish a
    # new expected state; enqueue success or unrelated UI churn is not evidence.
    click_verifier: Callable[[Capture, Control | None, Capture], bool | VerificationEvidence] | None = None
    # Resource ownership can remain valid while a previously active modal closes.
    check_owner: Callable[[], None] | None = None
    drag_reorder: bool = False
    local_visual_reader: object | None = None
    screenshot_access: ScreenshotAccess | None = None


ROLES = {50000: 'button', 50002: 'checkbox', 50003: 'combobox', 50004: 'edit',
         50005: 'link', 50006: 'image', 50007: 'listitem', 50008: 'list', 50009: 'menu',
         50010: 'menubar', 50011: 'menuitem', 50012: 'progressbar', 50013: 'radiobutton',
         50014: 'scrollbar', 50015: 'slider', 50016: 'spinner', 50017: 'statusbar',
         50018: 'tab', 50019: 'tabitem', 50020: 'text', 50021: 'toolbar', 50022: 'tooltip',
         50023: 'tree', 50024: 'treeitem', 50025: 'custom', 50026: 'group', 50027: 'thumb',
         50028: 'datagrid', 50029: 'dataitem', 50030: 'document', 50031: 'splitbutton',
         50032: 'window', 50033: 'pane', 50034: 'header', 50035: 'headeritem', 50036: 'table',
         50037: 'titlebar'}
CLICK_ROLES = {'button', 'checkbox', 'combobox', 'edit', 'link', 'listitem', 'menuitem',
               'radiobutton', 'scrollbar', 'slider', 'spinner', 'tabitem', 'treeitem',
               'custom', 'dataitem', 'document', 'splitbutton'}
TOGGLE_STATES = {0: 'off', 1: 'on', 2: 'indeterminate'}
EXPAND_STATES = {0: 'collapsed', 1: 'expanded', 2: 'partially_expanded', 3: 'leaf'}
REORDER_ROLES = {'listitem': 'list', 'treeitem': 'tree', 'dataitem': 'datagrid'}
LIST_FOCUS_READ_LIMIT = 16


def _reorder_group(info):
    ancestors = info.get('ancestors', [])
    if not ancestors:
        return None
    role = REORDER_ROLES.get(info.get('role'))
    parent = ancestors[0]
    if role is None or parent.get('role') != role or not parent.get('hwnd'):
        return None
    return parent['hwnd'], digest({key: parent.get(key) for key in ('role', 'class_name', 'runtime_id', 'automation_id')})


def _normal_text(value, class_name='', *, paragraph_end=True):
    if not isinstance(value, str): return None
    if 'nativeeditcontext' in class_name.lower().replace('-', ''):
        value = value.replace('\r\n', '\n').replace('\r', '\n')
        if paragraph_end and value.endswith('\n'): value = value[:-1]
    return value


def _edit_selection(state):
    """Map the native selection to Python string offsets without splitting a surrogate pair."""
    encoded = state.value.encode('utf-16-le')
    try:
        return tuple(len(encoded[:offset * 2].decode('utf-16-le')) for offset in state.selection)
    except UnicodeDecodeError:
        return None


def _scroll_position(info, axis):
    position = info.get('scroll')
    if (not isinstance(position, (tuple, list)) or len(position) != 2
            or any(type(value) not in {float, int} or not math.isfinite(value) or not -1 <= value <= 100
                   for value in position)
            or position[axis] < 0):
        return None
    return position


def _same_control(before, after):
    return after.enabled and not after.sensitive and (
        before.id, before.role, before.label, before.automation_id, before.container_id
    ) == (after.id, after.role, after.label, after.automation_id, after.container_id)


def _window_exists(hwnd):
    import win32gui
    return bool(win32gui.IsWindow(hwnd))


def _runtime_id(element):
    try:
        value = tuple(int(v) for v in element.GetRuntimeId())
        return value if 1 <= len(value) <= 64 else ()
    except Exception:
        return ()


def _location_parts(value):
    # Interpret the address as readback only. It is never passed to the app or opened by the host.
    if not isinstance(value, str) or any(ord(character) < 32 for character in value):return None
    spelling = value.replace('/', '\\')
    if any(part in {'.', '..'} for part in spelling.split('\\')):return None
    path = PureWindowsPath(spelling)
    return path.parts if path.is_absolute() else None


def _focus_at(context, hwnd):
    reader = getattr(context.native, 'focused_hwnd', None)
    if hwnd and callable(reader):
        try:return reader(hwnd)
        except (OSError, TimeoutError):pass
    return None


def _standard_listview(context, hwnd):
    identify = getattr(context.native, 'standard_listview', None)
    if hwnd and callable(identify):
        try:return bool(identify(hwnd))
        except (OSError, TimeoutError):pass
    return False


class _SnapshotAncestry:
    """Paths to one verified root, held only during one full UIA enumeration."""

    def __init__(self, provider, root, *, full, parent_request=None):
        self.provider = provider
        self.root = root
        self.full = full
        self.parent_request = parent_request
        self.paths = {}
        self.queries = self.reused = 0

    def resolve(self, element, info):
        client = self.provider.client
        current = element
        parents = []
        seen = {info['runtime_id']} if info['runtime_id'] else set()
        while not client.CompareElements(current, self.root):
            if len(parents) >= 31:
                raise Conflict('Accessibility ancestry exceeds its bound')
            walker = client.ControlViewWalker
            if self.parent_request is None:
                current = walker.GetParentElement(current)
            else:
                # This fetches the live parent, never a parent retained from the initial frame.
                try:
                    current = walker.GetParentElementBuildCache(current, self.parent_request)
                except Exception as error:
                    if not _unsupported_cache(error):
                        raise
                    self.parent_request = None
                    self.provider.context.check()
                    self.provider.context.native.check()
                    current = walker.GetParentElement(current)
            self.queries += 1
            if not current:
                raise Conflict('Accessibility target escaped the owned root')
            ident = _runtime_id(current)
            if ident and ident in seen:
                raise Conflict('Accessibility ancestry has a cycle')
            if ident:
                seen.add(ident)
            # Always observe the direct edge. Only join an already proven suffix
            # when the live parent and the enumerated UIA element agree.
            cached = self.paths.get(ident)
            if cached is not None:
                previous, suffix = cached
                if not client.CompareElements(current, previous):
                    raise Conflict('Accessibility parent identity changed')
                if len(parents) + len(suffix) > 31:
                    raise Conflict('Accessibility ancestry exceeds its bound')
                if any(row['runtime_id'] in seen for row in suffix[1:]):
                    raise Conflict('Accessibility ancestry has a cycle')
                parents.extend(suffix)
                self.reused += len(suffix) - 1
                break
            parents.append(self.provider._attrs(current, cached=True) if self.parent_request is not None
                           else self.provider._attrs(current))

        # An incomplete ID chain is still observable, but not a reusable proof.
        # The path holds the original info so later sensitivity flags are retained.
        if self.full and info['runtime_id']:
            path = (info, *parents)
            if all(row['runtime_id'] and row['pid'] == self.provider.context.binding.pid for row in path):
                self.paths[info['runtime_id']] = element, path
        return ([{key: parent.get(key) for key in ANCESTOR_FIELDS} for parent in parents],
                any(parent.get('sensitive') for parent in parents))


def _unsupported_cache(error):
    return isinstance(error, (AttributeError, NotImplementedError)) or type(error).__name__ == 'COMError'


class _UIAProvider:
    """Bounded root-subtree observation; never UIA's global desktop root."""
    _FRAME_PROPERTIES = (
        'BoundingRectangle', 'ControlType', 'Name', 'AutomationId', 'ClassName', 'FrameworkId',
        'ProcessId', 'NativeWindowHandle', 'IsEnabled', 'HasKeyboardFocus', 'IsOffscreen',
        'IsKeyboardFocusable',
    )
    _FRAME_PATTERNS = ('Value', 'Text', 'Scroll', 'SelectionItem', 'Invoke', 'Toggle', 'ExpandCollapse', 'GridItem')

    def __init__(self, context):
        import comtypes
        import comtypes.client
        self.context = context
        self._begin_read()

        def client():
            self.module = comtypes.client.GetModule('UIAutomationCore.dll')
            value = comtypes.CoCreateInstance(self.module.CUIAutomation8._reg_clsid_,
                interface=self.module.IUIAutomation2, clsctx=comtypes.CLSCTX_INPROC_SERVER)
            value.AutoSetFocus = False
            if value.AutoSetFocus:
                raise Conflict('UIA automatic focus could not be disabled')
            return value

        self.client = self._observe_read('provider', client)

    def _begin_read(self):
        self.scope_complete = True
        self.sensitive_observed = False
        self.readback = {'status': 'complete', 'retries': 0, 'missing': 0}
        self._read_deadline = time.monotonic() + .4

    def _missing(self, stage):
        self.scope_complete = False
        self.readback.update(status='incomplete', stage=stage, missing=self.readback['missing'] + 1)

    def _check_window(self):
        # NativeWindow.check calls its scope guard before checking ownership.
        # Other hosts can supply independent checks, both of which must run.
        native = self.context.native
        if type(native) is not NativeWindow or native.check_run is not self.context.check:
            self.context.check()
        native.check()

    def _observe_read(self, stage, operation, *, checked=False):
        """Retry read-only provider calls inside the same checked window. Never retry input."""
        for attempt in range(2):
            if attempt or not checked:
                self._check_window()
            try:
                return operation()
            except Exception as error:
                code = getattr(error, 'hresult', None)
                if type(error).__name__ != 'COMError' or type(code) is not int:
                    raise
                self.readback.update(stage=stage, hresult=f'0x{(code & 0xffffffff):08X}')
                if attempt or self.readback['retries'] >= 2 or time.monotonic() >= self._read_deadline:
                    self._missing(stage)
                    return None
                self.readback['retries'] += 1
                time.sleep(.05)

    def _subtree(self, root):
        """Prefer a single native snapshot. Unsupported providers retain the verified walker."""
        self.readback.pop('cached_subtree', None)
        self.readback.pop('cached_tree_nodes', None)

        def check():
            self.context.check()
            self.context.native.check()

        try:
            tree = read_subtree(self.client, self.module, root, self._FRAME_PROPERTIES,
                                self._FRAME_PATTERNS, check)
        except Exception as error:
            if not _unsupported_cache(error):
                raise
            tree = None
        check()
        if not tree or len(tree) == 1:
            return None
        cached_root = tree[0].element
        if (cached_root.CachedNativeWindowHandle != self.context.binding.hwnd
                or cached_root.CachedProcessId != self.context.binding.pid):
            raise Conflict('Cached accessibility root belongs to another window')
        self.readback.update(batched_properties=True, cached_subtree=True)
        return tree

    def _refresh_element(self, element):
        """Re-query exactly this target and its current parents. Never re-enumerate siblings."""
        try:
            request = request_for(self.client, self.module, self._FRAME_PROPERTIES, self._FRAME_PATTERNS)
            parent_request = request_for(self.client, self.module, self._FRAME_PROPERTIES)
            updated = element.BuildUpdatedCache(request)
        except Exception as error:
            if not _unsupported_cache(error):
                raise
            return element, None
        if not updated or not self.client.CompareElements(updated, element):
            raise Conflict('Live accessibility target changed while rebinding')
        return updated, parent_request

    def _descendants(self, root):
        """Batch metadata for this observation only. Keep full elements for live dispatch checks."""
        condition = self.client.CreateTrueCondition()
        try:
            request = self.client.CreateCacheRequest()
            request.TreeScope = self.module.TreeScope_Element
            for name in self._FRAME_PROPERTIES:
                request.AddProperty(getattr(self.module, 'UIA_' + name + 'PropertyId'))
            for name in self._FRAME_PATTERNS:
                request.AddProperty(getattr(self.module, 'UIA_Is' + name + 'PatternAvailablePropertyId'))
            found = root.FindAllBuildCache(4, condition, request)
        except Exception as error:
            if not isinstance(error, OSError) and not _unsupported_cache(error):
                raise
        else:
            if found:
                self.readback['batched_properties'] = True
                return found
        # Older providers may expose only FindAll. Recheck the owned window before falling back.
        self.context.check()
        self.context.native.check()
        self.readback['batched_properties'] = False
        return root.FindAll(4, condition)

    def _pattern(self, element, name, *, cached=False):
        if cached and name in self._FRAME_PATTERNS:
            # A missing/unsupported cache entry is not evidence that a pattern is unavailable.
            flag = getattr(self.module, 'UIA_Is' + name + 'PatternAvailablePropertyId')
            if self._optional(lambda: element.GetCachedPropertyValue(flag)) is False:
                return None
            if self.readback.get('cached_subtree'):
                pattern = self._optional(lambda: element.GetCachedPattern(
                    getattr(self.module, 'UIA_' + name + 'PatternId')).QueryInterface(
                        getattr(self.module, 'IUIAutomation' + name + 'Pattern')))
                if pattern is not None:
                    return pattern
        try:
            return element.GetCurrentPattern(getattr(self.module, 'UIA_' + name + 'PatternId')).QueryInterface(
                getattr(self.module, 'IUIAutomation' + name + 'Pattern'))
        except Exception:
            return None
    @staticmethod
    def _optional(read,default=None):
        try:return read()
        except Exception:return default

    @staticmethod
    def _attrs(element, *, cached=False):
        def prop(name):
            if cached:
                try:
                    return getattr(element, 'Cached' + name)
                except Exception:
                    pass
            return getattr(element, 'Current' + name)

        rectangle = prop('BoundingRectangle')
        # Always check masking live, even when structural metadata was batched.
        password = element.CurrentIsPassword
        if password is None:
            raise ValueError('UIA sensitivity is unknown')
        role_id = int(prop('ControlType'))
        return {'runtime_id': _runtime_id(element), 'role_id': role_id,
                'role': ROLES.get(role_id, 'custom'),
                'name': str(prop('Name') or '')[:200],
                'automation_id': str(prop('AutomationId') or '')[:256],
                'class_name': str(prop('ClassName') or '')[:128],
                'framework': str(prop('FrameworkId') or '')[:80],
                'pid': int(prop('ProcessId')), 'hwnd': int(prop('NativeWindowHandle') or 0),
                'screen_rect': (int(rectangle.left), int(rectangle.top),
                                int(rectangle.right - rectangle.left), int(rectangle.bottom - rectangle.top)),
                'enabled': bool(prop('IsEnabled')), 'focused': bool(prop('HasKeyboardFocus')),
                'offscreen': bool(prop('IsOffscreen')),
                'keyboard_focusable': bool(prop('IsKeyboardFocusable')),
                'sensitive': bool(password)}

    def _selection(self, pattern, value, class_name):
        if pattern is None or value is None: return None
        try:
            selected = pattern.GetSelection()
            if selected.Length != 1: return None
            selection = selected.GetElement(0)
            prefixes = []
            for endpoint in (0, 1):
                prefix = pattern.DocumentRange.Clone()
                prefix.MoveEndpointByRange(1, selection, endpoint)
                text = _normal_text(prefix.GetText(2049), class_name, paragraph_end=False)
                # NativeEditContext may expose a final accessibility paragraph.
                if text is not None and text.endswith('\n') and value == text[:-1]: text = text[:-1]
                if text is None or len(text) > 2048 or not value.startswith(text): return None
                prefixes.append(len(text))
            return tuple(prefixes) if prefixes[0] <= prefixes[1] else None
        except Exception:
            return None

    @staticmethod
    def _grid_state(pattern, cached):
        if pattern is None:
            return None, None
        if cached:
            try:
                pos = int(pattern.CachedRow), int(pattern.CachedColumn)
                owner = _runtime_id(pattern.CachedContainingGrid)
                if owner and min(pos) >= 0:
                    return pos, owner
            except Exception:
                pass
        return (_UIAProvider._optional(lambda: (int(pattern.CurrentRow), int(pattern.CurrentColumn))),
                _UIAProvider._optional(lambda: _runtime_id(pattern.CurrentContainingGrid)))

    def snapshot(self, element=None):
        context = self.context
        full = element is None
        context.check(); context.native.check()
        if self.client is None:
            return []
        if not hasattr(self, 'readback'):
            self._begin_read()
        root = self._observe_read('root', lambda: self.client.ElementFromHandle(context.binding.hwnd))
        if not root:
            if self.scope_complete:
                self._missing('root')
            return []
        root_class = self._observe_read('root_class', lambda: str(root.CurrentClassName or '')[:128]) or ''
        tree = self._subtree(root) if full else None
        parent_request = None
        if tree:
            elements = [node.element for node in tree]
            tree_infos = [None] * len(tree)
            length = len(tree) - 1
        elif full:
            elements = [root]
            found = self._observe_read('descendants', lambda: self._descendants(root))
            length = self._observe_read('length', lambda: found.Length) if found else None
            if length is not None and length > 2200:
                raise Unsupported('Owned accessibility tree exceeds the observation bound')
            for index in range(length or 0):
                item = self._observe_read('item', lambda: found.GetElement(index))
                if item:
                    elements.append(item)
                elif self.scope_complete:
                    self._missing('item')
        else:
            # Refresh only this captured COM element. Its complete ancestry,
            # root binding, patterns and state still pass the checks below.
            updated, parent_request = self._refresh_element(element)
            elements = [updated]
        rows = []
        ancestry = _SnapshotAncestry(self, root, full=full, parent_request=parent_request)
        for index, element in enumerate(elements):
            self._check_window()
            try:
                cached = (tree is not None or parent_request is not None
                          or full and element is not root and self.readback.get('batched_properties') is True)
                info = self._observe_read('properties', lambda: self._attrs(element, cached=cached), checked=True)
                if info is None:
                    continue
                self.sensitive_observed |= info['sensitive']
                if info['hwnd']: context.native.check(info['hwnd'])
                if tree:
                    ancestors, sensitive_ancestor = control_ancestors(tree, tree_infos, index, info)
                else:
                    ancestors, sensitive_ancestor = ancestry.resolve(element, info)
                value_pattern = self._pattern(element, 'Value', cached=cached)
                text_pattern = self._pattern(element, 'Text', cached=cached)
                scroll_pattern = self._pattern(element, 'Scroll', cached=cached)
                selection_pattern = self._pattern(element, 'SelectionItem', cached=cached)
                invoke_pattern = self._pattern(element, 'Invoke', cached=cached)
                property_candidate = (info['role'] in {'custom', 'dataitem'} and bool(info['name'])
                                      and any(a['role'] == 'table' and a.get('hwnd') for a in ancestors))
                legacy_pattern = (self._pattern(element, 'LegacyIAccessible')
                                  if property_candidate or info['role']=='edit' and not info['hwnd'] else None)
                property_state = None
                if (property_candidate and legacy_pattern is not None
                        and self._optional(lambda: int(legacy_pattern.CurrentRole)) in {28, 29}):  # MSAA row or cell
                    property_state = self._optional(lambda: int(legacy_pattern.CurrentState))
                    if property_state is not None:
                        info['role'] = 'property'
                        info['sensitive'] |= bool(property_state & 0x20000000)  # STATE_SYSTEM_PROTECTED
                        info['offscreen'] |= bool(property_state & 0x18000)
                        info['enabled'] &= not bool(property_state & 1)
                        self.sensitive_observed |= info['sensitive']
                toggle_pattern = self._pattern(element, 'Toggle', cached=cached)
                expand_pattern = self._pattern(element, 'ExpandCollapse', cached=cached)
                if info.get('role_id') == 50015 and not info['sensitive'] and not sensitive_ancestor:
                    # UIA Slider. Keep this host-only number with the observation:
                    # querying a retained COM pattern later reads the *current* value.
                    range_pattern = self._pattern(element, 'RangeValue')
                    if range_pattern is not None:
                        number = self._optional(lambda: float(range_pattern.CurrentValue))
                        if number is not None and math.isfinite(number):
                            info['range_value'] = number
                grid_item = self._pattern(element, 'GridItem', cached=cached)
                grid_position, grid_id = self._grid_state(grid_item, tree is not None or parent_request is not None)
                value = None
                if not info['sensitive']:
                    if property_state is not None:
                        value = self._optional(lambda: _normal_text(legacy_pattern.CurrentValue, info['class_name']))
                    elif value_pattern is not None: value = self._optional(lambda:_normal_text(value_pattern.CurrentValue, info['class_name']))
                    elif text_pattern is not None:
                        value = self._optional(lambda:_normal_text(text_pattern.DocumentRange.GetText(2049), info['class_name']))
                    if value is not None and len(value) > 2048: value = None
                info.update(ancestors=ancestors, value=value, root_class=root_class, sensitive_ancestor=sensitive_ancestor,
                    grid_position=grid_position, grid_id=grid_id,
                    selection=self._selection(text_pattern, value, info['class_name'])
                        if info['role'] in {'edit','document'} else None,
                    selected=self._optional(lambda:bool(selection_pattern.CurrentIsSelected)) if selection_pattern is not None else None,
                    supports_selection=selection_pattern is not None,
                    supports_invoke=invoke_pattern is not None,
                    supports_legacy=legacy_pattern is not None,
                    toggle_state=self._optional(lambda:TOGGLE_STATES.get(toggle_pattern.CurrentToggleState))
                        if toggle_pattern is not None else None,
                    expand_state=self._optional(lambda:EXPAND_STATES.get(expand_pattern.CurrentExpandCollapseState))
                        if expand_pattern is not None else None,
                    read_only=(bool(property_state & 0x40) if property_state is not None else
                               self._optional(lambda:bool(value_pattern.CurrentIsReadOnly),True) if value_pattern is not None else None),
                    supports_value=(property_state is not None or value_pattern is not None) and value is not None,
                    scroll=self._optional(lambda:(float(scroll_pattern.CurrentHorizontalScrollPercent), float(scroll_pattern.CurrentVerticalScrollPercent)))
                        if scroll_pattern is not None else None,
                    scrollable=self._optional(lambda:(bool(scroll_pattern.CurrentHorizontallyScrollable), bool(scroll_pattern.CurrentVerticallyScrollable)),(False,False))
                        if scroll_pattern is not None else (False, False))
                if tree:
                    tree_infos[index] = info
                    # Raw-only layout nodes are needed for sensitivity, namespace and
                    # duplicate checks, but are not UIA control-view action targets.
                    if index and not tree[index].in_control_view:
                        rows.append({'info': info, 'raw_only': True})
                        continue
                rows.append({'info': info, 'element': element, 'value_pattern': value_pattern,
                             'text_pattern': text_pattern, 'scroll_pattern': scroll_pattern,
                             'selection_pattern': selection_pattern, 'invoke_pattern': invoke_pattern,
                             'legacy_pattern': legacy_pattern})
            except (Conflict, Denied):
                raise
            except Exception as error:
                # An unreadable element cannot prove a selector unique or absent.
                self._missing('element')
                if type(error).__name__ == 'COMError' and type(getattr(error, 'hresult', None)) is int:
                    self.readback['hresult'] = f'0x{(error.hresult & 0xffffffff):08X}'
                continue
        if full:
            self.readback.update(parent_queries=ancestry.queries, parent_hops_reused=ancestry.reused)
            if tree:
                self.readback['cached_tree_nodes'] = len(tree)
        if full and not length and self.scope_complete:
            extra = None
            if len(rows) == 1 and rows[0]['info']['role'] == 'menu':
                extra = self._menu_items(rows[0]['info'])
            if extra:
                rows.extend(extra)
            else:
                self._missing('empty_tree')
        context.check(); context.native.check()
        return rows

    def _menu_items(self, root):
        from flowcraft.computer.accessible_menu import command_items
        context = self.context
        if (root['hwnd'] != context.binding.hwnd or root['pid'] != context.binding.pid
                or root['sensitive'] or root['offscreen']):
            return None
        context.check(); context.native.check(root['hwnd'])
        items = command_items(root['hwnd'])
        context.check(); context.native.check(root['hwnd'])
        if not items:
            return None
        left, top, width, height = root['screen_rect']
        ancestor = {k: root[k] for k in ('runtime_id', 'name', 'class_name', 'role', 'hwnd', 'screen_rect', 'offscreen')}
        rows = []
        for name, rect, state in items:
            x, y, w, h = rect
            if not (w > 0 and h > 0 and left <= x and top <= y and x+w <= left+width and y+h <= top+height):
                return None
            info = {'role': 'menuitem', 'name': name, 'runtime_id': (), 'hwnd': 0, 'framework': 'MSAA',
                    'automation_id': '', 'class_name': '', 'pid': root['pid'], 'root_class': root['class_name'],
                    'enabled': root['enabled'] and not state & 1, 'focused': bool(state & 4),
                    'sensitive': False, 'offscreen': False, 'screen_rect': rect, 'ancestors': [ancestor]}
            rows.append({'info': info, 'menu_child': True})
        return rows

    def refresh(self, entry):
        if entry.get('menu_child'):
            # These command items have no independent HWND or UIA element.
            # Re-read this exact popup, requiring the same uniquely located command.
            original = entry['info']
            rows = [row for row in self.snapshot() if row.get('menu_child')
                    and all(row['info'][k] == original[k] for k in ('name', 'screen_rect'))]
            if len(rows) != 1 or not self.scope_complete:
                raise Conflict('The owned popup command changed')
            return rows[0]
        element = entry.get('element')
        if element is None: raise Conflict('Observed accessibility element is unavailable')
        rows = self.snapshot(element=element)
        if len(rows) != 1: raise Conflict('Observed accessibility element is no longer readable')
        return rows[0]

    def replace(self, entry, text):
        self.context.check(); self.context.native.check()
        if entry['info'].get('role') == 'property':
            pattern = entry.get('legacy_pattern')
            if pattern is None or pattern.CurrentRole not in {28, 29} or int(pattern.CurrentState) & 0x20018041:
                raise Conflict('The accessible property is no longer writable')
            pattern.SetValue(text)
            return
        if entry.get('value_pattern') is None: raise Unsupported('Observed control has no value interface')
        entry['value_pattern'].SetValue(text)

    def select(self, entry):
        self.context.check(); self.context.native.check()
        if entry.get('selection_pattern') is None: raise Unsupported('Observed control has no selection interface')
        entry['selection_pattern'].Select()

    def sole_list_selection(self, entry, container):
        self.context.check(); self.context.native.check()
        pattern = self._pattern(container['element'], 'Selection')
        item = entry.get('selection_pattern')
        if pattern is None or item is None:return False
        try:
            selection = pattern.GetCurrentSelection()
            return (selection.Length == 1
                    and self.client.CompareElements(item.CurrentSelectionContainer, container['element'])
                    and self.client.CompareElements(selection.GetElement(0), entry['element']))
        except Exception:
            return False

    def invoke(self, entry):
        self.context.check(); self.context.native.check()
        if entry.get('invoke_pattern') is None: raise Unsupported('Observed control has no invocation interface')
        entry['invoke_pattern'].Invoke()

    def expand_tree_item(self, entry):
        self.context.check(); self.context.native.check()
        pattern = self._pattern(entry['element'], 'ExpandCollapse')
        selection = entry.get('selection_pattern')
        if (selection is None or not selection.CurrentIsSelected or pattern is None
                or pattern.CurrentExpandCollapseState != 0):
            raise Conflict('The selected tree item no longer offers expansion')
        pattern.Expand()

    def collapse_tree_item(self, entry):
        self.context.check(); self.context.native.check()
        pattern = self._pattern(entry['element'], 'ExpandCollapse')
        selection = entry.get('selection_pattern')
        if (selection is None or not selection.CurrentIsSelected or pattern is None
                or pattern.CurrentExpandCollapseState != 1):
            raise Conflict('The selected tree item no longer offers collapse')
        pattern.Collapse()

    def focus_legacy(self, entry):
        self.context.check(); self.context.native.check()
        if entry.get('legacy_pattern') is None: raise Unsupported('Observed control has no legacy focus interface')
        entry['legacy_pattern'].Select(1)  # SELFLAG_TAKEFOCUS, inside the owned private scope.

    def close(self):
        # Drop interfaces on the GUI owner thread before its COM apartment ends.
        self.client = None
        self.context = None

    def scroll(self, entry, direction, amount):
        pattern = entry.get('scroll_pattern')
        if pattern is None: raise Unsupported('Observed control has no scrolling interface')
        horizontal = direction in {'left', 'right'}
        movement = 1 if direction in {'left', 'up'} else 4  # UIA SmallDecrement / SmallIncrement.
        for _ in range(amount):
            self.context.check(); self.context.native.check()
            pattern.Scroll(movement if horizontal else 2, 2 if horizontal else movement)


class GenericNativeBackend:
    def __init__(self, window_supplier, *, uia_factory=None):
        if not callable(window_supplier): raise TypeError('A trusted private-window supplier is required')
        self.supplier = window_supplier
        self.uia_factory = uia_factory or _UIAProvider
        self.token = object()
        self.closed = False
        self.cleanup = None
        self.last_context = None
        self._uia_provider = None
        self._uia_rows = []
        self._uia_scope = None

    def _context(self):
        if self.closed: raise Conflict('Native computer backend is closed')
        value = self.supplier()
        context = value if isinstance(value, NativeContext) else NativeContext(**value) if isinstance(value, Mapping) else None
        if (context is None or not isinstance(context.binding, WindowBinding) or not callable(context.check)
                or not isinstance(context.scope, str) or not 1 <= len(context.scope) <= 120
                or (context.click_verifier is not None and not callable(context.click_verifier))
                or (context.check_owner is not None and not callable(context.check_owner))
                or (context.screenshot_access is not None
                    and (not isinstance(context.screenshot_access,ScreenshotAccess) or context.local_visual_reader is not None))
                or type(context.drag_reorder) is not bool
                or context.native.binding != context.binding):
            raise Denied('The host did not supply a valid owned native context')
        context.check(); context.native.check()
        self.last_context = context
        return context

    def check(self):
        if self.closed: raise Conflict('Native computer backend is closed')
        if self.last_context is not None and self.last_context.check_owner is not None:
            self.last_context.check_owner()
        else:
            self._context()

    def can_reuse_frame(self, capture):
        """Check the active owned window without another full UIA enumeration."""
        private = self._private(capture)
        if (private.get('sensitive_observed') or private.get('private_shell_namespace')
                or private.get('screenshot_only') or private.get('local_visual_reader')):
            return False
        context = self._context()
        if asdict(context.binding) != capture.binding or context.scope != capture.scope:
            raise ObservationChanged('Window changed before the observed state could be reused')
        return tuple(context.native.geometry()) == capture.geometry and context.native.dpi() == capture.dpi

    @staticmethod
    def _family(info):
        classes = [info.get('class_name', ''), *(a.get('class_name', '') for a in info.get('ancestors', []))]
        joined = ' '.join(classes).lower()
        framework = info.get('framework', '').lower()
        if 'nativeeditcontext' in joined.replace('-', ''): return 'native_edit_context'
        if 'monaco' in joined or framework in {'chrome', 'chromium', 'electron'} or 'chrome_' in joined: return 'renderer'
        if framework == 'qt' or any(name.startswith('Qt') or name == 'QLineEdit' for name in classes): return 'qt'
        if info.get('class_name', '').lower() == 'edit' or info.get('class_name', '').lower().startswith('richedit'): return 'native_edit'
        return 'unknown'

    @staticmethod
    def _identity(context, info):
        runtime = tuple(info.get('runtime_id') or ())
        if not runtime and not info.get('automation_id') and not info.get('hwnd'):
            # Legacy MSAA items can lack all three native identity fields.
            # Use their observed name, geometry and owned ancestor chain;
            # duplicate identities are still rejected by the capture builder.
            role = info.get('role'); ancestors = info.get('ancestors', [])
            if role not in {'menuitem','list','listitem','combobox','property'} or not info.get('name'):return None
            if role == 'property' and not any(a.get('role') == 'table' and a.get('hwnd') for a in ancestors):
                return None
            if role != 'menuitem':
                rectangle = info.get('screen_rect')
                if (not ancestors or ancestors[-1].get('hwnd') != context.binding.hwnd
                        or not rectangle or rectangle[2] <= 0 or rectangle[3] <= 0):return None
            return digest({'window':asdict(context.binding),'role':role,'name':info['name'],
                'class':info.get('class_name'),'screen_rect':info.get('screen_rect'),
                'ancestors':[{k:a.get(k) for k in ('role','name','automation_id','runtime_id','class_name','hwnd','screen_rect')}
                             for a in ancestors]})
        ancestry = [{'role': a.get('role'), 'automation_id': a.get('automation_id'), 'runtime_id': a.get('runtime_id')}
                    for a in info.get('ancestors', [])] if not runtime else []
        return digest({'window': asdict(context.binding), 'runtime_id': runtime, 'role': info.get('role'),
                       'class': info.get('class_name'), 'framework': info.get('framework'),
                       'automation_id': info.get('automation_id'), 'ancestry': ancestry,
                       'native_handle': info.get('hwnd') if not runtime else None})

    @staticmethod
    def _bounds(info, geometry):
        left, top, right, bottom = geometry
        classes = ' '.join([info.get('class_name', ''), *(a.get('class_name', '') for a in info.get('ancestors', []))]).lower()
        virtual_editor = info.get('role') in {'edit', 'document'} and (
            'nativeeditcontext' in classes.replace('-', '') or 'monaco' in classes)
        visible_menu=False
        if info.get('role')=='menuitem' and info.get('screen_rect'):
            cx,cy,cw,ch=info['screen_rect']
            for ancestor in info.get('ancestors',[]):
                rect=ancestor.get('screen_rect')
                if ancestor.get('role')=='menu' and ancestor.get('offscreen') is False and rect:
                    ax,ay,aw,ah=rect
                    if cw>0 and ch>0 and aw>0 and ah>0 and ax<=cx and ay<=cy and cx+cw<=ax+aw and cy+ch<=ay+ah:
                        visible_menu=True;break
        # Chromium/MSAA may mark rendered popup descendants offscreen even
        # while their owning menu is visible. Only accept a fully contained
        # row of that same owned visible menu, not arbitrary hidden widgets.
        if info.get('offscreen') and not virtual_editor and not visible_menu:return None
        candidates = [info.get('screen_rect')]
        if virtual_editor: candidates.extend(a.get('screen_rect') for a in info.get('ancestors', []))
        for rectangle in candidates:
            if not isinstance(rectangle, (list, tuple)) or len(rectangle) != 4: continue
            if any(type(value) not in {int, float} or not math.isfinite(value) for value in rectangle): continue
            x, y, width, height = rectangle
            if width <= 0 or height <= 0: continue
            x0, y0 = max(left, math.floor(x)), max(top, math.floor(y))
            x1, y1 = min(right, math.ceil(x + width)), min(bottom, math.ceil(y + height))
            if x1 > x0 and y1 > y0: return (x0 - left, y0 - top, x1 - x0, y1 - y0)
        return None

    def _container(self, context, info, geometry):
        roles = ITEM_CONTAINERS.get(info.get('role'), ())
        if not roles:return None, None
        ancestors = info.get('ancestors', [])
        for index, ancestor in enumerate(ancestors):
            if ancestor.get('role') in roles:
                container = {**ancestor, 'ancestors': ancestors[index + 1:]}
                identity = self._identity(context, container)
                if identity is not None and self._bounds(container, geometry) is not None:
                    return 'c_' + identity[:40], container
                break
        return None, None

    def _frame_provider(self, context):
        """Keep one UIA client for the owned window. No elements survive a new frame."""
        scope = (context.scope, context.binding)
        provider = self._uia_provider
        if (provider is not None and self._uia_scope == scope
                and provider.client is not None and provider.scope_complete):
            self._release_rows()
            provider.context = context
            provider._begin_read()
            provider.readback['client_reused'] = True
            return provider
        self._release_uia()
        provider = self.uia_factory(context)
        if isinstance(provider, _UIAProvider):
            self._uia_provider = provider
            self._uia_scope = scope
        return provider

    def _read(self, context, *, provider=None, rows=None):
        geometry = tuple(context.native.geometry())
        if len(geometry) != 4 or geometry[2] <= geometry[0] or geometry[3] <= geometry[1]:
            raise Conflict('Native window geometry is invalid')
        full = rows is None
        if full:
            provider = self._frame_provider(context)
            try:
                rows = provider.snapshot()
            except Exception:
                self._release_uia()
                raise
        entries = {}; controls = []; root_info = {}; drag_geometry = {}
        list_contents = {}; focus = {}; listview = {}
        state_target_counts = Counter()
        for row in rows:
            info = copy.deepcopy(row['info'])
            if info.get('hwnd') == context.binding.hwnd and not info.get('ancestors'): root_info = info
            identity = self._identity(context, info); bounds = self._bounds(info, geometry)
            container_id, container = self._container(context, info, geometry)
            role = info.get('role')
            if full and role in {'button', 'checkbox', 'treeitem'}:
                # Disabled, raw and offscreen duplicates also make a local proposal ambiguous.
                state_target_counts[role, info.get('name', '')] += 1
            if full and role == 'listitem' and container_id is not None:
                list_contents.setdefault(container_id, Counter())[info.get('name', '')] += 1
            if row.get('raw_only') or identity is None or bounds is None: continue
            id = 'c_' + identity[:40]
            if id in entries: raise Conflict('Owned accessibility identities are ambiguous')
            if full and role == 'list':list_contents.setdefault(id, Counter())
            family = self._family(info)
            value = _normal_text(info.get('value'), info.get('class_name', '')) if not info.get('_normalized') else info.get('value')
            # The default provider normalizes before deriving caret offsets.
            if isinstance(provider, _UIAProvider): value = info.get('value')
            selection = info.get('selection')
            if (not isinstance(selection, (list, tuple)) or len(selection) != 2 or value is None
                    or any(type(i) is not int for i in selection) or not 0 <= selection[0] <= selection[1] <= len(value)):
                selection = None
            else: selection = tuple(selection)
            toggle_state = info.get('toggle_state')
            expand_state = info.get('expand_state')
            if toggle_state not in TOGGLE_STATES.values(): toggle_state = None
            if expand_state not in EXPAND_STATES.values(): expand_state = None
            info.update(toggle_state=toggle_state, expand_state=expand_state)
            info.update(value=value, selection=selection, bounds=bounds, family=family)
            sensitive = bool(info.get('sensitive'))
            grid_position = info.get('grid_position')
            grid_id = digest((context.scope,info['grid_id'])) if info.get('grid_id') else None
            capabilities = []
            edit_state = None
            text_selection = None
            if role in {'list', 'listitem'}:
                hwnd = info.get('hwnd')
                parent_hwnd = container.get('hwnd') if container else None
                anchor = hwnd or parent_hwnd
                if anchor and anchor not in focus and len(focus) < LIST_FOCUS_READ_LIMIT:
                    focus[anchor] = _focus_at(context, anchor)
                receiver = focus.get(anchor)
                info['list_focus'] = ('unavailable' if receiver is None else 'none' if not receiver
                    else 'list' if receiver == parent_hwnd or role == 'list' and receiver == hwnd
                    else 'row' if receiver == hwnd else 'other')
                if role == 'list':info['focused'] = bool(hwnd and receiver == hwnd)
                else:info['focused'] = info['list_focus'] == 'row' or (info['list_focus'] == 'list' and info.get('focused'))
            if not sensitive and info.get('enabled', True):
                if info.get('role') in CLICK_ROLES: capabilities.append('click')
                if role != 'list' and (info.get('keyboard_focusable') or info.get('focused')): capabilities.append('press_key')
                if role == 'listitem' and container is not None and info.get('selected') is True and info.get('name'):
                    if parent_hwnd and parent_hwnd not in listview and len(listview) < LIST_FOCUS_READ_LIMIT:
                        listview[parent_hwnd] = _standard_listview(context, parent_hwnd)
                    if info['list_focus'] == 'row' or listview.get(parent_hwnd):capabilities.append('open')
                if (info.get('role') in {'edit', 'document'} and value is not None and selection is not None
                        and info.get('read_only') is not True
                        and family in {'qt', 'native_edit', 'native_edit_context'}): capabilities.append('type_text.insert')
                if (info.get('role') in {'edit','document','property'} and info.get('supports_value') and not info.get('read_only') and value is not None
                        and family not in {'renderer', 'native_edit_context'} and info.get('pid') == context.binding.pid):
                    capabilities.append('type_text.replace')
                if info.get('scroll') is not None and any(info.get('scrollable', ())): capabilities.append('scroll')
                if (container_id is not None and not info.get('sensitive_ancestor')
                        and info.get('supports_selection') and type(info.get('selected')) is bool
                        and info.get('pid') == context.binding.pid and (info.get('runtime_id') or info.get('hwnd'))
                        and callable(getattr(provider, 'select', None))):
                    capabilities.append('select_item')
                if (info.get('role') == 'edit' and info.get('hwnd')
                        and info.get('pid') == context.binding.pid and not info.get('read_only')
                        and info.get('class_name', '').lower() == 'edit'
                        and callable(read_edit := getattr(context.native, 'edit_state', None))):
                    try:
                        # UIA focus can be false for the inactive input Desktop.
                        # Read this owned target thread's focus directly.
                        if context.native.focused(info['hwnd']):
                            edit_state = read_edit(info['hwnd'])
                            info['focused'] = True
                    except (OSError, TimeoutError):
                        # Existing interactions still work when this optional readback is unavailable.
                        pass
                    if edit_state is not None:
                        if edit_state.length and edit_state.selection != (0, edit_state.length):
                            capabilities.append('key_combo.select_all')
                        if edit_state.can_undo:
                            capabilities.append('key_combo.undo')
                        if (value == edit_state.value and value and not info.get('sensitive_ancestor')
                                and callable(getattr(context.native, 'edit_select_range', None))):
                            text_selection = _edit_selection(edit_state)
                            if text_selection is not None:
                                capabilities.append('select_text')
                group = _reorder_group(info) if context.drag_reorder and info.get('name') else None
                if group is not None:
                    hwnd = group[0]
                    if hwnd not in drag_geometry and len(drag_geometry) < 16:
                        drag_geometry[hwnd] = context.native.drag_geometry(hwnd)
                    if hwnd in drag_geometry:
                        info['drag_geometry'] = drag_geometry[hwnd]
                        capabilities.append('drag')
            caret_at_line_end = None
            if 'type_text.insert' in capabilities and info.get('focused') and '\n' not in value and '\r' not in value:
                caret_at_line_end = selection == (len(value), len(value))
            intents = []
            if 'click' in capabilities:
                if role in {'dataitem','tabitem','listitem','treeitem'} and info.get('supports_selection'):
                    if info.get('selected') is not True:
                        intents.append('select')
                elif role in {'button','menuitem'} and info.get('supports_invoke') and not (info.get('root_class') or '').startswith('bosa_sdm_'):
                    intents.append('invoke')
            if (role == 'treeitem' and info.get('selected') is True and info.get('enabled', True)
                    and not sensitive and info.get('runtime_id') and info.get('pid') == context.binding.pid):
                if expand_state == 'collapsed' and callable(getattr(provider, 'expand_tree_item', None)):
                    intents.append('expand')
                elif expand_state == 'expanded' and callable(getattr(provider, 'collapse_tree_item', None)):
                    intents.append('collapse')
                if intents and 'press_key' not in capabilities:
                    capabilities.append('press_key')
            if 'type_text.replace' in capabilities:
                intents.append('replace_value')
            if 'open' in capabilities:
                intents.append('open')
            conditions = {'identity': identity, 'role': info.get('role'), 'class': info.get('class_name'),
                'name': info.get('name'), 'automation_id': info.get('automation_id'), 'bounds': bounds,
                'ancestors': [{key: ancestor.get(key) for key in ('role', 'name', 'class_name', 'automation_id', 'runtime_id')}
                              for ancestor in info.get('ancestors', [])],
                'enabled': bool(info.get('enabled', True)), 'focused': bool(info.get('focused')),
                'value': value, 'selection': selection, 'selected': info.get('selected'), 'scroll': info.get('scroll'),
                'toggle_state': toggle_state, 'expand_state': expand_state,
                'grid_position':grid_position,'grid_id':grid_id,'sensitive': sensitive, 'capabilities': capabilities,
                'container_id': container_id}
            if edit_state is not None:
                conditions['edit_state'] = (edit_state.value, edit_state.length, edit_state.selection, edit_state.can_undo)
            if 'drag_geometry' in info:
                conditions['drag_geometry'] = info['drag_geometry']
            signature = digest(conditions)
            control = Control(id, info.get('role', 'custom'), str(info.get('name', ''))[:200], bounds,
                bool(info.get('enabled', True)), bool(info.get('focused')), value if not sensitive else None,
                info.get('selected'), tuple(capabilities), signature, sensitive, toggle_state, expand_state,
                info.get('automation_id') or None, grid_position, grid_id,
                caret_at_line_end=caret_at_line_end, container_id=container_id, intents=tuple(intents),
                text_selection=text_selection)
            entries[id] = {**row, 'info': info, 'control': control, 'edit_state': edit_state}
            if full and role == 'button' and 'invoke' in intents and info.get('runtime_id'):
                # Private proof for a *new* proposal after layout movement. The
                # original signature (including position) still gates dispatch.
                entries[id]['button_identity'] = digest({**conditions, 'bounds': None,
                                                         'pid': info.get('pid'), 'hwnd': info.get('hwnd')})
            # Clear these shared dictionaries in-place at close, including
            # target refreshes still referenced by a prepared action/traceback.
            if isinstance(provider, _UIAProvider):
                self._uia_rows.extend((row, entries[id]))
            controls.append(control)
        # Prioritize the current interaction surface over static text/decoration.
        # Opaque identities/signatures do not depend on sibling order or metrics.
        menus = {'menuitem', 'menu', 'menubar'}
        containers = {c.container_id for c in controls if c.container_id is not None}
        controls.sort(key=lambda c: (not c.focused, c.selected is not True, c.id not in containers,
                                     c.role not in {'edit', 'document'}, c.role not in menus, not bool(c.capabilities),
                                     c.bounds[1] if c.role in menus else 0,
                                     c.bounds[0] if c.role in menus else 0, c.id))
        truncated = max(0, len(controls) - 512)
        controls = controls[:512]
        if full:
            retained = {c.id for c in controls}
            controls = [c for c in controls if c.container_id is None or c.container_id in retained]
            # Windows' native file dialogs can display account and shell namespace
            # entries despite a private USERPROFILE. Classify by structural facts;
            # the names, paths and values are never part of this indicator.
            ids = {row['info'].get('automation_id') for row in rows}
            classes = {(row['info'].get('class_name') or '').casefold() for row in rows}
            namespace = (bool(classes & {'namespacetreecontrol', 'shell namespace tree control'})
                         or root_info.get('class_name') == '#32770'
                         and ({'FileNameControlHost', 'FileTypeControlHost'} <= ids
                              or bool(classes & {'shelldll_defview', 'explorerbrowsercontrol'})))
            root_info = {**root_info, 'list_contents': list_contents, 'state_target_counts': state_target_counts,
                         'private_shell_namespace': namespace}
        entries = {control.id: entries[control.id] for control in controls}
        if truncated: root_info = {**root_info, 'controls_truncated': truncated}
        context.check(); context.native.check()
        if tuple(context.native.geometry()) != geometry: raise Conflict('Native geometry changed during observation')
        return geometry, provider, entries, tuple(controls), root_info

    def capture(self):
        # A native file picker can disable its owner while the shell builds the
        # dialog. Only the read-only selection loop uses this allowance.
        deadline = time.monotonic() + 4
        context = self._capture_context(deadline)
        try:
            return self._capture(context)
        except (Denied, Conflict):
            # A modal can appear after the host selected its previous root.
            # Retry observation once only after the trusted host changes scope;
            # never repeat the input or hide a rejection within the same root.
            following = self._capture_context(deadline)
            if (following.scope == context.scope or following.binding.hwnd == context.binding.hwnd
                    or any(getattr(following.binding, key) != getattr(context.binding, key)
                           for key in ('pid', 'created', 'desktop'))):
                raise
            return self._capture(following)

    @failure_point('window_selection')
    def _capture_context(self, deadline):
        while True:
            try:
                return self._context()
            except OwnedWindowTransition:
                if time.monotonic() >= deadline: raise
                time.sleep(.02)

    def _capture(self, context):
        before = tuple(context.native.geometry())
        dpi = context.native.dpi()
        started = time.monotonic()
        attempts = []
        for sample in range(2):
            if sample:
                time.sleep(.12)
            for method in ('printwindow_full', 'printwindow', 'wm_print', 'wm_print_dpi'):
                if method == 'wm_print_dpi' and not any(reason == 'surface_partially_drawn' for _, reason in attempts):
                    continue
                try:
                    return self._capture_render(context, before, dpi, method)
                except WindowRenderUnavailable as error:
                    attempts.append((method, error.reason))
                    if error.reason == 'renderer_timeout':
                        raise WindowRenderUnavailable(method, 'no_usable_render', attempts) from error
            if time.monotonic() - started >= .8:
                break
        raise WindowRenderUnavailable(attempts[-1][0], 'no_usable_render', attempts)

    @failure_point('window_render')
    def _capture_render(self, context, before, dpi, method):
        # Each render gets the latest control tree on the same verified surface.
        context.check(); context.native.check()
        reader = context.local_visual_reader
        access = context.screenshot_access
        is_shell = getattr(context.native, 'private_shell_namespace', lambda: False)
        shell = is_shell()
        screenshot_only = access is not None and not shell
        if reader is None and not screenshot_only:
            geometry, provider, entries, controls, root_info = self._read(context)
        else:
            self._release_uia()
            geometry, provider, entries, controls, root_info = before, None, {}, (), {}
        if geometry != before or context.native.dpi() != dpi:
            raise Conflict('Native geometry changed while waiting for window pixels')
        read_menu = getattr(context.native, 'file_open_menu', None)
        menu = read_menu() if (reader is None and not shell and not root_info.get('private_shell_namespace')
                               and callable(read_menu)) else None
        image = context.native.pixels(method)
        context.check(); context.native.check()
        if (geometry != before or tuple(context.native.geometry()) != geometry or context.native.dpi() != dpi
                or image.size != (geometry[2] - geometry[0], geometry[3] - geometry[1])):
            raise Conflict('Native pixels and control geometry differ')
        output = io.BytesIO(); image.save(output, format='PNG')
        png = output.getvalue()
        if access is not None and shell != is_shell():
            raise Conflict('The local file-dialog boundary changed during capture')
        # Some native pickers use only the application's name in the title bar.
        named_dialog = getattr(context.native, 'application_named_dialog', None)
        application_caption = bool(shell and root_info.get('class_name') == '#32770'
                                   and root_info.get('hwnd') == context.binding.hwnd and callable(named_dialog)
                                   and named_dialog(root_info.get('name')))
        if reader is not None:
            controls = reader.controls(png, context.scope, context.check)
            context.check(); context.native.check()
            if tuple(context.native.geometry()) != before or context.native.dpi() != dpi:
                raise Conflict('Local visual observation changed geometry')
        file_open_target = None
        if menu is not None:
            if (read_menu() != menu or tuple(context.native.geometry()) != geometry
                    or context.native.dpi() != dpi):
                raise Conflict('Native file menu changed while observing the window')
            x, y, width, height = menu.bounds
            bounds = (x - geometry[0], y - geometry[1], width, height)
            if (bounds[0] >= 0 and bounds[1] >= 0 and width > 0 and height > 0
                    and bounds[0] + width <= image.width and bounds[1] + height <= image.height
                    and not getattr(provider, 'sensitive_observed', False) and len(controls) < 512):
                # Bounds locate the File menu in the frame. Only the explicit open
                # operation can address this semantic target (no pixel hit route).
                identity = 'file_open_' + digest((context.scope, context.binding.hwnd))[:32]
                file_open_target = Control(identity, 'menuitem', 'File > ' + menu.label, bounds,
                    capabilities=('open',), intents=('open',), signature=digest(asdict(menu)))
                controls = (*controls, file_open_target)
        return Capture(png, image.width, image.height, context.scope, asdict(context.binding), controls,
            geometry, {'backend_token': self.token, 'context': context, 'provider': provider, 'entries': entries,
                       'root_info': root_info, 'host_metadata': context.metadata,
                       'private_shell_namespace': bool(root_info.get('private_shell_namespace')) or shell,
                       'application_caption_verified': application_caption,
                       'scope_complete': reader is None and not screenshot_only and getattr(provider, 'scope_complete', True),
                       'screenshot_only': screenshot_only, 'screenshot_access': access,
                       'local_visual_reader': reader,
                       'file_open_menu': menu if file_open_target is not None else None,
                       'file_open_target': file_open_target,
                       'uia_readback': dict(getattr(provider, 'readback', {})),
                       'sensitive_observed': getattr(provider, 'sensitive_observed', False)}, dpi=dpi,
            render_method=method)

    def _private(self, capture):
        value = capture.private
        if not isinstance(value, dict) or value.get('backend_token') is not self.token:
            raise Denied('Only this backend\'s current captures can select controls')
        return value

    def resolve_info(self, capture, control_id):
        entry = self._private(capture)['entries'].get(control_id)
        if entry is None: raise Denied('Control is not in this owned capture')
        return copy.deepcopy(entry['info'])

    def _live(self, capture, control, *, preparing=False):
        context = self._context()
        if asdict(context.binding) != capture.binding or context.scope != capture.scope:
            raise Conflict('Owned native scope changed before the action')
        changed = ObservationChanged if preparing else Conflict
        if context.native.dpi() != capture.dpi:
            raise changed('Owned window scale changed before the action')
        private = self._private(capture)
        original = private['entries'].get(control.id)
        if original is None: raise Denied('Control is not in this owned capture')
        provider = private['provider']
        if isinstance(provider, _UIAProvider):
            # The supplier just revalidated the same binding/scope. Reuse the
            # observed element and UIA client with that current host context;
            # there is no FindAll or sibling traversal on this action path.
            provider.context = context
            refreshed = provider.refresh(original)
            geometry, provider, entries, *_ = self._read(context, provider=provider, rows=[refreshed])
        else:
            # Trusted injected providers retain their previous test/adapter
            # contract; they need not implement single-element refresh.
            geometry, provider, entries, *_ = self._read(context)
        entry = entries.get(control.id)
        if geometry != capture.geometry or entry is None or entry['control'].signature != control.signature:
            raise changed('Observed control preconditions changed before the action')
        return context, provider, entry

    def unchanged_wait_target(self, capture, target):
        """A negative polling hint only. Never a frame, input precondition or success."""
        private = self._private(capture)
        provider = private.get('provider')
        row = private['entries'].get(target.id)
        if (provider is None or provider is not self._uia_provider or not provider.scope_complete
                or not scope_complete(capture) or private.get('private_shell_namespace')
                or private.get('sensitive_observed') or provider.sensitive_observed
                or target.sensitive or not target.signature or not row or row.get('element') is None
                or not row['info'].get('runtime_id') or row['info'].get('sensitive_ancestor')):
            return False
        start = len(self._uia_rows)
        try:
            _, _, current = self._live(capture, target, preparing=True)
            return (provider.scope_complete and not provider.sensitive_observed
                    and not current['info'].get('sensitive_ancestor') and current['control'] == target)
        except (Conflict, Unsupported):
            # A vanished element or a popup needs a complete fresh observation.
            return False
        finally:
            self._release_rows(start)

    def _after(self, before, after):
        self._private(after)
        owner = ('pid', 'created', 'desktop')
        # A host supplier may select a newly opened/closed owned dialog. That
        # changes scope/HWND, while the process and private Desktop stay bound.
        return all(after.binding.get(key) == before.binding.get(key) for key in owner)

    def _prepare_file_open(self, action, capture, private):
        target, menu = private['file_open_target'], private['file_open_menu']
        if action.action != 'open' or menu is None:
            raise Unsupported('The file menu target offers only the observed open action')

        def rebind():
            context = self._context()
            if (asdict(context.binding) != capture.binding or context.scope != capture.scope
                    or context.screenshot_access is not private.get('screenshot_access')
                    or tuple(context.native.geometry()) != capture.geometry or context.native.dpi() != capture.dpi
                    or context.native.file_open_menu() != menu):
                raise ObservationChanged('Observed file menu changed before dispatch')
            return context

        rebind()  # Preparation and approval never send input.

        def perform():
            context = rebind()
            context.native.post_file_open_menu(menu)

        def verify(after):
            if (not self._after(capture, after) or after.scope == capture.scope
                    or after.binding['hwnd'] == capture.binding['hwnd']
                    or after.private.get('screenshot_access') is not private.get('screenshot_access')
                    or not open_dialog_controls(after)):
                return False
            context = self._context()
            if (asdict(context.binding) == after.binding and context.scope == after.scope
                    and capture.binding['hwnd'] in context.native.popup_owners()):
                return VerificationEvidence.OPEN_DIALOG
            return False

        return PreparedAction('native_file_open_menu', 'unknown', target, perform, verify,
            {'driver': 'owned_native', 'method': 'native_file_open', 'target_id': target.id,
             'menu_digest': target.signature})

    @staticmethod
    def _image_point(control, point):
        x, y, width, height = control.bounds
        location = point or (x + width // 2, y + height // 2)
        if not x <= location[0] < x + width or not y <= location[1] < y + height:
            raise Denied('Point is outside its observed control')
        return location

    @classmethod
    def _target_point(cls, context, control, point=None):
        location = cls._image_point(control, point)
        hwnd, client = context.native.hit(*location)
        context.native.check(hwnd)
        return hwnd, client

    @classmethod
    def _pointer_route(cls, context, control, point):
        hwnd, client = cls._target_point(context, control, point)
        return hwnd, client, context.native.dpi(hwnd)

    @staticmethod
    def _post_click(context, hwnd, point):
        x, y = point
        if not 0 <= x <= 32767 or not 0 <= y <= 32767: raise Denied('Client point exceeds the message bound')
        packed = x | y << 16
        for message, flags in ((0x200, 0), (0x201, 1), (0x202, 0)):
            context.check(); context.native.check(hwnd)
            if not context.native.user.PostMessageW(hwnd, message, flags, packed):
                raise Conflict('Owned mouse message could not be queued')

    def _reorder_items(self, capture, group):
        private = self._private(capture)
        if not private['scope_complete'] or private['root_info'].get('controls_truncated'):
            return None
        rows = [(entry['info'].get('name'), entry['control'])
                for entry in private['entries'].values() if _reorder_group(entry['info']) == group]
        if (len(rows) < 2 or any(not name or 'drag' not in control.capabilities for name, control in rows)
                or len({name for name, _ in rows}) != len(rows)):
            return None
        for axis in (1, 0):
            cross = 1 - axis
            ordered = sorted(rows, key=lambda row: row[1].bounds[axis])
            boxes = [control.bounds for _, control in ordered]
            if (max(box[cross] for box in boxes) < min(box[cross] + box[cross + 2] for box in boxes)
                    and all(a[axis] + a[axis + 2] <= b[axis] for a, b in zip(boxes, boxes[1:]))):
                return axis, tuple(name for name, _ in ordered)
        return None

    def _prepare_drag(self, action, capture, entry, prepared_context):
        original = self._private(capture)['entries'].get(action.destination)
        if original is None: raise Denied('Drag destination is absent from the observation')
        target, destination = entry['control'], original['control']
        if not destination.enabled or destination.sensitive: raise Denied('Drag destination is disabled or sensitive')
        group = _reorder_group(entry['info'])
        if (not prepared_context.drag_reorder or group is None or group != _reorder_group(original['info'])
                or any('drag' not in control.capabilities for control in (target, destination))):
            raise Unsupported('Drag requires two items in the same verified native reorder surface')
        order = self._reorder_items(capture, group)
        if order is None: raise Unsupported('Drag requires observable, uniquely named items in a linear order')
        axis, names = order
        source_name, destination_name = entry['info']['name'], original['info']['name']
        expected = list(names)
        expected.remove(source_name)
        expected.insert(names.index(destination_name), source_name)
        expected = axis, tuple(expected)
        hwnd = group[0]
        stamp = entry['info']['drag_geometry']
        if stamp != original['info']['drag_geometry'] or stamp[0] != capture.geometry:
            raise Conflict('Drag frame and pointer geometry differ')
        start = self._image_point(target, (action.x, action.y) if action.x is not None else None)
        end = self._image_point(destination, (action.to_x, action.to_y) if action.to_x is not None else None)
        steps = min(12, max(2, math.ceil(math.dist(start, end) / 32)))
        points = [tuple(round(a + (b - a) * i / steps) for a,b in zip(start,end)) for i in range(steps + 1)]

        def route_point(context, point):
            context.check()
            actual, _ = context.native.hit(*point)
            if actual != hwnd or context.native.drag_geometry(hwnd) != stamp:
                raise Conflict('Owned drag route or DPI changed')
            _, _, _, _, (left, top, right, bottom), _, _ = stamp
            x, y = context.native.drag_client_point(hwnd, point, stamp)
            if not (left <= x < right and top <= y < bottom and 0 <= x <= 32767 and 0 <= y <= 32767):
                raise Denied('Drag point is outside the owned client area')
            return x | (y << 16)

        def preflight():
            _, _, source = self._live(capture, target)
            context, _, drop = self._live(capture, destination)
            if any(_reorder_group(item['info']) != group for item in (source, drop)):
                raise Conflict('A drag endpoint no longer belongs to the observed reorder surface')
            if context.native.pointer_capture(hwnd):
                raise Conflict('Owned drag surface already has a pointer capture')
            return context, [route_point(context, point) for point in points]

        _, coordinates = preflight()
        def perform():
            context, current = preflight()
            if current != coordinates: raise Conflict('Owned drag client coordinates changed')
            moves = [(0x200, 1, i) for i in range(1, len(points))]
            sequence = [(0x201, 1, 0), *moves, (0x202, 0, len(points) - 1)]
            for message, flags, index in sequence:
                if route_point(context, points[index]) != coordinates[index]:
                    raise Conflict('Owned drag position changed before the next message')
                if context.native.pointer_capture(hwnd) not in (0, hwnd):
                    raise Conflict('Pointer capture changed during the owned drag')
                context.check()
                context.native.send(hwnd, message, flags, coordinates[index])
            if context.native.pointer_capture(hwnd):
                raise Conflict('Owned pointer release could not be confirmed')

        def verify(after):
            if not self._after(capture, after) or after.scope != capture.scope or after.binding != capture.binding:
                return False
            if after.geometry != capture.geometry or self._reorder_items(after, group) != expected:
                return False
            following = self._private(after)['context']
            if following.native.drag_geometry(hwnd) == stamp and following.native.pointer_capture(hwnd) == 0:
                return VerificationEvidence.DRAG_REORDERED
            return False

        def readback_on_failure():
            return ('pointer_capture_present' if prepared_context.native.pointer_capture(hwnd)
                    else 'no_pointer_capture_observed')

        return PreparedAction('native_window_drag', 'interaction', target, perform, verify,
            {'driver': 'owned_native', 'method': 'bounded mouse messages', 'target_id': target.id,
             'destination_id': destination.id, 'geometry_digest': digest(stamp), 'source_point': start,
             'destination_point': end, 'order_digest': digest(order)},
            destination=destination, readback_on_failure=readback_on_failure)

    def _list_address(self, capture, container):
        entries = self._private(capture)['entries']
        lists = [entry for entry in entries.values() if entry['control'].role == 'list'
                 and not any(item['role'] == 'combobox' for item in entry['info'].get('ancestors', []))]

        def ancestors(entry):
            return [tuple(item['runtime_id']) for item in entry['info'].get('ancestors', []) if item.get('runtime_id')]

        addresses = []
        for entry in entries.values():
            control = entry['control']
            if (control.role not in {'edit', 'combobox'} or control.sensitive
                    or any(item['role'] in {'listitem', 'list'} for item in entry['info'].get('ancestors', []))):
                continue
            location = _location_parts(control.value)
            if location is None:continue
            parent_ids = set(ancestors(entry))
            owners = [(sum(parent in parent_ids for parent in ancestors(candidate)), candidate['control'])
                      for candidate in lists]
            if not owners:continue
            depth = max(rank for rank, _ in owners)
            if [control for rank, control in owners if rank == depth] == [container]:
                addresses.append((control, location))
        if len(addresses) == 1:return addresses[0]
        # An editable combo can expose the same address through both itself and its child Edit.
        edits = [(control, location) for control, location in addresses if control.role == 'edit']
        if len(edits) == 1 and len({location for _, location in addresses}) == 1:return edits[0]
        return None

    def _list_open_point(self, capture, entry):
        row = entry['control']
        identity = tuple(entry['info'].get('runtime_id') or ())
        x, y, width, height = row.bounds
        for candidate in self._private(capture)['entries'].values():
            cell = candidate['control']
            ancestors = candidate['info'].get('ancestors', [])
            if (identity and ancestors and tuple(ancestors[0].get('runtime_id') or ()) == identity
                    and cell.grid_position is not None and cell.grid_position[1] == 0
                    and (cell.label == row.label or cell.value == row.label)):
                cx, cy, cw, ch = cell.bounds
                point = (cx + cw // 2, cy + ch // 2)
                if x <= point[0] < x + width and y <= point[1] < y + height:return point
        return x + min(12, width // 2), y + height // 2

    def _prepare_list_open(self, capture, entry, *, enter_only):
        target = entry['control']
        private = self._private(capture)
        parent = private['entries'].get(target.container_id)
        if (target.role != 'listitem' or parent is None or parent['control'].role != 'list'
                or not parent['control'].enabled or parent['control'].sensitive):
            raise Unsupported('List navigation requires a row in an observed owned list')
        container = parent['control']
        if target.selected is not True:
            raise Unsupported('List navigation requires the target row to be selected')
        address_info = self._list_address(capture, container)
        contents = private['root_info']['list_contents'].get(container.id)
        label = target.label
        if (address_info is None or not private['scope_complete'] or contents is None or contents[label] != 1
                or not 0 < len(label) < 200 or label in {'.', '..'}
                or any(character in '\\/:*?"<>|' or ord(character) < 32 for character in label)):
            raise Unsupported('List navigation needs a unique row and an independently readable location')
        address, previous_location = address_info
        expected_location = (*previous_location, label)

        x, y, width, height = target.bounds
        region = (x, y, x + width, y + height)
        point = self._list_open_point(capture, entry)

        def pixels(image):
            return hashlib.sha256(image.crop(region).convert('RGBA').tobytes()).hexdigest()

        def default_point(context, list_hwnd, changed):
            window, _ = self._target_point(context, target, point)
            if window != list_hwnd:
                raise changed('Owned ListView default action is no longer over its list')
            geometry = context.native.drag_geometry(window)
            client = context.native.drag_client_point(window, point, geometry)
            x, y = client
            left, top, right, bottom = geometry[4]
            if not (left <= x < right and top <= y < bottom and 0 <= x <= 32767 and 0 <= y <= 32767):
                raise changed('Owned ListView point moved outside its client area')
            return client, geometry

        def preflight(*, preparing):
            changed = ObservationChanged if preparing else Conflict
            self._live(capture, address, preparing=preparing)
            _, _, current_list = self._live(capture, container, preparing=preparing)
            context, provider, live = self._live(capture, target, preparing=preparing)
            info, list_info = live['info'], current_list['info']
            if (info.get('pid') != context.binding.pid or list_info.get('pid') != context.binding.pid
                    or live['control'].container_id != container.id or live['control'].selected is not True):
                raise changed('Observed list row or its owner changed')
            list_hwnd = list_info.get('hwnd')
            row_hwnd = info.get('hwnd')
            read_selection = getattr(context.native, 'listview_selection', None)
            try:selection = read_selection(list_hwnd) if list_hwnd and callable(read_selection) else None
            except (OSError, TimeoutError):selection = None

            if not enter_only and selection is not None:
                # Use the common control procedure. The Win32 UIA ListView Invoke proxy can
                # simulate a global mouse click, so exposing its pattern is not sufficient.
                if (context.native.pointer_capture(list_hwnd) or any(
                        peer.id != target.id and peer.container_id == container.id and self._contains(peer, point)
                        for peer in capture.controls)):
                    raise changed('Owned ListView row has an ambiguous pointer route')
                pointer = default_point(context, list_hwnd, changed)
                image = context.native.pixels(capture.render_method or 'printwindow_full')
                if (image.size != (capture.width, capture.height) or pixels(image) != captured_pixels
                        or tuple(context.native.geometry()) != capture.geometry
                        or default_point(context, list_hwnd, changed) != pointer
                        or context.native.pointer_capture(list_hwnd)):
                    raise changed('Owned ListView row pixels or geometry changed before its default action')
                client, geometry = pointer
                return context, ('default', list_hwnd, client, geometry, selection[0])

            if row_hwnd and row_hwnd != list_hwnd and _focus_at(context, row_hwnd) == row_hwnd:
                return context, ('row_enter', row_hwnd)
            selected_target = getattr(provider, 'sole_list_selection', None)
            if (selection is not None and selection[0] == selection[1]
                    and _focus_at(context, list_hwnd) == list_hwnd
                    and (not callable(selected_target) or selected_target(live, current_list))):
                return context, ('list_enter', list_hwnd, selection[0])
            if preparing:
                raise tagged(Unsupported('The item is selected, but list keyboard focus could not be confirmed'),
                             LIST_FOCUS_UNCONFIRMED)
            raise Conflict('Owned list focus or selected row changed before input')

        from PIL import Image
        with Image.open(io.BytesIO(capture.png)) as image:captured_pixels = pixels(image)
        _, route = preflight(preparing=True)

        def perform():
            context, current = preflight(preparing=False)
            if current != route:raise Conflict('Owned list input route changed before dispatch')
            if route[0] == 'default':
                context.native.listview_default(route[1], route[2])
            else:
                context.native.key(route[1], 'Enter', 'send')

        def verify(after):
            if not self._after(capture, after) or after.scope != capture.scope or after.binding != capture.binding:
                return False
            observed = self._private(after)
            witnessed_list = observed['entries'].get(container.id)
            if witnessed_list is None or not observed['scope_complete']:return False
            current = self._list_address(after, witnessed_list['control'])
            content = observed['root_info']['list_contents'].get(container.id)
            if (current is not None and current[0].id == address.id and current[1] == expected_location
                    and content is not None and content != contents):
                return VerificationEvidence.LIST_NAVIGATED
            return False

        metadata = {'driver': 'owned_native', 'target_id': target.id, 'container_id': container.id,
                    'method': 'ListView WM_LBUTTONDBLCLK' if route[0] == 'default' else 'WM_KEYDOWN/WM_KEYUP Enter',
                    'receiver': route[0], 'route_digest': digest(route), 'address_id': address.id,
                    'before_digest': digest((previous_location, contents)),
                    **({'target_pixels': captured_pixels} if route[0] == 'default' else {})}
        return PreparedAction('native_list_default' if route[0] == 'default' else 'native_list_enter',
                              'unknown', target, perform, verify, metadata)

    @staticmethod
    def _contains(control, point):
        x, y, width, height = control.bounds
        return x <= point[0] < x + width and y <= point[1] < y + height

    def _prepare_select_item(self, capture, entry):
        target = entry['control']
        parent = self._private(capture)['entries'].get(target.container_id)
        if (not scope_complete(capture) or 'select_item' not in target.capabilities
                or target.selected is not False or parent is None):
            raise Unsupported('Selection requires an observed unselected item with semantic selection readback')
        container = parent['control']
        if (not container.enabled or container.sensitive or not in_viewport(target, container)
                or parent['info'].get('pid') != capture.binding['pid']):
            raise Unsupported('Selection requires a visible item inside an owned container')
        self._live(capture, container, preparing=True)
        self._live(capture, target, preparing=True)

        def perform():
            self._live(capture, container)
            _, provider, live = self._live(capture, target)
            provider.select(live)

        def verify(after):
            if after.binding != capture.binding or after.scope != capture.scope:
                raise Conflict('Owned window changed while verifying selection')
            if not scope_complete(after):
                return False
            entries = self._private(after)['entries']
            item, owner = entries.get(target.id), entries.get(container.id)
            return (VerificationEvidence.TARGET_SELECTED
                    if item and owner and _same_control(target, item['control'])
                    and _same_control(container, owner['control']) and item['control'].selected is True else False)

        return PreparedAction('native_uia_selection', 'unknown', target, perform, verify,
            {'driver': 'owned_native', 'target_id': target.id, 'container_id': container.id,
             'container_signature': container.signature, 'method': 'UIA SelectionItemPattern.Select'})

    def _prepare_select_text(self, action, capture, entry):
        target, state, hwnd = entry['control'], entry['edit_state'], entry['info'].get('hwnd')
        selection = action.text_selection_range(target.value)
        if (not scope_complete(capture) or 'select_text' not in target.capabilities or state is None
                or not target.focused or selection is None or target.text_selection == selection):
            raise Unsupported('Text selection needs a focused native Edit and a new range within the observed value')
        self._live(capture, target, preparing=True)
        native_range = tuple(len(state.value[:offset].encode('utf-16-le')) // 2 for offset in selection)

        def perform():
            context, _, live = self._live(capture, target)
            if live['info'].get('hwnd') != hwnd or live['edit_state'] != state:
                raise Conflict('Observed edit changed before selection')
            context.native.edit_select_range(hwnd, *native_range)

        def verify(after):
            if after.binding != capture.binding or after.scope != capture.scope:
                raise Conflict('Owned window changed while verifying text selection')
            if not scope_complete(after):
                return False
            item = self._private(after)['entries'].get(target.id)
            if item is None or item['info'].get('hwnd') != hwnd:
                return False
            current = item['control']
            if (_same_control(target, current) and current.focused and current.value == target.value
                    and current.text_selection == selection):
                return (VerificationEvidence.ALL_TEXT_SELECTED if selection == (0, len(target.value))
                        else VerificationEvidence.TEXT_RANGE_SELECTED)
            return False

        return PreparedAction('native_edit_message', 'interaction', target, perform, verify,
            {'driver': 'owned_native', 'target_id': target.id, 'method': 'EM_SETSEL', 'selection': list(selection)})

    def prepare(self, action: ComputerAction, observation: Observation):
        action = ComputerAction.model_validate(action)
        capture = observation.capture; private = self._private(capture)
        prepared_context = self._context()
        if action.frame_id != observation.frame_id: raise Conflict('Action belongs to another frame')
        if (target := private.get('file_open_target')) is not None and action.target == target.id:
            return self._prepare_file_open(action, capture, private)
        if private.get('screenshot_only'):
            access = private.get('screenshot_access')
            if access is None or access is not prepared_context.screenshot_access:
                raise Denied('The registered screenshot surface has changed')
            return access.prepare(action, capture, self)
        if (action.effect_region is not None or action.mouse_button is not None
                or action.action=='press_key' and action.target is None):
            raise Denied('Pixel input options require an admitted screenshot-only surface')
        if reader := private.get('local_visual_reader'):
            return reader.prepare(action,capture,self)
        if action.action not in {'click', 'open', 'type_text', 'press_key', 'scroll', 'drag', 'key_combo',
                                 'select_item', 'select_text'}:
            raise Unsupported('Native backend has no such operation')
        if action.target:
            entry = private['entries'].get(action.target)
        else:
            candidates = [entry for entry in private['entries'].values() if 'click' in entry['control'].capabilities
                          and entry['control'].bounds[0] <= action.x < sum(entry['control'].bounds[::2])
                          and entry['control'].bounds[1] <= action.y < sum(entry['control'].bounds[1::2])]
            candidates.sort(key=lambda item: item['control'].bounds[2] * item['control'].bounds[3])
            if not candidates:
                raise tagged(Denied('Point has no observed interactive control'), 'CU_CLICK_TARGET_UNAVAILABLE')
            if len(candidates) > 1 and candidates[0]['control'].bounds == candidates[1]['control'].bounds:
                raise Denied('Point maps to ambiguous observed controls')
            entry = candidates[0]
        if entry is None: raise Denied('Action target is absent from the observation')
        target, info = entry['control'], entry['info']
        if not target.enabled or target.sensitive: raise Denied('Control is disabled or sensitive')
        if action.action == 'drag':
            return self._prepare_drag(action, capture, entry, prepared_context)
        if action.action == 'select_item':
            return self._prepare_select_item(capture, entry)
        if action.action == 'select_text':
            return self._prepare_select_text(action, capture, entry)
        enter = action.action == 'press_key' and action.key == 'Enter'
        if enter and target.role != 'listitem':
            lists = [item for item in info.get('ancestors', []) if item.get('role') == 'list']
            if target.role == 'list' or lists and (not info.get('hwnd') or any(
                    item.get('hwnd') == info['hwnd'] for item in lists)):
                raise Unsupported('List Enter must identify the selected row in the list')
        list_enter = enter and target.role == 'listitem'
        if action.action == 'open' or list_enter:
            return self._prepare_list_open(capture, entry, enter_only=list_enter)
        _, provider, _ = self._live(capture, target, preparing=True)  # No focus or input changes.
        def after_entry(after):
            if not self._after(capture, after): return None
            return self._private(after)['entries'].get(target.id)
        metadata = {'driver': 'owned_native', 'target_id': target.id}
        if action.action == 'press_key' and action.key in {'ArrowRight','ArrowLeft'} and target.role == 'treeitem':
            # Right on a selected, collapsed tree item means expand it. A leaf
            # or an already expanded item has a different navigation intent.
            expanding = action.key == 'ArrowRight'
            method = 'expand_tree_item' if expanding else 'collapse_tree_item'
            if (target.selected is not True or target.expand_state != ('collapsed' if expanding else 'expanded')
                    or info.get('pid') != capture.binding['pid'] or not info.get('runtime_id')
                    or not callable(getattr(provider, method, None))):
                raise Unsupported('Tree navigation needs a selected item with a verified matching transition')

            def perform_expand():
                _, current_provider, live = self._live(capture, target)
                getattr(current_provider, method)(live)

            def verify_expanded(after):
                if after.binding != capture.binding or after.scope != capture.scope:
                    return False
                item = after_entry(after)
                if (item and item['control'].role == 'treeitem'
                        and item['control'].expand_state == ('expanded' if expanding else 'collapsed')
                        and item['info'].get('runtime_id') == info['runtime_id']):
                    return VerificationEvidence.EXPANSION_CHANGED
                return False

            return PreparedAction('native_uia_expand' if expanding else 'native_uia_collapse',
                                  'interaction', target, perform_expand, verify_expanded,
                                  {**metadata, 'method': 'UIA ExpandCollapsePattern.' + ('Expand' if expanding else 'Collapse'),
                                   'key': action.key})
        if action.action == 'key_combo':
            shortcut = action.shortcut
            state = entry['edit_state']
            hwnd = info.get('hwnd')
            if f'key_combo.{shortcut}' not in target.capabilities:
                raise Unsupported('Shortcut has no verified semantic route for this focused control')

            def perform():
                context, _, live = self._live(capture, target)
                if live['info'].get('hwnd') != hwnd or live['edit_state'] != state:
                    raise Conflict('Observed native edit changed before the shortcut')
                context.native.edit_shortcut(hwnd, shortcut)

            def verify(after):
                if after.scope != capture.scope or after.binding != capture.binding: return False
                item = after_entry(after)
                if item is None or item['info'].get('hwnd') != hwnd or item['edit_state'] is None: return False
                current = item['edit_state']
                if shortcut == 'select_all' and current.value == state.value and current.selection == (0, state.length):
                    return VerificationEvidence.ALL_TEXT_SELECTED
                if shortcut == 'undo' and current.value != state.value:
                    return VerificationEvidence.EDIT_UNDONE
                return False

            return PreparedAction('native_edit_message', 'interaction', target, perform, verify,
                {**metadata, 'method': 'EM_SETSEL' if shortcut == 'select_all' else 'EM_UNDO', 'shortcut': shortcut})
        if action.action == 'click':
            if 'click' not in target.capabilities: raise Unsupported('Control does not support bounded click')
            point = (action.x, action.y) if action.x is not None else None
            route = self._pointer_route(prepared_context, target, point) if point is not None else None
            if route is not None:
                metadata['hit_route'] = digest(route)
            select_item = target.role in {'dataitem', 'tabitem', 'listitem', 'treeitem'} and info.get('supports_selection')
            # Legacy SDM dialogs need their normal message route for command
            # completion; retain the Invoke pattern as an observation fact.
            invoke_item = (target.role in {'button', 'menuitem'} and info.get('supports_invoke')
                           and not (info.get('root_class') or '').startswith('bosa_sdm_'))
            def perform():
                context, provider, live = self._live(capture, target)
                if route is not None and self._pointer_route(context, live['control'], point) != route:
                    raise Conflict('Owned pointer route changed before dispatch')
                if select_item:
                    provider.select(live)
                elif invoke_item:
                    provider.invoke(live)
                else:
                    hwnd, client = route[:2] if route is not None else self._target_point(context, live['control'])
                    self._post_click(context, hwnd, client)
            def verify(after):
                item = after_entry(after)
                if not self._after(capture, after): return False
                # The trusted host selected this newly active owned modal;
                # enqueue/Invoke success alone never proves a command effect.
                if after.scope != capture.scope and after.binding['hwnd'] != capture.binding['hwnd']:
                    return VerificationEvidence.OWNED_SCOPE_CHANGED
                if item and target.toggle_state is not None and item['control'].toggle_state is not None:
                    if target.toggle_state != item['control'].toggle_state:
                        return VerificationEvidence.TOGGLE_CHANGED
                if item and target.expand_state is not None and item['control'].expand_state is not None:
                    if target.expand_state != item['control'].expand_state:
                        return VerificationEvidence.EXPANSION_CHANGED
                # Focus only proves an editor was activated, not that a button
                # command ran. Existing focus/selection proves nothing at all.
                if item and target.role in {'edit', 'document'} and not target.focused and item['control'].focused:
                    return VerificationEvidence.TARGET_FOCUSED
                if item and target.selected is not True and item['control'].selected is True:
                    return VerificationEvidence.TARGET_SELECTED
                verifier = prepared_context.click_verifier
                evidence = verifier(capture, target, after) if verifier else False
                if isinstance(evidence, VerificationEvidence): return evidence
                return VerificationEvidence.HOST_PREDICATE if evidence is True else False
            return PreparedAction('native_uia_selection' if select_item else 'native_uia_invoke' if invoke_item else 'native_window_messages', 'unknown', target, perform, verify,
                                  {**metadata, 'method': 'UIA SelectionItemPattern.Select' if select_item else 'UIA InvokePattern.Invoke' if invoke_item else 'PostMessage WM_MOUSEMOVE/WM_LBUTTONDOWN/WM_LBUTTONUP',
                                   'verification': 'new_target_activation_or_trusted_host_evidence'})
        if action.action == 'type_text':
            if action.mode == 'replace':
                if 'type_text.replace' not in target.capabilities:
                    raise Unsupported('This control does not support semantic value replacement')
                legacy_replace = (target.role=='edit' and not info.get('hwnd') and info['family']=='unknown'
                                  and info.get('supports_value') and not info.get('read_only') and info.get('supports_legacy'))
                def perform():
                    context, provider, live = self._live(capture, target)
                    if legacy_replace:
                        provider.focus_legacy(live)
                        hwnd, _ = self._target_point(context, live['control'])
                        context.native.legacy_replace(hwnd, action.text)
                    else:
                        provider.replace(live, action.text)
                def verify(after):
                    item = after_entry(after)
                    return VerificationEvidence.VALUE_MATCH if item and item['control'].value == action.text else False
                def failure_readback():
                    # A value provider can fail after modifying the field. Observe a
                    # fresh owned control once, without treating this as a receipt.
                    after = self.capture()
                    if (after.binding != capture.binding or after.scope != capture.scope
                            or not scope_complete(after)):
                        return 'unavailable'
                    item = after_entry(after)
                    if item is None or not _same_control(target, item['control']):
                        return 'unavailable'
                    value = item['control'].value
                    if value is None:
                        return 'unavailable'
                    if value == action.text:
                        return 'requested_value_observed'
                    return 'previous_value_observed' if value == target.value else 'different_value_observed'
                backend, method = 'native_uia_value', 'UIA ValuePattern.SetValue'
                if target.role == 'property':
                    backend, method = 'native_uia_legacy_value', 'UIA LegacyIAccessiblePattern.SetValue'
                elif legacy_replace:
                    backend, method = 'native_legacy_keyboard_replace', 'Legacy focus / private Ctrl+A / WM_CHAR'
                return PreparedAction(backend, 'interaction', target, perform, verify,
                                      {**metadata, 'method': method, 'mode': 'replace'},
                                      readback_on_failure=failure_readback)
            if ('type_text.insert' not in target.capabilities or not target.focused or info.get('selection') is None
                    or any(not char.isprintable() for char in action.text)):
                raise Unsupported('Literal insertion requires a focused supported editor with a known selection')
            if info['family'] == 'qt' and any(ord(char) > 0xffff for char in action.text):
                raise Unsupported('This window-message editor cannot accept non-BMP scalar insertion')
            start, end = info['selection']
            expected = target.value[:start] + action.text + target.value[end:]
            caret = start + len(action.text)
            if len(expected) > 2048: raise Unsupported('Inserted text exceeds the observation bound')
            def perform():
                context, _, live = self._live(capture, target)
                hwnd, _ = self._target_point(context, live['control'])
                # Messages address this exact owned HWND. The logical UIA
                # editor focus/selection was revalidated above; an inactive
                # private Desktop need not have a Win32 input-queue focus.
                context.native.text(hwnd, action.text, 'wm_char')
            def verify(after):
                item = after_entry(after)
                return (VerificationEvidence.TEXT_AND_CARET if item and item['control'].focused
                        and item['control'].value == expected and item['info'].get('selection') == (caret, caret) else False)
            return PreparedAction('native_window_messages', 'interaction', target, perform, verify,
                {**metadata, 'method': 'WM_CHAR UTF-16 units', 'mode': 'insert', 'selection_before': list(info['selection'])})
        if action.action == 'scroll':
            axis = 0 if action.direction in {'left', 'right'} else 1
            scroll = _scroll_position(info, axis)
            if ('scroll' not in target.capabilities or scroll is None or not info.get('scrollable', (False, False))[axis]):
                raise Unsupported('Control has no observed scrolling percentage on this axis')
            increasing = action.direction in {'right', 'down'}
            if (increasing and scroll[axis] >= 100) or (not increasing and scroll[axis] <= 0):
                raise Unsupported('Control is already at its scrolling boundary')
            def perform():
                _, provider, live = self._live(capture, target)
                provider.scroll(live, action.direction, action.amount)
            def verify(after):
                if after.binding != capture.binding or after.scope != capture.scope or not scope_complete(after):
                    return False
                item = after_entry(after)
                current = _scroll_position(item['info'], axis) if item and _same_control(target, item['control']) else None
                return (VerificationEvidence.SCROLL_CHANGED if current
                        and (current[axis] > scroll[axis] if increasing else current[axis] < scroll[axis])
                        and current[1 - axis] == scroll[1 - axis] else False)
            return PreparedAction('native_uia_scroll', 'interaction', target, perform, verify,
                {**metadata, 'method': 'UIA ScrollPattern.Scroll', 'direction': action.direction, 'amount': action.amount,
                 'scroll_before': list(scroll)})
        if action.key not in KEYS or not target.focused:
            raise Unsupported('Finite keys require the currently focused observed control')
        if (action.key in {'Home', 'End', 'ArrowLeft', 'ArrowRight', 'Backspace', 'Delete'}
                and info.get('role') in {'edit', 'document'} and info.get('selection') is None):
            raise Unsupported('Editing/navigation keys require an independently readable selection')
        def perform_key():
            context, _, live = self._live(capture, target)
            hwnd, _ = self._target_point(context, live['control'])
            vk = VIRTUAL_KEYS[action.key]; scan = context.native.user.MapVirtualKeyW(vk, 0)
            extended = action.key in {'Delete', 'ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'}
            parameter = 1 | scan << 16 | int(extended) << 24
            def moved_to_owned_scope():
                if action.key not in {'Enter','Escape'}:return False
                following=self._context()
                return (following.scope!=context.scope and all(getattr(following.binding,k)==getattr(context.binding,k)
                        for k in ('pid','created','desktop')))
            def key_message(message, flags):
                if target.grid_position is not None:
                    context.native.check(hwnd)
                    if not context.native.user.PostMessageW(hwnd,message,vk,flags):
                        raise Conflict('Owned grid key message could not be queued')
                else:context.native.send(hwnd,message,vk,flags)
            try:key_message(0x100, parameter)
            except Exception:
                if moved_to_owned_scope():return
                raise
            # Enter/Escape may normally destroy this modal. Do not send another
            # message to a dead/reused handle; the new capture proves the effect.
            if action.key in {'Enter', 'Escape'} and not _window_exists(hwnd): return
            try:
                context.check(); context.native.check(hwnd)
                key_message(0x101, parameter | 0xc0000000)
            except Exception:
                if moved_to_owned_scope():return
                raise
        def verify_key(after):
            if not self._after(capture, after): return False
            item = after_entry(after)
            if action.key in {'Enter', 'Escape'}:
                if after.scope != capture.scope and after.binding['hwnd'] != capture.binding['hwnd']:
                    return VerificationEvidence.OWNED_SCOPE_CHANGED
            if action.key == 'Tab':
                previously_focused = {c.id for c in capture.controls if c.focused}
                if (item and not item['control'].focused and any(c.focused and c.id not in previously_focused
                                                               for c in after.controls)):
                    return VerificationEvidence.FOCUS_TRANSFERRED
                return False
            if action.key in {'Enter', 'Escape', 'ArrowUp', 'ArrowDown'}:
                previous_selection={c.id for c in capture.controls if c.grid_id==target.grid_id and c.selected is True}
                if (target.grid_id is not None and target.selected is True and item
                        and item['control'].selected is False and any(c.grid_position is not None
                            and c.grid_id==target.grid_id and c.selected is True and c.id not in previous_selection for c in after.controls)):
                    return VerificationEvidence.GRID_SELECTION_MOVED
                if item and ((target.value is not None and item['control'].value is not None
                              and item['control'].value != target.value)
                             or (info.get('selection') is not None and item['info'].get('selection') is not None
                                 and item['info']['selection'] != info['selection'])
                             or (target.selected is not True and item['control'].selected is True)):
                    return VerificationEvidence.TARGET_TEXT_OR_SELECTION_CHANGED
                return False
            if item is None: return False
            selection = info.get('selection'); current = item['info'].get('selection')
            if selection is None: return False
            start, end = selection; value = target.value
            if action.key in {'Home', 'End'} and ('\n' in value or '\r' in value):
                # Line/smart-home behavior varies by control. Confirm an actual
                # caret change without claiming that Home means document start.
                if item['control'].value == value and current is not None and current != selection:
                    return VerificationEvidence.TARGET_TEXT_OR_SELECTION_CHANGED
                return False
            if action.key == 'Home': expected_value, expected_range = value, (0, 0)
            elif action.key == 'End': expected_value, expected_range = value, (len(value), len(value))
            elif action.key == 'ArrowLeft':
                position = start if start != end else max(0, start - 1)
                expected_value, expected_range = value, (position, position)
            elif action.key == 'ArrowRight':
                position = end if start != end else min(len(value), end + 1)
                expected_value, expected_range = value, (position, position)
            elif action.key == 'Backspace':
                cut = start if start != end else max(0, start - 1)
                expected_value, expected_range = value[:cut] + value[end:], (cut, cut)
            elif action.key == 'Delete':
                tail = end if start != end else min(len(value), end + 1)
                expected_value, expected_range = value[:start] + value[tail:], (start, start)
            else: return False
            if item['control'].value == expected_value and current == expected_range:
                return VerificationEvidence.TEXT_AND_CARET
            return False
        return PreparedAction('native_window_messages', 'unknown' if action.key == 'Enter' else 'interaction',
            target, perform_key, verify_key, {**metadata, 'method':
                'PostMessage WM_KEYDOWN/WM_KEYUP' if target.grid_position is not None else 'SendMessage WM_KEYDOWN/WM_KEYUP', 'key': action.key,
                                            'keyup_only_while_target_survives': True})

    def _release_rows(self, start=0):
        # Keep historical metadata, not COM references into a superseded frame.
        for row in self._uia_rows[start:]:
            for key in ('element', 'value_pattern', 'text_pattern', 'scroll_pattern',
                        'selection_pattern', 'invoke_pattern', 'legacy_pattern'):
                row.pop(key, None)
        del self._uia_rows[start:]

    def _release_uia(self):
        self._release_rows()
        if self._uia_provider is not None:
            self._uia_provider.close()
            self._uia_provider = None
        self._uia_scope = None

    def close(self):
        if self.closed: return self.cleanup
        self.closed = True
        context = self.last_context
        try:
            self._release_uia()
            self.cleanup = context.close() if context is not None and context.close is not None else {
                'confirmed': True, 'application_closed': False, 'ownership': 'host_managed'}
        except Exception as error:
            self.cleanup = {'confirmed': False, 'error_type': type(error).__name__}
            raise
        finally:
            self.last_context = None
        return self.cleanup
