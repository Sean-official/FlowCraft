"""Request and response contracts for workflow authoring and run control."""
from typing import Annotated, Literal
import uuid

from pydantic import Field, StrictBool

from flowcraft.execution.control import RunOptions
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.canvas_layout import CanvasLayout, EditingMetrics
from flowcraft.workflows.legacy.goal_executor import GoalAuthorization
from flowcraft.workflows.legacy.v3_authoring import AuthoringSelection
from flowcraft.workflows.purpose.definition import PurposeWorkflowSpec
from flowcraft.workflows.purpose.planning import PurposePlanningIssue
from flowcraft.workspace.workflow_files import WorkflowFileRef


class SavedAuthoringRequest(AuthoringSelection):
    workflow_file: WorkflowFileRef | None = None


CatalogTool = Annotated[str, Field(pattern=r'^[a-z]+\.[a-z0-9_]{1,40}$')]


class PurposeAuthoringRequest(FrozenModel):
    workflow_file: WorkflowFileRef | None = None
    version: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')
    node_id: str | None = Field(default=None, max_length=48)
    instruction: str = Field(default='', max_length=2000)
    catalog_tools: tuple[CatalogTool, ...] = Field(default=(), max_length=8)


class PurposeRouteAlternative(FrozenModel):
    workflow: PurposeWorkflowSpec
    suggestion_id: str
    steps: tuple[str, ...]


class PurposeAuthoringResult(FrozenModel):
    workflow: PurposeWorkflowSpec | None
    workflow_file: WorkflowFileRef | None
    version: str | None
    suggestion_id: str | None
    node_id: str | None
    issue: PurposePlanningIssue | None
    alternative: PurposeRouteAlternative | None = Field(default=None, exclude_if=lambda value: value is None)


class ProjectCreateRequest(FrozenModel):
    """Start native folder selection without accepting a path or name."""


class WorkflowSelection(FrozenModel):
    workflow_file: WorkflowFileRef


class RunRequest(WorkflowSelection):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')
    request_id: uuid.UUID
    review_plan_changes: StrictBool = False
    pause_before: tuple[Annotated[str, Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}$')], ...] = Field(
        default=(), max_length=12)
    options: RunOptions = Field(default_factory=RunOptions)
    metrics: EditingMetrics = Field(default_factory=EditingMetrics)
    goal_authorization: GoalAuthorization | None = None
    computer_authorized: StrictBool = False
    browser_authorized: StrictBool = False
    browser_site_policy: str | None = Field(default=None, min_length=1, max_length=128, strict=True)
    browser_collection_model: str | None = Field(default=None, min_length=1, max_length=128, strict=True)
    browser_collection_mode: Literal['public_snapshot', 'public_interactive', 'isolated_fixture'] | None = None
    browser_collection_policy: str | None = Field(default=None, min_length=1, max_length=128, strict=True)
    allow_model_content: StrictBool = False
    content_model: str | None = Field(default=None, min_length=1, max_length=128, strict=True)
    content_scope: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class CancelRequest(FrozenModel):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')


class PauseRequest(FrozenModel):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')
    request_id: uuid.UUID


class PausedEditPreviewRequest(FrozenModel):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')
    checkpoint_id: str = Field(min_length=1, max_length=100)
    workflow: PurposeWorkflowSpec
    layout: CanvasLayout = Field(default_factory=CanvasLayout)


class PausedSuggestionRequest(PausedEditPreviewRequest):
    request_id: uuid.UUID
    local_only: StrictBool = False
    node_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}$')
    instruction: str = Field(min_length=1, max_length=2000)


class PausedEditRequest(PausedEditPreviewRequest):
    preview_digest: str = Field(pattern=r'^[0-9a-f]{64}$')
    request_id: uuid.UUID


class ApprovalRequest(FrozenModel):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')
    action_digest: str = Field(pattern=r'^[0-9a-f]{64}$')
    allowed: StrictBool
    decision_id: uuid.UUID


class BackgroundApprovalRequest(ApprovalRequest):
    node_id: str = Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}$')
    child_run_id: uuid.UUID


class ResumeRequest(FrozenModel):
    version: str = Field(pattern=r'^[0-9a-f]{64}$')
    checkpoint_id: str = Field(min_length=1, max_length=100)
    request_id: uuid.UUID
    retry_unsent_model: StrictBool = False
    retry_unknown_model: StrictBool = False
    expected_model_calls: int | None = Field(default=None, ge=1, strict=True)
    plan_choice: str | None = Field(default=None, min_length=1, max_length=1024, strict=True)
    plan_revision: int | None = Field(default=None, ge=0, strict=True)
