"""Fixed private-Desktop commands and readbacks for the synthetic ZIP probes."""

from dataclasses import asdict, dataclass, replace
import re

from flowcraft.computer.control_query import in_viewport, normalized, scope_complete
from flowcraft.computer.hosts.session_host import settled_owned_binding
from flowcraft.computer.native_driver import GenericNativeBackend
from flowcraft.computer.protocol import ComputerAction, VerificationEvidence
from flowcraft.computer.session import ComputerSession
from flowcraft.computer.shell_dialog import open_dialog_controls
from flowcraft.computer.thread_dispatch import ThreadBoundBackend
from flowcraft.execution.file_policy import Conflict, Denied


COMMANDS = {'7zip_test': ('测试', 'Test'), 'winrar_info': ('信息', 'Info')}
TEXT_ROLES = {'text', 'edit', 'document'}
DISMISS_NAMES = (('取消', 'Cancel'), ('关闭', 'Close', '确定', 'OK'))


@dataclass(frozen=True)
class ArchiveFacts:
    member: str
    member_bytes: int
    files: int
    total_bytes: int


def _unique(items):
    items = tuple(items)
    return items[0] if len(items) == 1 else None


def _member(capture, name):
    if not scope_complete(capture):
        return None
    item = _unique(c for c in capture.controls if c.role == 'listitem' and c.label == name)
    if item is None or not item.enabled or item.sensitive:
        return None
    owner = _unique(c for c in capture.controls if c.role == 'list' and c.id == item.container_id)
    return item if owner and owner.enabled and not owner.sensitive and in_viewport(item, owner) else None


def _button_name(label):
    name = re.sub(r'\s*\(&[a-z]\)$', '', normalized(label))
    return re.sub(r'&(?=[a-z])', '', name)


def _named_buttons(capture, names, filter_button):
    names = {_button_name(name) for name in names}
    return tuple(c for c in capture.controls if c.role == 'button' and filter_button(c)
                 and _button_name(c.label) in names)


def _usable_button(items):
    item = _unique(items)
    return item if item and item.enabled and not item.sensitive and 'click' in item.capabilities else None


def _entry(capture, control):
    return capture.private.get('entries', {}).get(control.id, {}).get('info', {})


def _toolbar(capture, button):
    ancestor = _unique(item for item in _entry(capture, button).get('ancestors', ())
                       if item.get('role') == 'toolbar' and item.get('hwnd')
                       and item.get('pid') == capture.binding['pid'])
    return ancestor['hwnd'] if ancestor else None


def _test_result(capture, facts):
    for control in capture.controls:
        if control.sensitive or control.role not in TEXT_ROLES:
            continue
        for field in (control.label, control.value or ''):
            lines = {normalized(line).rstrip('.。') for line in field.splitlines()}
            names = {'名称: ' + normalized(facts.member), 'name: ' + normalized(facts.member)}
            sizes = {f'大小: {facts.member_bytes} 字节', f'size: {facts.member_bytes} bytes'}
            if lines & names and lines & sizes and lines & {'未发现错误', 'no errors'}:
                return {'archive_test_no_errors': True, 'archive_test_member_bytes': facts.member_bytes}
    return None


def _paired_number(capture, labels):
    controls = [c for c in capture.controls if c.role in TEXT_ROLES and not c.sensitive and (c.label or c.value)]
    label = _unique(c for c in controls if normalized(c.label).rstrip(':').rstrip() in labels)
    if label is None:
        return None
    left, top, width, height = label.bounds
    middle = top + height / 2
    following = _unique(c for c in controls if c.bounds[0] >= left + width
                        and c.bounds[1] <= middle < c.bounds[1] + c.bounds[3])
    if following is None:
        return None
    match = re.fullmatch(r'(\d{1,9})(?:\s*(?:bytes?|字节))?', normalized(following.value or following.label))
    return int(match[1]) if match else None


