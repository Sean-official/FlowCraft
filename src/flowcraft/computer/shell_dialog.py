"""Resolve a standard Windows file dialog locally, without disclosing folder contents."""
import os
import time

from flowcraft.computer.control_query import same_display_name
from flowcraft.computer.protocol import ComputerAction


def _dialog_controls(capture, *, opening):
    """Only match a single standard filename field and the expected default button."""
    private = capture.private
    if (not isinstance(private, dict) or private.get('private_shell_namespace') is not True
            or private.get('scope_complete') is False or private.get('sensitive_observed')
            or private.get('controls_truncated') or private.get('root_info', {}).get('controls_truncated')):
        return None

    controls = capture.controls
    names = ('Open', 'Open File', '打开', '打开文件') if opening else ('Save As', '另存为')
    verbs = ('Open', '打开') if opening else ('Save', '保存')
    titles = [c for c in controls if c.role == 'window' and c.enabled]
    fields = [c for c in controls if c.role == 'edit' and c.automation_id in {'1001', '1148'}]
    # The standard Open control can have a second, unlabeled drop-down arrow.
    # Only the named primary action (IDOK) is eligible.
    buttons = [c for c in controls if c.role in {'button', 'splitbutton'} and c.automation_id == '1'
               and any(same_display_name(c.label, name) for name in verbs)]
    if (len(titles) != 1 or not any(same_display_name(titles[0].label, name) for name in names)
            or len(fields) != 1 or len(buttons) != 1):
        return None
    field, button = fields[0], buttons[0]
    if (not field.enabled or field.sensitive or field.value is None or not button.enabled or button.sensitive
            or 'type_text.replace' not in field.capabilities or 'click' not in button.capabilities):
        return None
    return field,button


def save_dialog_controls(capture):
    return _dialog_controls(capture, opening=False)


def staged_file_action(observation, source, output):
    """Use only the registered input or an absent output, never a path from the model."""
    pair = save_dialog_controls(observation.capture)
    if pair is not None:
        if output is None or not output.is_absolute() or os.path.lexists(output):
            return None
        path = output
    else:
        pair = _dialog_controls(observation.capture, opening=True)
        if (pair is None or source is None or not source.is_absolute() or not source.is_file()
                or source.is_symlink() or source.resolve() != source):
            return None
        path = source
    if not 0 < len(str(path)) <= 512:
        return None
    field, button = pair
    if os.path.normcase(field.value) == os.path.normcase(str(path)):
        return ComputerAction(action='click', frame_id=observation.frame_id, target=button.id)
    return ComputerAction(action='type_text', frame_id=observation.frame_id, target=field.id,
                          mode='replace', text=str(path))


def staged_save_action(observation, output):
    return staged_file_action(observation, None, output)


def wait_for_file_action(session, initial, source, output):
    """Allow a delayed shell tree to populate, never follow a different dialog."""
    if source is None and output is None:
        return None
    deadline = time.monotonic() + 1.5
    current = initial
    while True:
        action = staged_file_action(current, source, output)
        if action is not None or time.monotonic() >= deadline:
            return action
        session.control.check()
        time.sleep(.12)
        current = session.observe()
        if (current.session_id != initial.session_id or current.capture.binding != initial.capture.binding
                or current.capture.scope != initial.capture.scope
                or not isinstance(current.capture.private, dict)
                or not current.capture.private.get('private_shell_namespace')):
            return None
