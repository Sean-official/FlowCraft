"""Editor validation for retained v3 workflow documents."""
from pydantic import Field, ValidationError

from flowcraft.workflows.definition import (
    BACKGROUND_ARTIFACT,
    BACKGROUND_ARTIFACT_TOOL,
    TOOLS,
    EdgeSpec,
    GoalNodeSpec,
    WorkflowNode,
    WorkflowSpec,
    validate_deliverables,
    workflow_format_error,
)


class EditorSpec(WorkflowSpec):
    allow_incomplete_goals = True
    name: str = Field(default='', max_length=120)
    nodes: tuple[WorkflowNode, ...] = Field(default=(), max_length=12)
    edges: tuple[EdgeSpec, ...] = Field(default=(), max_length=144)


def checked_editor(spec, *, allow_missing_inputs=False):
    try:
        spec = EditorSpec.model_validate(spec.model_dump(mode='json') if hasattr(spec, 'model_dump') else spec)
    except ValidationError as error:
        raise workflow_format_error(error) from None
    if len(spec.canonical_json.encode('utf-8')) > 40000:
        raise ValueError('Workflow definition is too large')
    if len({node.id for node in spec.nodes}) != len(spec.nodes):
        raise ValueError('Workflow node IDs must be unique')
    for node in spec.nodes:
        if isinstance(node, GoalNodeSpec):
            continue
        definition = BACKGROUND_ARTIFACT_TOOL if node.tool == BACKGROUND_ARTIFACT else TOOLS.get(node.tool)
        if definition is None:
            raise ValueError('Workflow tool is not registered')
        try:
            definition.inputs.model_validate(node.inputs)
        except ValidationError as error:
            if not allow_missing_inputs or any(
                issue['type'] != 'missing' or len(issue['loc']) != 1
                for issue in error.errors(include_input=False)
            ):
                raise
        for value in node.inputs.values():
            if isinstance(value, str) and len(value) > 2048:
                raise ValueError('Workflow input is too long')
            if isinstance(value, dict) and any(len(str(field)) > 64 for field in value.values()):
                raise ValueError('Workflow output reference is too long')
    if any(len(edge.source) > 48 or len(edge.target) > 48 for edge in spec.edges):
        raise ValueError('Workflow dependency ID is too long')
    validate_deliverables(spec)
    return spec
