"""Project the frozen purpose and delivery contracts into a task checklist."""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Literal

from flowcraft.workflows.definition import OutputRef, ResolvedDeliverable
from flowcraft.workflows.purpose.definition import PurposeNodeSpec, PurposeWorkflowSpec


@dataclass(frozen=True)
class TaskGoalRequirement:
    kind: Literal['completion', 'deliverable']
    name: str
    label: str
    source: OutputRef
    node_id: str
    file_backed: bool


def _label(text: str) -> str:
    compact = ' '.join(text.split())
    return compact if len(compact) <= 120 else compact[:119] + '…'


def task_goal_requirements(
    workflow: PurposeWorkflowSpec, frozen_purpose: Mapping, deliveries: Iterable[ResolvedDeliverable],
) -> tuple[TaskGoalRequirement, ...]:
    """Read the authored labels and use the frozen, lowered sources for verification."""
    trace = frozen_purpose['trace']['purposes']
    checks = []
    for card in workflow.nodes:
        if not isinstance(card, PurposeNodeSpec):
            continue
        for name, criterion in card.completion_criteria.items():
            source = OutputRef.model_validate(trace[card.id]['evidence'][name])
            checks.append(TaskGoalRequirement('completion', name, _label(criterion), source, card.id,
                                              file_backed=source.output == 'path'))

    authored_deliveries = {delivery.name: delivery.source.node for delivery in workflow.deliverables}
    checks.extend(TaskGoalRequirement('deliverable', delivery.name, _label(delivery.name), delivery.source,
                                      authored_deliveries[delivery.name], delivery.file_backed)
                  for delivery in deliveries)
    return tuple(checks)
