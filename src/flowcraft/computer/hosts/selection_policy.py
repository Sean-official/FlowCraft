"""The host grant for selecting one list item in a terminal verification task."""

from dataclasses import asdict, dataclass
import re

from flowcraft.computer.control_query import in_viewport, scope_complete
from flowcraft.computer.protocol import Capture, ComputerAction, Observation, VerificationEvidence
from flowcraft.computer.records import read_record
from flowcraft.computer.session import safe
from flowcraft.computer.window_messages import WindowBinding
from flowcraft.execution.file_policy import Conflict, Denied


@dataclass(frozen=True)
class TerminalSelectionGrant:
    binding: WindowBinding
    label: str
    task_sha256: str

    def _target(self, capture, *, selected):
        private = capture.private
        if (capture.binding != asdict(self.binding) or not isinstance(private, dict)
                or private.get('scope_complete') is not True or not scope_complete(capture)
                or private.get('screenshot_only') or private.get('local_visual_reader') is not None
                or private.get('private_shell_namespace')):
            return None

        matches = [item for item in capture.controls if item.role == 'listitem' and item.label == self.label]
        if len(matches) != 1:
            return None
        target = matches[0]
        if (target.selected is not selected or not target.enabled or target.sensitive or not target.signature
                or target.toggle_state is not None or target.expand_state is not None
                or 'select_item' not in target.capabilities or 'click' not in target.capabilities):
            return None

        container = next((item for item in capture.controls if item.id == target.container_id), None)
        if (container is None or container.role != 'list' or not container.enabled or container.sensitive
                or not in_viewport(target, container)):
            return None

        info = private.get('entries', {}).get(target.id, {}).get('info', {})
        ancestors = info.get('ancestors', ())
        root = private.get('root_info', {})
        if (info.get('pid') != self.binding.pid or info.get('sensitive_ancestor') is not False
                or not ancestors or ancestors[-1].get('hwnd') != self.binding.hwnd
                or root.get('class_name') in {'#32768', '#32770'}
                or any(ancestor.get('role') in {'combobox', 'menu', 'menubar', 'menuitem'}
                       or (ancestor.get('role') == 'window' and ancestor.get('hwnd') != self.binding.hwnd)
                       for ancestor in ancestors)):
            return None

        # The full UIA read can see names of offscreen rows in observed lists.
        lists = root.get('list_contents', {})
        if (lists.get(container.id, {}).get(self.label) != 1
                or sum(rows.get(self.label, 0) for rows in lists.values()) != 1):
            return None
        return target

    def action_for(self, observation: Observation) -> ComputerAction | None:
        """Propose selection of the one authorized, currently unselected item."""
        target = self._target(observation.capture, selected=False)
        if target is None:
            return None
        return ComputerAction(action='click', frame_id=observation.frame_id, target=target.id)

    def ready(self, capture: Capture, *, selected: bool) -> bool:
        """Confirm the exact item's state using the selection grant's window checks."""
        return self._target(capture, selected=selected) is not None

    def allow(self, action, observation, prepared):
        if (action.action != 'click' or action.target is None or action.spatial
                or observation is None or action.frame_id != observation.frame_id
                or prepared.backend != 'native_uia_selection' or prepared.effect != 'unknown'
                or prepared.metadata.get('driver') != 'owned_native'
                or prepared.metadata.get('method') != 'UIA SelectionItemPattern.Select'
                or prepared.metadata.get('target_id') != action.target):
            return False

        capture = observation.capture
        target = self._target(capture, selected=False)
        if target is None or target.id != action.target or target != prepared.target:
            return False

        verify = prepared.verify

        def verify_selection(after):
            if after.scope != capture.scope:
                return False
            item = self._target(after, selected=True)
            if item is None or (item.id, item.container_id, item.automation_id) != (
                    target.id, target.container_id, target.automation_id):
                return False
            if verify(after) is VerificationEvidence.TARGET_SELECTED:
                return VerificationEvidence.TARGET_SELECTED
            return False

        # A normal click may also be confirmed by a window transition. This
        # grant only accepts positive selection evidence on the original root.
        prepared.verify = verify_selection
        prepared.metadata = {**prepared.metadata, 'verification': VerificationEvidence.TARGET_SELECTED.value,
                             'task_sha256': self.task_sha256}
        return True


def load_terminal_selection_grant(directory, handoff, binding):
    """Use the frozen parent admission, exact child task bytes and admitted root."""
    if (handoff.get('mode') != 'vision' or handoff.get('readback_only') is not True
            or handoff.get('target') is not None or handoff.get('child_run_id') != directory.name):
        return None
    sha = handoff.get('task_sha256')
    node = handoff.get('node_id')
    if (not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{64}', sha)
            or not isinstance(node, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,47}', node)):
        return None

    try:
        request = read_record(safe(directory / 'request.json'))
        if request['artifact_handoff'] != handoff or request['task_sha256'] != sha:
            return None
        parent = safe(request['parent_directory'])
        manifest = read_record(safe(parent / 'manifest.json'))
        admission = manifest['purpose_workflow']['computer_admissions'][node]
        if (manifest['run_id'] != handoff['run_id'] or manifest['run_id'] != parent.name
                or manifest['version'] != handoff['version'] or node not in manifest['schedule']
                or admission['task_sha256'] != sha or admission['readback_only'] is not True
                or admission['application'] != handoff['application']
                or admission.get('registration_sha256') != handoff.get('registration_sha256')
                or read_record(safe(parent / 'artifact-handoffs' / (node + '.json'))) != handoff):
            return None

        from flowcraft.computer.task_service import _task

        _, actual_sha, task = _task(directory / 'task.json', visual=True)
    except (Conflict, Denied, OSError, KeyError, TypeError, ValueError):
        return None

    check = task.interface_check
    if (actual_sha != sha or check is None or check.select_if_needed is not True
            or check.state != 'selected' or check.role != 'listitem'):
        return None
    return TerminalSelectionGrant(binding, check.label, sha)
