"""Local CU diagnostic labels. Never serialize a driver exception as a reason."""
from contextlib import contextmanager

from flowcraft.execution.file_policy import Conflict, Denied, Unsupported


DECISION_STAGES = {'observe', 'reobserve', 'refresh', 'action'}
ACTION_STAGES = {'before_input', 'dispatch', 'dispatch_receipt', 'effect_observation', 'effect_verification', 'ledger_commit'}
FAILURE_POINTS = {'owner', 'window_selection', 'window_geometry', 'window_render', 'hit_test', 'target_rebind'}


@contextmanager
def failure_point(point):
    """Preserve the innermost instrumented check, without changing its exception type."""
    try:
        yield
    except (Denied, Conflict, Unsupported) as error:
        if point in FAILURE_POINTS and not hasattr(error, 'cu_failure_point'):
            error.cu_failure_point = point
        raise


def diagnostic(stage, error):
    point = getattr(error, 'cu_failure_point', None)
    return {'stage': stage, **({'point': point} if isinstance(point, str) and point in FAILURE_POINTS else {})}


def project_diagnostic(value, stages):
    if not isinstance(value, dict):
        return None
    stage, point = value.get('stage'), value.get('point')
    if not isinstance(stage, str) or stage not in stages:
        return None
    return {'stage': stage, **({'point': point} if isinstance(point, str) and point in FAILURE_POINTS else {})}
