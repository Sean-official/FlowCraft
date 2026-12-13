"""Complete a standard Windows Save As dialog using the host's staged output."""
import os

from flowcraft.computer.control_query import same_display_name
from flowcraft.computer.protocol import ComputerAction


def save_dialog_controls(capture):
    """Prove the standard Save As window and its unique local filename/commit controls."""
    private = capture.private
    if (private.get('private_shell_namespace') is not True or private.get('scope_complete') is False
            or private.get('controls_truncated') or private.get('root_info', {}).get('controls_truncated')):
        return None

    controls = capture.controls
    titles = [c for c in controls if c.role == 'window' and c.enabled
              and any(same_display_name(c.label, name) for name in ('Save As', '另存为'))]
    fields = [c for c in controls if (c.role, c.automation_id) == ('edit', '1001')]
    buttons = [c for c in controls if (c.role, c.automation_id) == ('button', '1')]
    if len(titles) != 1 or len(fields) != 1 or len(buttons) != 1:
        return None
    field, button = fields[0], buttons[0]
    if (not field.enabled or field.sensitive or field.value is None or not button.enabled or button.sensitive
            or 'type_text.replace' not in field.capabilities or 'click' not in button.capabilities
            or not any(same_display_name(button.label, name) for name in ('Save', '保存'))):
        return None
    return field,button


def staged_save_action(observation, output):
    if output is None or not output.is_absolute() or output.exists():
        return None
    pair = save_dialog_controls(observation.capture)
    if pair is None:
        return None
    field, button = pair
    if os.path.normcase(field.value) == os.path.normcase(str(output)):
        return ComputerAction(action='click', frame_id=observation.frame_id, target=button.id)
    return ComputerAction(action='type_text', frame_id=observation.frame_id, target=field.id,
                          mode='replace', text=str(output))
