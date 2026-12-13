"""Bridge explicitly admitted application capabilities into a goal environment."""
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass

from pydantic import BaseModel

from flowcraft.execution.file_policy import ReplayBlocked
from flowcraft.execution.routing import (ComputerFallback, PreferredCapability, RouteContext,
                                 SupervisedComputerFallback, execute_capability)
from flowcraft.records import json_digest as digest
from flowcraft.workflows.legacy.goal_executor import GoalContext, GoalObservation, GoalOperation


@dataclass(frozen=True)
class AdmittedApplicationOperation:
    """Created by a trusted host after the operator approves the exact plan and resource."""

    workflow_version: str
    node_id: str
    resource_key: str
    name: str
    description: str
    arguments: type[BaseModel]
    preferred: Callable[[GoalContext, BaseModel], PreferredCapability | None]
    verify: Callable[[dict], bool]
    fallback: Callable[[GoalContext, BaseModel, RouteContext],
                       ComputerFallback | SupervisedComputerFallback] | None = None
    artifacts: Callable[[dict], tuple[dict, ...]] | None = None

    @contextmanager
    def environment(self, context: GoalContext):
        if (context.version != self.workflow_version or context.node_id != self.node_id
                or not context.authorization.application):
            yield ()
            return
        yield (GoalOperation(self.name, self.description, self.arguments, self.dispatch,
                             'application', read_only=False),)

    def dispatch(self, context: GoalContext, args: BaseModel):
        preferred = self.preferred(context, args)
        route = RouteContext(
            run_id=context.run_id, node_id=context.operation_id, resource_key=self.resource_key,
            operation_digest=digest({'name': self.name, 'inputs': args.model_dump(mode='json')}),
            control=context.control, workflow_version=context.version,
        )
        outcome = execute_capability(
            route, preferred=preferred,
            cu=(lambda routed: self.fallback(context, args, routed)) if self.fallback else None,
            revalidate=self.verify,
        )
        if outcome.state != 'VERIFIED' or not self.verify(outcome.output):
            raise ReplayBlocked('应用结果需要核对，不能重新派发该子操作')
        return GoalObservation({'result': outcome.output, 'route_reason': outcome.reason},
                               backend=outcome.backend,
                               artifacts=self.artifacts(outcome.output) if self.artifacts else (),
                               route_reason=outcome.reason)
