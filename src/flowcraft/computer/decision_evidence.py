"""Choose the smallest authorized observation for a live computer decision."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from flowcraft.computer.control_query import scope_complete
from flowcraft.computer.protocol import action_schema


def control_schema(page):
    """Bind the response to this page. A control-only choice has no pixel arguments."""
    schema = action_schema()
    props = schema['properties']
    targets = []
    actions = {'blocked', 'finish', 'wait', 'wait_for', 'find_controls'}
    for item in page['controls']:
        page_offered = item.get('list_items', {}).get('next_page') is not None
        if page_offered:
            actions.add('inspect_list')
        if item['capabilities'] or page_offered:
            targets.append(item['id'])
            actions.update(key.partition('.')[0] for key in item['capabilities'])
    props['frame_id'] = {'type': 'string', 'enum': [page['frame_id']]}
    props['action']['enum'] = [name for name in props['action']['enum'] if name in actions]
    fields = ['action', 'frame_id', 'text', 'condition']
    if targets:
        fields.append('target')
        props['target'] = {'anyOf': [{'type': 'string', 'enum': targets}, {'type': 'null'}]}
    for name, extra in (('type_text', ('mode',)), ('press_key', ('key',)),
                        ('scroll', ('direction', 'amount')), ('drag', ('destination',)),
                        ('key_combo', ('shortcut',)), ('inspect_list', ('list_page',))):
        if name in actions:
            fields.extend(extra)
    schema['properties'] = {key: props[key] for key in fields}
    schema['required'] = fields
    return schema


def _has_semantic_target(controls):
    # Base the choice on the page actually sent, not off-page controls.
    return any(item['enabled'] and item['capabilities'] and (
        item['label'].strip() or item.get('value') or item.get('intents')
        or item.get('toggle_state') or item.get('expand_state')
        or item['focused'] and item['role'] in {'edit', 'document'}
    ) for item in controls)


@dataclass
class DecisionEvidence:
    """One optional visual clarification per verified action, inside the same budgets."""

    _eligible_frame: str | None = None
    _requested: bool = False
    _used: bool = False

    def choose(self, page, *, trusted: bool, screenshot_only: bool) -> Literal['controls', 'combined', 'screenshot']:
        self._eligible_frame = None
        requested, self._requested = self._requested, False
        if screenshot_only:
            return 'screenshot'
        if not trusted:
            return 'controls'
        if requested or not _has_semantic_target(page['controls']):
            self._used = True
            return 'combined'
        if not self._used:
            self._eligible_frame = page['frame_id']
        return 'controls'

    def request_image(self, session, observation, action, step, limit):
        """Only a verified, explicit lack of evidence can spend another decision."""
        if (action.action != 'blocked' or action.text != 'evidence_insufficient'
                or step >= limit or self._used or self._eligible_frame != observation.frame_id
                or action.frame_id != observation.frame_id or session.current is not observation
                or session.synthetic is not True or session.status.get('state') != 'ACTIVE'
                or not scope_complete(observation.capture)):
            return False
        session.control.check()
        budget = session.control.summary()
        if budget['model_calls'] >= budget['limits']['max_model_calls']:
            return False
        self._requested = True
        self._used = True
        session.event('agent_image_requested', {'step': step, 'frame_id': observation.frame_id})
        return True

    def verified_action(self):
        self._eligible_frame = None
        self._requested = self._used = False
