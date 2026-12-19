"""User-authored conditions, separate from executable parameters and planner output."""

import re
from collections.abc import Mapping
from typing import Annotated, Literal

from pydantic import AfterValidator, Field, StrictInt, StrictStr

from flowcraft.models.schema import FrozenModel

_SENSITIVE = re.compile(
    r'(?i)(?:\b(?:sk|rk)-[\w-]{10,}|\b(?:gh[pousr]_|github_pat_|xox[baprs]-)[\w-]{8,}'
    r'|\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'
    r'|\b(?:api[_ -]?key|password|secret|token|authorization)\s*[:=]\s*\S+'
    r'|\bbearer\s+\S+|[0-9a-f]{48,}|\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b'
    r'|[a-z]:[\\/]|\\|(?:https?|file)://|(?:^|\s)\.{1,2}/|^/'
    r'|(?:^|\s)(?:[^\s/]+/)+[^\s/]+\.[a-z0-9]{1,10}(?:$|\s))'
)


def safe_goal_text(value: str) -> bool:
    return len(value) <= 128 and (not value or value.isprintable()) and not _SENSITIVE.search(value)


def _visible(text: str) -> str:
    if text.strip() != text or not safe_goal_text(text):
        raise ValueError('Use a short, readable business value')
    return text


GoalText = Annotated[StrictStr, Field(min_length=1, max_length=120), AfterValidator(_visible)]


class SumGoal(FrozenModel):
    kind: Literal['sum']
    column: GoalText


class FilterGoal(FrozenModel):
    kind: Literal['filter_eq']
    column: GoalText
    value: GoalText


class SelectionGoal(FrozenModel):
    kind: Literal['selection']
    path: tuple[GoalText | Annotated[StrictInt, Field(ge=0, le=2**31 - 1)], ...] = Field(
        min_length=1, max_length=16
    )


class MatchGoal(FrozenModel):
    kind: Literal['match_once']
    row_id: GoalText | None = Field(default=None, exclude_if=lambda value: value is None)


GoalCheck = Annotated[SumGoal | FilterGoal | SelectionGoal | MatchGoal, Field(discriminator='kind')]
GOAL_TOOLS = {
    'sum': 'data.transform',
    'filter_eq': 'data.transform',
    'selection': 'json.select',
    'match_once': 'data.join',
}


def describe_goal(goal: Mapping) -> str:
    kind = goal['kind']
    if kind == 'sum':
        label = f'按「{goal["column"]}」求和'
    elif kind == 'filter_eq':
        label = f'只保留「{goal["column"]}」等于「{goal["value"]}」的行'
    elif kind == 'selection':
        parts = [f'第 {p + 1} 项' if type(p) is int else f'「{p}」' for p in goal['path']]
        label = '提取 ' + ' › '.join(parts)
    else:
        label = '左表每行在右表恰好匹配一行'
        if goal.get('row_id'):
            label += f'，且「{goal["row_id"]}」非空且唯一'
    return label if len(label) <= 160 else label[:159] + '…'


def freeze_goal_checks(workflow, trace) -> dict[str, list[dict]]:
    """Address the original instruction by lowered step, including steps inside purpose cards."""
    authored = {}
    for node in workflow.nodes:
        subflow = getattr(node, 'subflow', None)
        if subflow:
            for step in subflow.nodes:
                if checks := getattr(step, 'goal_checks', ()):
                    authored[node.id, step.id] = checks
        elif checks := getattr(node, 'goal_checks', ()):
            authored[node.id, None] = checks
    if not authored:
        return {}
    result = {}
    for step_id, location in trace['steps'].items():
        origin = location['node'], location.get('step')
        if origin in authored:
            result[step_id] = [g.model_dump(mode='json') for g in authored.pop(origin)]
    if authored:
        raise ValueError('A business goal is missing its execution step')
    return result
