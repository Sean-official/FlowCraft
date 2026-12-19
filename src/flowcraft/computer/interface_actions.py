"""Propose a single change from an explicit interface goal. The host still decides approval."""
from __future__ import annotations

from dataclasses import asdict

from flowcraft.computer.control_query import scope_complete
from flowcraft.computer.protocol import ComputerAction, Observation
from flowcraft.computer.task import TaskExpectation
from flowcraft.computer.window_messages import WindowBinding


def propose_state_change(observation: Observation, binding: WindowBinding,
                         expected: TaskExpectation) -> ComputerAction | None:
    """Only exact, typed and readable states on the original application root."""
    selector = expected.target
    if not selector.label or selector.role not in ('checkbox', 'treeitem') or binding is None:
        return None
    capture = observation.capture
    private = capture.private
    if (capture.binding != asdict(binding) or not isinstance(private, dict)
            or private.get('scope_complete') is not True or not scope_complete(capture)
            or private.get('sensitive_observed') or private.get('screenshot_only')
            or private.get('private_shell_namespace') or private.get('local_visual_reader') is not None):
        return None
    root = private.get('root_info', {})
    if (root.get('class_name') in {'#32768', '#32770'}
            or root.get('state_target_counts', {}).get((selector.role, selector.label)) != 1):
        return None
    matches = [c for c in capture.controls if c.label == selector.label and c.role == selector.role]
    if len(matches) != 1:
        return None
    item = matches[0]
    info = private.get('entries', {}).get(item.id, {}).get('info', {})
    ancestors = info.get('ancestors', ())
    if (not item.signature or not item.enabled or item.sensitive or not info.get('runtime_id')
            or info.get('sensitive_ancestor') is not False or info.get('pid') != binding.pid
            or not ancestors or ancestors[-1].get('hwnd') != binding.hwnd
            or any(a.get('role') in {'menu', 'combobox', 'menuitem', 'menubar'}
                   or a.get('role') == 'window' and a.get('hwnd') != binding.hwnd for a in ancestors)):
        return None
    if item.role == 'checkbox' and 'click' in item.capabilities:
        if (item.toggle_state, expected.toggle_state) in {('off', 'on'), ('on', 'off')}:
            return ComputerAction(action='click', target=item.id, frame_id=observation.frame_id)
    if item.role == 'treeitem' and item.selected is True and 'press_key' in item.capabilities:
        change = (item.expand_state, expected.expand_state)
        if change == ('collapsed', 'expanded') and 'expand' in item.intents:
            return ComputerAction(action='press_key', key='ArrowRight', target=item.id, frame_id=observation.frame_id)
        if change == ('expanded', 'collapsed') and 'collapse' in item.intents:
            return ComputerAction(action='press_key', key='ArrowLeft', target=item.id, frame_id=observation.frame_id)
    return None