def _info_result(capture, facts):
    for name, file_labels, size_labels, count, total_bytes in (
        ('archive', {'总文件', 'total files'}, {'总大小', 'total size'}, facts.files, facts.total_bytes),
        ('selection', {'文件', 'files'}, {'文件总大小', 'total file size'}, 1, facts.member_bytes),
    ):
        if _paired_number(capture, file_labels) == count and _paired_number(capture, size_labels) == total_bytes:
            return {'information_scope': name, 'information_file_count': count, 'information_total_bytes': total_bytes}
    return None


class ArchiveChain:
    """Select only the expected stage's control in the registered application."""

    def __init__(self, case, binding, facts, test_window=None):
        self.case = case
        self.open_picker = case in {'winrar_open', 'bandizip_open'}
        self.root = asdict(binding)
        self.facts = facts
        self.test_window = test_window
        self.stage = 'selecting'
        self.dialog = None
        self.root_scope = None
        self.member_id = None

    def command(self, capture):
        if capture.binding != self.root:
            return None
        item = _member(capture, self.facts.member)
        if item is None or self.case == 'winrar_info' and item.selected is not True:
            return None
        if self.open_picker:
            return capture.private.get('file_open_target')
        buttons = _named_buttons(capture, COMMANDS[self.case], lambda c: _toolbar(capture, c))
        return _usable_button(buttons)

    def information(self, capture):
        dialog = capture.private.get('root_info', {})
        if (capture.binding == self.root or not scope_complete(capture)
                or any(capture.binding.get(key) != self.root[key] for key in ('pid', 'created', 'desktop'))
                or dialog.get('class_name') != '#32770' or dialog.get('hwnd') != capture.binding.get('hwnd')):
            return None
        if self.open_picker:
            return {'open_dialog_verified': True} if open_dialog_controls(capture) else None
        if capture.private.get('private_shell_namespace'):
            return None
        if self.case == '7zip_test':
            return _test_result(capture, self.facts)
        return _info_result(capture, self.facts)

    def dismissal(self, capture):
        if capture.binding != self.dialog or not self.information(capture):
            return None

        def native_button(control):
            info = _entry(capture, control)
            return (info.get('class_name', '').casefold() == 'button'
                    and info.get('pid') == self.root['pid'] and info.get('hwnd'))

        if self.open_picker:
            # Never confirm a file selection or type into the live shell in this diagnostic.
            return _usable_button(_named_buttons(capture, DISMISS_NAMES[0],
                                  lambda c: c.automation_id == '2' and native_button(c)))
        for names in DISMISS_NAMES:
            buttons = _named_buttons(capture, names, native_button)
            if buttons:
                return _usable_button(buttons)
        return None

    def expected_button(self, capture):
        if self.stage == 'command':
            return self.command(capture)
        if self.stage == 'dismiss':
            return self.dismissal(capture)
        return None

    def policy(self, selection_policy, action, observation, prepared):
        if self.stage == 'selecting' and self.case == 'winrar_info':
            return selection_policy(action, observation, prepared)
        if self.open_picker and self.stage == 'command':
            if (action.action == 'open' and prepared.backend == 'native_file_open_menu' and prepared.target
                    and action.target == prepared.target.id and prepared.target == self.command(observation.capture)):
                return 'allow'
            return 'deny'
        if (action.action == 'click' and action.target and prepared.target
                and prepared.target == self.expected_button(observation.capture)
                and action.target == prepared.target.id
                and prepared.backend in {'native_window_messages', 'native_uia_invoke'}):
            return 'allow'
        return 'deny'

    def returned(self, capture):
        if capture.binding != self.root or capture.scope != self.root_scope:
            return False
        item = _member(capture, self.facts.member)
        return item is not None and item.id == self.member_id


