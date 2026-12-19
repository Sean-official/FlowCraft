"""Keep a decision only when a read-only refresh proves that one UIA button moved."""

from dataclasses import dataclass

from flowcraft.computer.control_query import scope_complete
from flowcraft.computer.protocol import ComputerAction
from flowcraft.records import json_digest


def _button(capture, target):
    private = capture.private
    if (
        not isinstance(private, dict)
        or private.get('scope_complete') is not True
        or not scope_complete(capture)
        or private.get('private_shell_namespace')
        or private.get('screenshot_only')
        or private.get('local_visual_reader') is not None
        or private.get('sensitive_observed')
        or any(item.sensitive for item in capture.controls)
    ):
        return None
    entry = private.get('entries', {}).get(target)
    if not entry or not entry.get('button_identity'):
        return None
    item = entry['control']
    info = entry['info']
    ancestors = info.get('ancestors', ())
    root = private['root_info']
    if (
        item.id != target
        or item.role != 'button'
        or not item.label
        or not item.enabled
        or not item.signature
        or not info.get('runtime_id')
        or info.get('pid') != capture.binding['pid']
        or info.get('sensitive_ancestor') is not False
        or 'invoke' not in item.intents
        or 'click' not in item.capabilities
        or root.get('class_name') in {'#32768', '#32770'}
        or root.get('state_target_counts', {}).get(('button', item.label)) != 1
        or not ancestors
        or ancestors[-1].get('hwnd') != capture.binding['hwnd']
        or any(
            parent.get('role') in {'menu', 'titlebar', 'menubar', 'menuitem'}
            or parent.get('role') == 'window'
            and parent.get('hwnd') != capture.binding['hwnd']
            for parent in ancestors
        )
    ):
        return None
    # Save no raw text, frames or UIA references while waiting for a fresh observation.
    peers = sorted((peer.id, peer.signature) for peer in capture.controls if peer.id != target)
    context = json_digest(
        [
            capture.binding,
            capture.scope,
            capture.geometry,
            capture.dpi,
            capture.width,
            capture.height,
            entry['button_identity'],
            item.id,
            item.label,
            item.intents,
            peers,
        ]
    )
    return item.bounds, context


@dataclass
class ButtonRecovery:
    """One local re-proposal per verified action. Never retain a frame, provider or approval."""

    pending: ComputerAction | None = None
    used: bool = False
    awaiting: tuple | None = None

    def after_refresh_change(self, session, old, action):
        # Called only on ObservationChanged from refresh(), never from act().
        new = getattr(session, 'current', None)
        if (
            self.used
            or action.action != 'click'
            or action.spatial
            or not action.target
            or old is None
            or new is None
            or session.closed
            or session.status.get('state') != 'ACTIVE'
            or old.session_id != session.session_id
            or new.session_id != session.session_id
            or action.frame_id != old.frame_id
        ):
            return
        before = _button(old.capture, action.target)
        if not before:
            return
        if new is old:
            # A live provider can detect drift during preparation, before the
            # refresh has captured a frame. Let the normal observer obtain it.
            self.awaiting = action, before, session.session_id
            return
        self._compare(action, before, new)

    def _compare(self, action, before, new):
        after = _button(new.capture, action.target)
        if action.frame_id == new.frame_id or not after or before[1] != after[1] or before[0] == after[0]:
            return
        self.pending = action.model_copy(update={'frame_id': new.frame_id})
        self.used = True

    def frame(self, session):
        current = getattr(session, 'current', None)
        if self.pending and current and current.frame_id == self.pending.frame_id:
            return current
        return None

    def take(self, session, observation, step):
        if self.awaiting:
            (action, before, owner), self.awaiting = self.awaiting, None
            if (
                session.current is observation
                and owner == observation.session_id == session.session_id
                and not session.closed
                and session.status.get('state') == 'ACTIVE'
            ):
                self._compare(action, before, observation)
        if self.pending is None:
            return None
        frame = self.frame(session)
        action, self.pending = self.pending, None
        if frame is not observation or session.status.get('state') != 'ACTIVE':
            return None
        session.control.check()
        session.event('host_button_relocated', {'step': step, 'frame_id': observation.frame_id})
        return action

    def verified_action(self):
        self.pending = None
        self.awaiting = None
        self.used = False
