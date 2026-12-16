"""Host-defined evidence for ordinary commands such as opening a panel or dialog."""

from dataclasses import dataclass

from flowcraft.computer.task import Target, TaskExpectation, expectation_result, unique_target_matches
from flowcraft.computer.protocol import VerificationEvidence


@dataclass(frozen=True)
class ClickTransition:
    target: Target
    expect: TaskExpectation

    def __call__(self, before, clicked, after):
        if not unique_target_matches(before, self.target, clicked):
            return False
        if (
            expectation_result(before, self.expect) is False
            and expectation_result(after, self.expect) is True
        ):
            return VerificationEvidence.CONTROL_CONDITION_CHANGED
        return False