class _ArchiveBackend(GenericNativeBackend):
    """Keep the native session and ledger, including semantic result verification."""

    def __init__(self, window_supplier, chain):
        super().__init__(window_supplier)
        self.chain = chain

    def prepare(self, action, observation):
        if action.action not in {'click', 'select_item'} and not (
                self.chain.open_picker and self.chain.stage == 'command' and action.action == 'open'):
            raise Denied('The archive probe only selects its member or clicks a verified button')
        prepared = super().prepare(action, observation)
        if action.action != 'click':
            return prepared
        capture = observation.capture
        target = self.chain.expected_button(capture)
        if target is None or action.target != target.id or prepared.target != target:
            raise Denied('The archive probe only clicks its current verified toolbar or dialog button')
        if self.chain.stage == 'dismiss':
            def verify(after):
                return VerificationEvidence.DIALOG_DISMISSED if self.chain.returned(after) else False
            return replace(prepared, verify=verify)

        def route(preparing=False):
            context, _, live = self._live(capture, target, preparing=preparing)
            receiver, point, dpi = self._pointer_route(context, live['control'], None)
            if receiver != _toolbar(capture, target):
                raise Denied('The semantic archive command did not resolve to its owned toolbar')
            return context, (receiver, point, dpi)

        _, saved_route = route(preparing=True)

        def perform():
            context, current = route()
            if current != saved_route:
                raise Conflict('The archive toolbar route changed before dispatch')
            if self.chain.test_window is not None:
                self.chain.test_window.begin_test()
            # A toolbar's synchronous accessibility call can wait on its
            # newly opened modal. Queue the click on the verified toolbar.
            self._post_click(context, current[0], current[1])

        def verify(after):
            return VerificationEvidence.HOST_PREDICATE if self.chain.information(after) else False

        return replace(prepared, backend='native_window_messages', perform=perform, verify=verify,
                       metadata={**prepared.metadata, 'method': 'PostMessage toolbar click', 'route': saved_route})


def open_archive_chain_session(host, directory, check, chain, selection_policy):
    """Use the standard protected session with a probe-only native adapter."""
    def context():
        if chain.test_window is not None:
            return chain.test_window.context(host, check)
        return host.context(check)

    backend = ThreadBoundBackend(_ArchiveBackend(context, chain))
    settled_owned_binding(backend.check, check, timeout=4)
    return ComputerSession(backend, directory,
                           policy=lambda *args: chain.policy(selection_policy, *args),
                           resource_key=host.resource_key, synthetic=host.synthetic, before_input=host.before_input)


def _activate(session, observation, button, kind='click'):
    action = ComputerAction(action=kind, frame_id=observation.frame_id, target=button.id)
    # act() already captures and rebinds an open route immediately before dispatch.
    # Keep the explicit refresh for toolbar and dialog buttons.
    receipt = session.act(action if kind == 'open' else session.refresh(action))
    if receipt['state'] != 'VERIFIED' or not session.current or session.current.frame_id != receipt['after_frame_id']:
        raise Conflict('The archive probe did not verify the action on a fresh frame')
    return receipt, session.current


def run_archive_chain(session, chain, result, *, initial_frame_id=None):
    result['chain_stage'] = chain.stage = 'command'
    before = session.reusable_observation(initial_frame_id) if initial_frame_id else None
    if before is None:
        before = session.observe()
    result['command_frame_id'] = before.frame_id
    command = chain.command(before.capture)
    if command is None:
        raise Conflict('The archive probe did not confirm its toolbar command and archive member')
    chain.member_id = _member(before.capture, chain.facts.member).id
    chain.root_scope = before.capture.scope
    command_receipt, modal = _activate(session, before, command, 'open' if chain.open_picker else 'click')
    evidence = chain.information(modal.capture)
    if not evidence:
        raise Conflict('The archive result was not read on an owned dialog')
    result.update(evidence, command_verified=True, result_readback_verified=True, result_frame_id=modal.frame_id,
                  command_frame_id=command_receipt['before_frame_id'], command_backend=command_receipt['backend'],
                  verified_actions=result.get('verified_actions', 0) + 1)

    result['chain_stage'] = chain.stage = 'dismiss'
    chain.dialog = modal.capture.binding
    dismiss = chain.dismissal(modal.capture)
    if dismiss is None:
        raise Conflict('The verified archive dialog did not have one safe dismissal button')
    dismiss_receipt, after = _activate(session, modal, dismiss)
    result.update(dialog_closed=True, returned_to_owner=True, returned_frame_id=after.frame_id,
                  dismiss_backend=dismiss_receipt['backend'], verified_actions=result['verified_actions'] + 1)
    result['chain_stage'] = chain.stage = 'returned'
    result['chain_verified'] = True
