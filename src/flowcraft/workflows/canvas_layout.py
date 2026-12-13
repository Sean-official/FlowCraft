"""Canvas positions and editing measurements shared by workflow versions."""
from pydantic import Field, field_validator

from flowcraft.models.schema import FrozenModel


class Position(FrozenModel):
    x: float = Field(ge=-100000, le=100000, allow_inf_nan=False)
    y: float = Field(ge=-100000, le=100000, allow_inf_nan=False)

    @field_validator('x', 'y')
    @classmethod
    def precision(cls, value):
        return round(value, 3)


class Viewport(Position):
    zoom: float = Field(ge=.1, le=4, allow_inf_nan=False)


class SubflowLayout(FrozenModel):
    """Group origin relative to its purpose card and steps relative to the group."""

    origin: Position
    positions: dict[str, Position] = Field(default_factory=dict, max_length=12)


class CanvasLayout(FrozenModel):
    positions: dict[str, Position] = Field(default_factory=dict, max_length=12)
    viewport: Viewport | None = None
    subflows: dict[str, SubflowLayout] = Field(default_factory=dict, max_length=12, exclude_if=lambda value: not value)


def _merge_positions(base: dict[str, Position], edited: dict[str, Position],
                     latest: dict[str, Position]) -> dict[str, Position]:
    merged = {name: point for name, point in latest.items() if name not in base or name in edited}
    merged.update((name, point) for name, point in edited.items() if point != base.get(name))
    return merged


def rebase_layout(base: CanvasLayout, edited: CanvasLayout, latest: CanvasLayout) -> CanvasLayout:
    """Apply the editor's layout changes to the most recent saved layout."""
    subflows = {name: group for name, group in latest.subflows.items()
                if name not in base.subflows or name in edited.subflows}
    for name, group in edited.subflows.items():
        before = base.subflows.get(name)
        if group == before:
            continue
        current = latest.subflows.get(name)
        origin = group.origin
        if current is not None and (before is None or group.origin == before.origin):
            origin = current.origin
        subflows[name] = group.model_copy(update={
            'origin': origin,
            'positions': _merge_positions(before.positions if before else {}, group.positions,
                                          current.positions if current else {}),
        })
    return latest.model_copy(update={
        'positions': _merge_positions(base.positions, edited.positions, latest.positions),
        'subflows': subflows,
        'viewport': edited.viewport if edited.viewport != base.viewport else latest.viewport,
    })


class EditingMetrics(FrozenModel):
    semantic_actions: int = Field(0, ge=0, le=1000000, strict=True)
    semantic_changes: int = Field(0, ge=0, le=10000000, strict=True)
    layout_actions: int = Field(0, ge=0, le=1000000, strict=True)
    viewport_actions: int = Field(0, ge=0, le=1000000, strict=True)
    active_edit_ms: int = Field(0, ge=0, le=2147483647, strict=True)
    event_count: int = Field(0, ge=0, le=1000000, strict=True)


def checked_layout(layout, spec):
    if not isinstance(layout, CanvasLayout):
        layout = CanvasLayout.model_validate(layout.model_dump(mode='json') if hasattr(layout, 'model_dump') else layout)
    if set(layout.positions) - {node.id for node in spec.nodes}:
        raise ValueError('Canvas layout references a missing node')
    subflows = {}
    for node in spec.nodes:
        graph = getattr(node, 'subflow', None)
        saved = layout.subflows.get(node.id)
        if graph is None or saved is None:
            continue
        positions = {step.id: saved.positions[step.id] for step in graph.nodes if step.id in saved.positions}
        subflows[node.id] = saved.model_copy(update={'positions': positions})
    # A merged layout can briefly contain positions for both replaced and new steps.
    return CanvasLayout.model_validate(layout.model_copy(update={'subflows': subflows}).model_dump(mode='json'))
