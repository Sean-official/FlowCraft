"""Thin local API for the business-plan canvas."""
from fastapi.responses import Response
from pydantic import Field, StrictBool, ValidationError

from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.computer.application_binding import ApplicationSelection
from flowcraft.computer.installed_apps import AppDiscoveryError
from flowcraft.desktop.workflow import DesktopPlan
from flowcraft.models.gateway import ModelError
from flowcraft.execution.control import BudgetExceeded
from flowcraft.models.schema import FrozenModel
from flowcraft.execution.failures import tagged


class GoalRequest(FrozenModel):
    goal: str = Field(min_length=2, max_length=2000)
    application: ApplicationSelection | None = None


class VersionRequest(FrozenModel):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')


class StartRequest(VersionRequest):
    launch_approved: StrictBool = False
    application_digest: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class EditRequest(FrozenModel):
    plan: DesktopPlan


def attach_desktop_routes(app, service, problem):
    def call(operation, *args):
        try: return operation(*args)
        except Denied as error: raise problem(403, error) from None
        except (ValidationError, ValueError) as error:
            raise problem(422, tagged(error, 'DESKTOP_PLAN_INVALID')) from None
        except (Conflict, Unsupported) as error:
            raise problem(409, error if getattr(error, 'user_failure_code', None) else tagged(error, 'DESKTOP_PLAN_CONFLICT')) from None
        except (ModelError, BudgetExceeded) as error: raise problem(409, error) from None
        except AppDiscoveryError as error:
            raise problem(503, tagged(error, 'APP_DISCOVERY_UNAVAILABLE')) from None

    @app.post('/api/desktop-workflows/resolve-application')
    def resolve(payload: ApplicationSelection):
        try: return service.resolve_application(payload)
        except Unsupported as error: raise problem(409, tagged(error, 'APPLICATION_UNSUPPORTED')) from None
        except Conflict as error: raise problem(409, tagged(error, 'APPLICATION_IN_USE')) from None
        except AppDiscoveryError as error: raise problem(503, tagged(error, 'APP_DISCOVERY_UNAVAILABLE')) from None
        except Denied as error: raise problem(403, error) from None

    @app.post('/api/desktop-workflows')
    def prepare(payload: GoalRequest):
        return call(service.prepare, payload.goal, payload.application)

    @app.get('/api/desktop-workflows/{run_id}')
    def status(run_id: str):
        return call(service.status, run_id)

    @app.post('/api/desktop-workflows/{run_id}/edit')
    def edit(run_id: str, payload: EditRequest):
        return call(service.edit, run_id, payload.plan)

    @app.post('/api/desktop-workflows/{run_id}/present')
    def present(run_id: str, payload: VersionRequest):
        return call(service.present, run_id, payload.version)

    @app.post('/api/desktop-workflows/{run_id}/run')
    def run(run_id: str, payload: StartRequest):
        return call(service.start, run_id, payload.version, payload.launch_approved, payload.application_digest)

    @app.post('/api/desktop-workflows/{run_id}/cancel')
    def cancel(run_id: str):
        return call(service.cancel, run_id)

    @app.get('/api/desktop-workflows/{run_id}/frames/{frame_id}')
    def frame(run_id: str, frame_id: str):
        return Response(call(service.frame, run_id, frame_id), media_type='image/png')

    @app.get('/api/desktop-workflows/{run_id}/output')
    def output(run_id: str):
        return call(service.output, run_id)
