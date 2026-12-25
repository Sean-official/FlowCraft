"""Authoring model and deterministic lowering to the workflow executor."""
from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import re
from types import MappingProxyType
from typing import Annotated, Literal, TypeVar, get_args

from pydantic import (
    AfterValidator, Discriminator, Field, PlainSerializer, StrictStr, StringConstraints, Tag, ValidationError,
    model_validator,
)
from pydantic_core import PydanticCustomError

from flowcraft.execution.failures import tagged
from flowcraft.workflows.definition import (
    BACKGROUND_ARTIFACT,
    BACKGROUND_ARTIFACT_TOOL,
    CONTENT_PROCESS,
    FIXED_FILE_KINDS,
    FIXED_SOURCE_PARAMETER_RULES,
    fixed_file_input_kind,
    fixed_source_accepts,
    MANAGED_TARGET_TOOLS,
    MAX_CONTENT_MATERIALS,
    TOOLS,
    ContentAgentSpec,
    ContentInstruction,
    ContentMaterial,
    ContentMaterialSpec,
    ContentOutputSpec,
    ContentProcessInputs,
    DeliverableSpec,
    EdgeSpec,
    NodeName,
    NodeSpec,
    OperationParameterRules,
    OutputRef,
    ToolDefinition,
    WorkspaceFileInput,
    WorkflowInvalid,
    WorkflowSpec,
)
from flowcraft.artifacts.formats import FILE_FORMATS, OUTPUT_FORMATS, ContentKind
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.purpose.goal_contracts import GOAL_TOOLS, GoalCheck


K = TypeVar('K')
V = TypeVar('V')
AUTHORED_WORKFLOW_VERSION = 5
FrozenMap = Annotated[Mapping[K, V], AfterValidator(MappingProxyType), PlainSerializer(dict)]
PortKind = Literal['text', 'table', 'image', 'json', 'file', 'path', 'sha256', 'integer',
                   'directory', 'url', 'filename_pattern']
OutputName = Annotated[StrictStr, Field(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}(?:\.(?:path|sha256|size))?$')]
Location = tuple[str | int, ...]
_PATH_KINDS = frozenset((*get_args(ContentKind), 'path'))


AuthoredValue = StrictStr | WorkspaceFileInput


class PurposeOutputRef(OutputRef):
    node: NodeName
    output: OutputName


class InputRef(FrozenModel):
    node: NodeName
    input: NodeName


class DataBinding(FrozenModel):
    source: PurposeOutputRef
    target: InputRef


class SequenceEdge(EdgeSpec):
    source: NodeName
    target: NodeName


class PurposeDeliverable(DeliverableSpec):
    source: PurposeOutputRef


class FixedNodeSpec(NodeSpec):
    id: NodeName
    name: StrictStr | None = Field(default=None, max_length=120, exclude_if=lambda value: not value)
    goal: StrictStr | None = Field(default=None, max_length=4000, exclude_if=lambda value: not value)
    # A visible, editable preset in the run dialog. Only the run's submitted
    # pause_before list is authoritative, and no approval is granted here.
    suggest_pause_before: bool = Field(default=False, strict=True, exclude_if=lambda value: not value)
    goal_checks: tuple[GoalCheck, ...] = Field(default=(), max_length=2, exclude_if=lambda value: not value)
    inputs: FrozenMap[NodeName, AuthoredValue] = Field(default_factory=lambda: MappingProxyType({}))

    @model_validator(mode='after')
    def validate_goal_checks(self):
        kinds = {g.kind for g in self.goal_checks}
        if len(kinds) != len(self.goal_checks) or any(GOAL_TOOLS[k] != self.tool for k in kinds):
            raise ValueError('Each goal must apply to this tool and may only be declared once')
        return self


class ComputerOutputSpec(FrozenModel):
    kind: ContentKind
    format: Annotated[StrictStr, Field(pattern=r'^[a-z][a-z0-9]{0,11}$')] | None = Field(
        default=None, exclude_if=lambda value: value is None)


class ComputerNodeSpec(FrozenModel):
    id: NodeName
    kind: Literal['computer']
    capability: StrictStr = Field(max_length=120)
    task: StrictStr = Field(max_length=4000)
    verify_observation: Literal['video_content'] | None = Field(default=None, exclude_if=lambda value: value is None)
    inputs: FrozenMap[NodeName, AuthoredValue] = Field(default_factory=lambda: MappingProxyType({}))
    output: ComputerOutputSpec


class ContentInputSpec(ContentMaterialSpec):
    value: WorkspaceFileInput | None = Field(default=None, exclude_if=lambda value: value is None)


class ContentNodeSpec(FrozenModel):
    id: NodeName
    kind: Literal['content']
    instruction: ContentInstruction = ''
    inputs: FrozenMap[NodeName, ContentInputSpec] = Field(default_factory=lambda: MappingProxyType({}),
                                                          max_length=MAX_CONTENT_MATERIALS)
    output: ContentOutputSpec
    agent: ContentAgentSpec | None = Field(default=None, exclude_if=lambda value: value is None)


def _node_type(value):
    return value.get('kind', 'fixed') if isinstance(value, Mapping) else getattr(value, 'kind', 'fixed')


FixedStep = Annotated[FixedNodeSpec, Tag('fixed')]
ComputerStep = Annotated[ComputerNodeSpec, Tag('computer')]
ContentStep = Annotated[ContentNodeSpec, Tag('content')]
ExecutionStep = FixedNodeSpec | ComputerNodeSpec | ContentNodeSpec
SubflowStep = Annotated[FixedStep | ComputerStep | ContentStep, Discriminator(_node_type)]


class PurposeInputMap(InputRef):
    port: NodeName


class PurposeSubflow(FrozenModel):
    nodes: tuple[SubflowStep, ...] = Field(default=(), max_length=12)
    bindings: tuple[DataBinding, ...] = ()
    order: tuple[SequenceEdge, ...] = ()
    input_map: tuple[PurposeInputMap, ...] = ()
    output_map: FrozenMap[NodeName, PurposeOutputRef] = Field(default_factory=lambda: MappingProxyType({}))
    evidence: FrozenMap[NodeName, PurposeOutputRef] = Field(default_factory=lambda: MappingProxyType({}))
    # Used when the planner folds already-authored steps into a result card.
    source_positions: FrozenMap[NodeName, Annotated[int, Field(strict=True, ge=0, lt=12)]] = Field(
        default_factory=lambda: MappingProxyType({}), max_length=12, exclude_if=lambda value: not value)


class PurposePort(FrozenModel):
    kind: PortKind
    label: Annotated[str, StringConstraints(strict=True, strip_whitespace=True, max_length=120)] | None = Field(
        default=None, exclude_if=lambda value: not value)


class PurposeInput(PurposePort):
    value: AuthoredValue | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def configured(self) -> bool:
        return self.value is not None and (
            not isinstance(self.value, str) or bool(self.value.strip()) or self.kind == 'directory'
        )


class PurposeContract(FrozenModel):
    purpose: StrictStr
    inputs: FrozenMap[NodeName, PortKind]
    outputs: FrozenMap[NodeName, PortKind]
    completion: FrozenMap[NodeName, StrictStr]


class PurposeNodeSpec(FrozenModel):
    id: NodeName
    kind: Literal['purpose']
    name: StrictStr = Field(max_length=120)
    purpose: StrictStr = Field(max_length=4000)
    inputs: FrozenMap[NodeName, PurposeInput] = Field(default_factory=lambda: MappingProxyType({}))
    outputs: FrozenMap[NodeName, PurposePort] = Field(default_factory=lambda: MappingProxyType({}))
    completion: FrozenMap[NodeName, Annotated[StrictStr, Field(max_length=4000)]] = Field(
        default_factory=lambda: MappingProxyType({}))
    subflow: PurposeSubflow | None = Field(default=None, exclude_if=lambda value: value is None)
    review: PurposeContract | None = Field(default=None, exclude_if=lambda value: value is None)

    @property
    def contract(self) -> PurposeContract:
        return purpose_contract(self)

    @property
    def completion_criteria(self) -> dict[str, str]:
        # Earlier editors could save an empty default check. Keep it in the authored file.
        return {name: text for name, text in self.completion.items() if text.strip()}


PurposeNode = ExecutionStep | PurposeNodeSpec
AuthorNode = Annotated[FixedStep | ComputerStep | ContentStep | Annotated[PurposeNodeSpec, Tag('purpose')],
                       Discriminator(_node_type)]


class PurposeWorkflowSpec(FrozenModel):
    schema_version: Literal[4, 5]
    name: StrictStr = Field(min_length=1, max_length=120)
    nodes: tuple[AuthorNode, ...] = Field(default=(), max_length=12)
    bindings: tuple[DataBinding, ...] = ()
    order: tuple[SequenceEdge, ...] = ()
    deliverables: tuple[PurposeDeliverable, ...] = ()

    @property
    def canonical_json(self) -> str:
        return json.dumps(self.model_dump(mode='json'), ensure_ascii=False, sort_keys=True, separators=(',', ':'))

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.canonical_json.encode('utf-8')).hexdigest()


class PurposeWorkflowInvalid(WorkflowInvalid):
    """A locally authored validation error with an address in the authoring graph."""

    def __init__(self, code: str, message: str, location: Location, node_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.location = location
        self.node_id = node_id
        failure = ('INVALID_DELIVERABLES' if location[:1] == ('deliverables',) else
                   {'VERSION': 'WORKFLOW_VERSION_RETIRED', 'REFERENCE': 'INVALID_REFERENCE'}.get(code, 'INVALID_WORKFLOW'))
        tagged(self, failure, field=next((v for v in reversed(location) if isinstance(v, str)), None),
               node_id=node_id)


def purpose_contract(card: PurposeNodeSpec) -> PurposeContract:
    return PurposeContract(purpose=card.purpose, inputs={name: port.kind for name, port in card.inputs.items()},
                           outputs={name: port.kind for name, port in card.outputs.items()},
                           completion=card.completion)


def purpose_needs_review(card: PurposeNodeSpec) -> bool:
    return card.subflow is not None and card.review != purpose_contract(card)


def _parse(value) -> PurposeWorkflowSpec:
    try:
        workflow = value if isinstance(value, PurposeWorkflowSpec) else PurposeWorkflowSpec.model_validate(value)
    except ValidationError as error:
        detail = error.errors(include_input=False, include_context=False, include_url=False)[0]
        location = []
        for part in detail['loc']:
            if (part in {'fixed', 'computer', 'content', 'purpose'} and len(location) >= 2
                    and location[-2] == 'nodes' and isinstance(location[-1], int)):
                continue
            location.append(part)
        node_id = None
        raw_nodes = value.get('nodes') if isinstance(value, Mapping) else None
        if (isinstance(raw_nodes, (list, tuple)) and len(location) >= 2 and location[0] == 'nodes'
                and isinstance(location[1], int) and location[1] < len(raw_nodes)):
            raw = raw_nodes[location[1]]
            if isinstance(raw, Mapping) and isinstance(raw.get('id'), str):
                node_id = raw['id']
        code = 'VERSION' if location == ['schema_version'] else 'FORMAT'
        raise PurposeWorkflowInvalid(code, 'Invalid workflow authoring fields', tuple(location), node_id) from None
    if workflow.schema_version != AUTHORED_WORKFLOW_VERSION:
        raise PurposeWorkflowInvalid('VERSION', 'Workflow authoring format is retired', ('schema_version',))
    return workflow


def _definition(node: FixedNodeSpec | ComputerNodeSpec) -> ToolDefinition:
    return BACKGROUND_ARTIFACT_TOOL if isinstance(node, ComputerNodeSpec) else TOOLS[node.tool]


def file_input_fingerprints(tool: str) -> dict[str, str]:
    """Map business file inputs to the executor's companion fields."""
    if tool == 'archive.verify':
        return {'path': 'archive_sha256', 'source': 'expected_sha256'}
    if tool in {'file.inspect', 'file.verify', 'text.read'}:
        return {'path': 'expected_sha256'}
    definition = BACKGROUND_ARTIFACT_TOOL if tool == BACKGROUND_ARTIFACT else TOOLS[tool]
    return {path: digest for path in definition.input_types
            if (digest := 'expected_sha256' if path == 'source' else
                'second_sha256' if path == 'second_source' else path + '_sha256') in definition.input_types
            and definition.input_types[path] == 'path' and definition.input_types[digest] == 'sha256'}


def authored_input_types(tool: str) -> dict[str, PortKind]:
    definition = BACKGROUND_ARTIFACT_TOOL if tool == BACKGROUND_ARTIFACT else TOOLS[tool]
    fingerprints = file_input_fingerprints(tool)
    return {name: fixed_file_input_kind(tool, name) or kind
            for name, kind in definition.input_types.items() if name not in fingerprints.values()}


def _step_tool(node: ExecutionStep) -> str:
    if isinstance(node, ComputerNodeSpec):
        return BACKGROUND_ARTIFACT
    return CONTENT_PROCESS if isinstance(node, ContentNodeSpec) else node.tool


def _input_kind(node: PurposeNode, name: str) -> PortKind | None:
    if isinstance(node, (PurposeNodeSpec, ContentNodeSpec)):
        port = node.inputs.get(name)
        return port.kind if port is not None else None
    return authored_input_types(_step_tool(node)).get(name)


def purpose_output_kind(node: PurposeNode, name: str) -> PortKind | None:
    if isinstance(node, PurposeNodeSpec):
        declaration = node.outputs.get(name)
        return declaration.kind if declaration is not None else None
    if name == 'path':
        return node.output.kind if isinstance(node, (ComputerNodeSpec, ContentNodeSpec)) else FIXED_FILE_KINDS.get(node.tool, 'file')
    return None


def _compatible(sender: PortKind, receiver: PortKind, *, fixed_receiver: bool) -> bool:
    if sender == receiver:
        return True
    if receiver in {'file', 'path'}:
        return sender in _PATH_KINDS
    return fixed_receiver and sender in {'file', 'path'} and receiver in _PATH_KINDS


def _takes_ref(node: ExecutionStep, name: str) -> bool:
    if isinstance(node, ContentNodeSpec):
        return True
    return _accepts_output_ref(_definition(node), name)


def _accepts_output_ref(definition: ToolDefinition, name: str) -> bool:
    annotation = definition.inputs.model_fields[name].annotation
    return annotation is OutputRef or OutputRef in get_args(annotation)


def operation_reference_inputs(tool: str) -> tuple[str, ...]:
    definition = BACKGROUND_ARTIFACT_TOOL if tool == BACKGROUND_ARTIFACT else TOOLS[tool]
    return tuple(name for name in authored_input_types(tool) if _accepts_output_ref(definition, name))


def _schedule(nodes, edges) -> tuple[str, ...]:
    parents = {name: set() for name in nodes}
    for source, target in edges:
        parents[target].add(source)
    result = []
    placed = set()
    while len(result) < len(parents):
        next_node = next((n for n, preds in parents.items() if n not in placed and preds <= placed), None)
        if next_node is None:
            break
        result.append(next_node)
        placed.add(next_node)
    return tuple(result)


class _Scope:
    def __init__(self, graph: PurposeWorkflowSpec | PurposeSubflow, location: Location = (),
                 owner: str | None = None, *, editable: bool = False):
        self.location = location
        self.owner = owner
        self.editable = editable
        self.nodes = {}
        self.positions = {}
        identifiers = set()
        for index, node in enumerate(graph.nodes):
            if node.id.casefold() in identifiers or node.id in {'START', 'END'}:
                self.fail('NODE_ID', 'Node IDs must be unique and cannot use reserved names',
                          ('nodes', index, 'id'), node.id)
            identifiers.add(node.id.casefold())
            self.nodes[node.id] = node
            self.positions[node.id] = index
            if isinstance(node, PurposeNodeSpec):
                self.check_names(node)
            else:
                self.check_step(node)

        self.bindings = {}
        self.edges = {}
        for index, binding in enumerate(graph.bindings):
            source, target = binding.source, binding.target
            slot = (target.node, target.input)
            path = ('bindings', index)
            actual = self.source(source, (*path, 'source'), target.node)
            consumer, expected = self.target(slot, (*path, 'target'))
            if slot in self.bindings or self.literal(consumer, target.input) is not None:
                self.fail('REFERENCE', 'Each input can have only one source', (*path, 'target'), target.node)
            self.compatibility(actual, consumer, expected, target.input, (*path, 'target'), reference=True)
            self.bindings[slot] = source
            self.edges[source.node, target.node] = None

        manual = set()
        for index, edge in enumerate(graph.order):
            pair = (edge.source, edge.target)
            if edge.source == edge.target or any(node not in self.nodes for node in pair) or pair in manual:
                self.fail('ORDER', 'Manual order must connect distinct in-scope nodes only once',
                          ('order', index), edge.target)
            manual.add(pair)
            self.edges[pair] = None
        ordered = _schedule(self.nodes, self.edges)
        if len(ordered) != len(self.nodes):
            blocked = next(node for node in self.nodes if node not in ordered)
            self.fail('CYCLE', 'Data bindings and manual order must be acyclic', self.position(blocked, 'id'), blocked)

    def position(self, node: str, *path) -> Location:
        return ('nodes', self.positions[node], *path)

    def fail(self, code, message, path, node=None):
        raise PurposeWorkflowInvalid(code, message, (*self.location, *path), self.owner or node)

    def check_names(self, card: PurposeNodeSpec):
        for field in ('inputs', 'outputs', 'completion'):
            seen = set()
            for key in getattr(card, field):
                folded = key.casefold()
                if folded in seen:
                    self.fail('PORT_ID', 'Port and criterion IDs must be unique regardless of capitalization',
                              self.position(card.id, field, key), card.id)
                seen.add(folded)
        for field in ('inputs', 'outputs'):
            for key, port in getattr(card, field).items():
                if port.kind == 'sha256':
                    self.fail('PORT_TYPE', 'File fingerprints are carried by the file reference',
                              self.position(card.id, field, key, 'kind'), card.id)
        for key, port in card.inputs.items():
            if isinstance(port.value, WorkspaceFileInput) and port.kind not in _PATH_KINDS:
                self.fail('INPUT', 'Select a workspace file only for a file input',
                          self.position(card.id, 'inputs', key, 'value'), card.id)

    def check_step(self, node: ExecutionStep):
        if isinstance(node, ContentNodeSpec):
            return
        if isinstance(node, FixedNodeSpec) and node.tool not in TOOLS:
            self.fail('TOOL', 'Unknown application operation', self.position(node.id, 'tool'), node.id)
        tool = _step_tool(node)
        fields = authored_input_types(tool)
        for key in node.inputs:
            if key not in fields:
                self.fail('INPUT', 'Unknown operation input', self.position(node.id, 'inputs', key), node.id)
            if isinstance(node.inputs[key], WorkspaceFileInput) and key not in file_input_fingerprints(tool):
                self.fail('INPUT', 'Select a workspace file only for a file input',
                          self.position(node.id, 'inputs', key), node.id)
        if isinstance(node, ComputerNodeSpec):
            output = node.output
            if output.format and output.format not in OUTPUT_FORMATS.get(output.kind, FILE_FORMATS):
                self.fail('OUTPUT', 'Output format must match its declared content type',
                          self.position(node.id, 'output', 'format'), node.id)

    def source(self, source: OutputRef, path: Location, node_id=None):
        producer = self.nodes.get(source.node)
        if producer is None:
            self.fail('REFERENCE', 'Source node must belong to this graph', path, node_id or source.node)
        actual = purpose_output_kind(producer, source.output)
        retired = '.' in source.output or (not isinstance(producer, PurposeNodeSpec) and source.output in {'sha256', 'size'})
        if actual is None and (retired or not self.editable):
            self.fail('REFERENCE', 'Expected an existing output port', path, node_id or source.node)
        return actual

    def target(self, slot, path: Location):
        node, name = slot
        consumer = self.nodes.get(node)
        if consumer is None:
            self.fail('REFERENCE', 'Target node must belong to this graph', path, node)
        expected = _input_kind(consumer, name)
        retired = isinstance(consumer, (FixedNodeSpec, ComputerNodeSpec)) and name in file_input_fingerprints(
            _step_tool(consumer)).values()
        if expected is None and (retired or not self.editable):
            self.fail('REFERENCE', 'Expected an existing input port', path, node)
        return consumer, expected

    @staticmethod
    def literal(node: PurposeNode, name: str) -> AuthoredValue | None:
        port = node.inputs.get(name)
        return port.value if isinstance(port, (PurposeInput, ContentInputSpec)) else port

    def literals(self, node: ExecutionStep):
        return {name: value for name in node.inputs if (value := self.literal(node, name)) is not None}

    def compatibility(self, actual, consumer, expected, name, path, *, reference=False):
        if self.editable:
            return
        step = not isinstance(consumer, PurposeNodeSpec)
        alternative = (isinstance(consumer, FixedNodeSpec) and fixed_file_input_kind(consumer.tool, name)
                       and fixed_source_accepts(consumer.tool, actual, expected))
        if not alternative and not _compatible(actual, expected, fixed_receiver=step):
            self.fail('REFERENCE', 'Output and input types do not match', path, consumer.id)
        if step and reference and not _takes_ref(consumer, name):
            self.fail('REFERENCE', 'This operation input requires a literal value', path, consumer.id)


def _check_step_ready(node: FixedNodeSpec | ComputerNodeSpec, assigned, scope: _Scope, *, external=frozenset()):
    supplied = assigned.keys() | external
    if isinstance(node, ComputerNodeSpec):
        for field in ('capability', 'task'):
            if not getattr(node, field).strip():
                scope.fail('INPUT_MISSING', 'Select a capability and describe its interface task',
                           scope.position(node.id, field), node.id)
    for name, field in _definition(node).inputs.model_fields.items():
        if name not in supplied and field.is_required():
            scope.fail('INPUT_MISSING', 'Required operation input is missing',
                       scope.position(node.id, 'inputs', name), node.id)
        value = assigned.get(name)
        if not isinstance(value, str):
            continue
        kind = _input_kind(node, name)
        edit_literal = _step_tool(node) in {'text.edit', 'text.edit_preview'} and name in {'body','find','before','after'}
        edit_literal |= _step_tool(node) == 'docx.update_text' and name in {'find', 'replacement'}
        if not value.strip() and kind != 'directory' and not edit_literal:
            scope.fail('INPUT_MISSING', 'Required operation input is empty',
                       scope.position(node.id, 'inputs', name), node.id)
        if field.annotation is OutputRef:
            scope.fail('REFERENCE', 'This operation input needs an upstream output',
                       scope.position(node.id, 'inputs', name), node.id)


@dataclass(frozen=True)
class _CardGraph:
    scope: _Scope
    input_map: dict[tuple[str, str], str]


def _card_graph(card: PurposeNodeSpec, position: Location, *, complete: bool,
                bound_inputs: Mapping[str, tuple[PortKind, OutputRef]] | None = None) -> _CardGraph | None:
    if complete and not card.purpose.strip():
        raise PurposeWorkflowInvalid('PURPOSE_INCOMPLETE', 'Describe the purpose card result',
                                     (*position, 'purpose'), card.id)
    subflow = card.subflow
    if subflow is None:
        if complete:
            raise PurposeWorkflowInvalid('PURPOSE_UNEXPANDED', 'Purpose card needs its execution steps',
                                         (*position, 'subflow'), card.id)
        return None
    scope = _Scope(subflow, (*position, 'subflow'), card.id, editable=not complete)
    bound_inputs = bound_inputs or {}
    input_map = {}
    for index, entry in enumerate(subflow.input_map):
        path = ('input_map', index)
        slot = (entry.node, entry.input)
        step, expected = scope.target(slot, path)
        port = card.inputs.get(entry.port)
        if port is None and complete:
            scope.fail('REFERENCE', 'Mapped input must name a declared purpose port', (*path, 'port'))
        if slot in input_map or slot in scope.bindings or scope.literal(step, entry.input) is not None:
            scope.fail('REFERENCE', 'Each operation input can have only one source', path)
        if port is not None:
            bound = bound_inputs.get(entry.port)
            actual = bound[0] if bound is not None else port.kind
            scope.compatibility(actual, step, expected, entry.input, path, reference=bound is not None)
        input_map[slot] = entry.port

    for port, reference in subflow.output_map.items():
        path = ('output_map', port)
        declaration = card.outputs.get(port)
        if declaration is None and complete:
            scope.fail('REFERENCE', 'Mapped output must name a declared purpose port', path)
        actual = scope.source(reference, path)
        if complete and not _compatible(actual, declaration.kind, fixed_receiver=False):
            scope.fail('REFERENCE', 'Mapped output does not match the purpose port type', path)
    criteria = card.completion_criteria
    for criterion, reference in subflow.evidence.items():
        path = ('evidence', criterion)
        if criterion not in card.completion and complete:
            scope.fail('REFERENCE', 'Evidence must name an existing purpose criterion', path)
        if criterion in card.completion and criterion not in criteria:
            continue
        scope.source(reference, path)

    if complete:
        if not scope.nodes:
            scope.fail('PURPOSE_UNEXPANDED', 'Purpose card needs at least one execution step', ('nodes',))
        for name in card.inputs:
            if name not in input_map.values():
                scope.fail('INPUT_MISSING', 'Purpose input needs a use inside the card', ('input_map', name))
        for name in card.outputs:
            if name not in subflow.output_map:
                scope.fail('OUTPUT_MISSING', 'Purpose output needs an internal producer', ('output_map', name))
        for name in criteria:
            if name not in subflow.evidence:
                scope.fail('EVIDENCE_MISSING', 'Completion criterion needs an evidence source', ('evidence', name))
        for step in scope.nodes.values():
            assigned = scope.literals(step)
            assigned.update({name: ref for (node, name), ref in scope.bindings.items() if node == step.id})
            reference_kinds = {}
            external = set()
            for (node, name), port in input_map.items():
                if node != step.id:
                    continue
                declaration = card.inputs[port]
                if port in bound_inputs:
                    reference_kinds[name], assigned[name] = bound_inputs[port]
                elif declaration.configured:
                    assigned[name] = declaration.value
                else:
                    external.add(name)
            _arguments(step, assigned, scope, external=external, reference_kinds=reference_kinds)
    return _CardGraph(scope, input_map)


def validate_subflow(card: PurposeNodeSpec, *, complete: bool = True) -> PurposeSubflow | None:
    """Validate one card's local graph independently of other cards and adoption."""
    _card_graph(card, (), complete=complete)
    return card.subflow


def validate_candidate_subflow(workflow: PurposeWorkflowSpec, card: PurposeNodeSpec) -> None:
    """Validate the candidate's local graph and connected ports before presenting it."""
    selected = workflow.model_copy(update={
        'nodes': tuple(card if node.id == card.id else node for node in workflow.nodes),
        'bindings': tuple(binding for binding in workflow.bindings
                          if card.id in (binding.source.node, binding.target.node)),
        'order': (),
    })
    outer = _Scope(selected)
    bound = {name: (purpose_output_kind(outer.nodes[ref.node], ref.output), ref)
             for (node, name), ref in outer.bindings.items() if node == card.id}
    graph = _card_graph(card, (), complete=True, bound_inputs=bound)
    for index, binding in enumerate(workflow.bindings):
        if binding.source.node == card.id:
            reference = card.subflow.output_map[binding.source.output]
            actual = purpose_output_kind(graph.scope.nodes[reference.node], reference.output)
            target = binding.target
            receiver = outer.nodes[target.node]
            outer.compatibility(actual, receiver, _input_kind(receiver, target.input), target.input,
                                ('bindings', index, 'target'), reference=True)
    for index, deliverable in enumerate(workflow.deliverables):
        if deliverable.source.node == card.id:
            outer.source(deliverable.source, ('deliverables', index, 'source'))


def _inspect(workflow: PurposeWorkflowSpec, *, complete: bool):
    outer = _Scope(workflow, editable=not complete)
    cards = {}
    for node in workflow.nodes:
        if isinstance(node, PurposeNodeSpec):
            position = outer.position(node.id)
            cards[node.id] = _card_graph(node, position, complete=complete)
            if complete and purpose_needs_review(node):
                outer.fail('PURPOSE_REVIEW_REQUIRED', 'Confirm the steps for the current purpose contract',
                           (*position, 'review'), node.id)

    names = set()
    for index, deliverable in enumerate(workflow.deliverables):
        if deliverable.name in names:
            outer.fail('DELIVERABLE', 'Deliverable names must be unique', ('deliverables', index, 'name'))
        names.add(deliverable.name)
        outer.source(deliverable.source, ('deliverables', index, 'source'))
    return outer, cards


def validate_purpose_editor(value: PurposeWorkflowSpec | Mapping) -> PurposeWorkflowSpec:
    """Validate editable graph structure while preserving unfinished or stale port configuration."""
    workflow = _parse(value)
    _inspect(workflow, complete=False)
    return workflow


def validate_execution_candidate(workflow: PurposeWorkflowSpec) -> None:
    """Apply execution constraints while allowing a user to select required project files later."""
    scope, cards = _inspect(workflow, complete=True)
    if sum(len(cards[node.id].scope.nodes) if node.id in cards else 1 for node in workflow.nodes) > 12:
        scope.fail('EXECUTION_SIZE', 'Expanded workflow exceeds the executor node limit', ('nodes',))
    for node in workflow.nodes:
        if isinstance(node, PurposeNodeSpec):
            validate_candidate_subflow(workflow, node)
            continue
        assigned = scope.literals(node)
        assigned.update({name: reference for (target, name), reference in scope.bindings.items() if target == node.id})
        if isinstance(node, ContentNodeSpec):
            pending_files = node.inputs.keys() - assigned.keys()
        else:
            fields = _definition(node).inputs.model_fields
            pending_files = {name for name, companion in file_input_fingerprints(_step_tool(node)).items()
                             if name not in assigned and (fields[name].is_required() or fields[companion].is_required())}
        _arguments(node, assigned, scope, external=pending_files)


def _child_ids(outer: _Scope, cards: Mapping[str, _CardGraph]) -> dict[tuple[str, str], str]:
    used = {node.casefold() for node in outer.nodes}
    result = {}
    # Reserve original flat IDs first: a legacy qualified name may happen
    # to match one of them and must resolve the collision as it did before.
    for parent in sorted(cards, key=str.casefold):
        positions = outer.nodes[parent].subflow.source_positions
        for child in sorted(positions.keys() & cards[parent].scope.nodes.keys(), key=str.casefold):
            if child.casefold() not in used:
                result[parent, child] = child
                used.add(child.casefold())
    for parent in sorted(cards, key=str.casefold):
        for child in sorted(cards[parent].scope.nodes, key=str.casefold):
            if (parent, child) in result:
                continue
            full = f'{parent}__{child}'
            candidate = full[:48]
            counter = 1
            while candidate.casefold() in used:
                counter += 1
                suffix = f'_{counter}'
                candidate = full[:48 - len(suffix)] + suffix
            used.add(candidate.casefold())
            result[parent, child] = candidate
    return result


def _source_order(outer, cards, child_ids, producers):
    """Restore interleaved flat steps when the stored positions still describe this graph."""
    unslotted = []
    positioned = {}
    for owner, node in outer.nodes.items():
        if owner not in cards:
            unslotted.append((owner, (owner,)))
            continue
        local = cards[owner].scope.nodes
        positions = node.subflow.source_positions
        if not positions:
            # Pre-existing cards occupied one top-level position before grouping.
            unslotted.append((owner, tuple(child_ids[owner, step] for step in local)))
            continue
        if positions.keys() != local.keys():
            return producers
        indices = [positions[step] for step in local]
        if indices != sorted(set(indices)) or any(index in positioned for index in indices):
            return producers
        for step, index in zip(local, indices):
            positioned[index] = owner, (child_ids[owner, step],)
    if not positioned or max(positioned) >= len(unslotted) + len(positioned):
        return producers
    remaining = iter(unslotted)
    blocks = [positioned[i] if i in positioned else next(remaining)
              for i in range(len(unslotted) + len(positioned))]
    if list(dict.fromkeys(owner for owner, _ in blocks)) != list(outer.nodes):
        return producers  # The operator reordered the cards or inserted a new step.
    return {step: producers[step] for _, block in blocks for step in block}


def _check_source_parameters(node, assigned, scope, external, reference_kinds):
    rules = FIXED_SOURCE_PARAMETER_RULES.get(_step_tool(node))
    if not rules:
        return
    for name in ('source', 'second_source'):
        reference = assigned.get(name)
        if not isinstance(reference, OutputRef):
            continue
        kind = (reference_kinds or {}).get(name)
        if kind is None and reference.node in scope.nodes:
            kind = purpose_output_kind(scope.nodes[reference.node], reference.output)
        if rule := rules.get(kind):
            try:
                rule.validate(assigned, external)
            except PydanticCustomError:
                scope.fail('PARAMETER_COMBINATION', rule.message, scope.position(node.id, 'inputs', rule.field), node.id)


def _arguments(node: ExecutionStep, assigned, scope: _Scope, *, external=frozenset(), reference_kinds=None):
    if isinstance(node, ContentNodeSpec):
        if not node.instruction.strip():
            scope.fail('INPUT_MISSING', 'State what to do with the selected materials',
                       scope.position(node.id, 'instruction'), node.id)
        if not node.inputs:
            scope.fail('INPUT_MISSING', 'Declare at least one content material',
                       scope.position(node.id, 'inputs'), node.id)
        if node.agent is not None and node.output.kind != 'json':
            scope.fail('INPUT', 'A material-driven node must declare a JSON output',
                       scope.position(node.id, 'output', 'kind'), node.id)
        if node.agent and node.agent.dispatch:
            kinds = ('table', 'json') if node.agent.dispatch.kind == 'filter_eq' else ('json',)
            if len(node.inputs) != 1 or next(iter(node.inputs.values())).kind not in kinds:
                scope.fail('INPUT', '按需委派需要一份与处理方式匹配的表格或 JSON 材料。',
                           scope.position(node.id, 'inputs'), node.id)
        materials = {}
        for name, port in node.inputs.items():
            if name in external:
                continue
            value = assigned.get(name)
            if not isinstance(value, (WorkspaceFileInput, OutputRef)):
                scope.fail('INPUT_MISSING', 'Choose a workspace file or connect an upstream result',
                           scope.position(node.id, 'inputs', name), node.id)
            materials[name] = ContentMaterial(kind=port.kind, label=port.label, source=value)
        if external:
            return None
        return ContentProcessInputs(instruction=node.instruction, materials=materials,
                                    output=node.output, agent=node.agent).model_dump(mode='json')
    definition = _definition(node)
    arguments = dict(assigned)
    deferred = set(external)
    tool = _step_tool(node)
    managed = tool in MANAGED_TARGET_TOOLS and 'target' not in arguments and 'target' not in external
    if managed:
        arguments['target'] = None
    for name, companion in file_input_fingerprints(tool).items():
        value = assigned.get(name)
        if name in external:
            deferred.add(companion)
        elif isinstance(value, OutputRef):
            arguments[companion] = OutputRef(node=value.node, output='sha256')
        elif isinstance(value, WorkspaceFileInput):
            arguments.update({name: value.path, companion: value.sha256})
        elif isinstance(value, str) and (definition.inputs.model_fields[companion].is_required()
                                        or name not in {'path', 'source'} or tool == 'word.compose'):
            scope.fail('INPUT', 'Choose the file in the workspace or connect an upstream file',
                       scope.position(node.id, 'inputs', name), node.id)
    for name, value in arguments.items():
        if isinstance(value, WorkspaceFileInput):
            scope.fail('INPUT', 'This input takes a literal value', scope.position(node.id, 'inputs', name), node.id)
    _check_step_ready(node, arguments, scope, external=deferred)
    _check_source_parameters(node, assigned, scope, external, reference_kinds)
    if external:
        # Run the executable model's field validators. Combinations involving
        # unresolved fields are checked below with those fields marked unknown.
        try:
            definition.inputs.model_validate(arguments)
        except ValidationError as error:
            for detail in error.errors(include_input=False, include_context=False, include_url=False):
                path = detail['loc']
                if path and path[0] not in deferred:
                    scope.fail('INPUT', 'Operation input has the wrong type',
                               scope.position(node.id, 'inputs', path[0]), node.id)
        if issubclass(definition.inputs, OperationParameterRules):
            try:
                definition.inputs.validate_known_parameters(arguments, unknown=deferred)
            except PydanticCustomError as error:
                scope.fail('PARAMETER_COMBINATION', str(error),
                           scope.position(node.id, 'inputs', error.context['field']), node.id)
        return None
    try:
        validated = definition.inputs.model_validate(arguments)
    except ValidationError as error:
        detail = error.errors(include_input=False, include_url=False)[0]
        if detail['type'] == 'parameter_combination':
            scope.fail('PARAMETER_COMBINATION', detail['msg'],
                       scope.position(node.id, 'inputs', detail['ctx']['field']), node.id)
        scope.fail('INPUT', 'Operation input is missing or has the wrong type',
                   scope.position(node.id, 'inputs', *detail['loc'][:1]), node.id)
    result = validated.model_dump(mode='json', exclude_none=True)
    if managed:
        result['target'] = None
    return result


@dataclass(frozen=True)
class CompiledPurposeWorkflow:
    execution: WorkflowSpec
    schedule: tuple[str, ...]
    computer_steps: Mapping[str, ComputerNodeSpec]
    trace: dict


def compile_purpose(value: PurposeWorkflowSpec | Mapping) -> CompiledPurposeWorkflow:
    """Expand ready cards into the existing executor's graph and keep the authored origins."""
    workflow = _parse(value)
    outer, cards = _inspect(workflow, complete=True)
    if not outer.nodes:
        outer.fail('EMPTY', 'An executable workflow requires at least one node', ('nodes',))
    child_ids = _child_ids(outer, cards)
    producers = {}
    origins = {}
    regions = {}
    lowered_ports = {}
    card_trace = {}
    edges = {}

    for node in workflow.nodes:
        if not isinstance(node, PurposeNodeSpec):
            producers[node.id] = (node, outer)
            origins[node.id] = {'node': node.id}
            regions[node.id] = ((node.id,), (node.id,))
            continue

        local = cards[node.id].scope
        subflow = node.subflow
        local_ids = {step.id: child_ids[node.id, step.id] for step in subflow.nodes}
        for step in subflow.nodes:
            child_id = local_ids[step.id]
            producers[child_id] = (step, local)
            origins[child_id] = {'node': node.id, 'step': step.id}
        roots = local_ids.keys() - {target for _, target in local.edges}
        terminals = local_ids.keys() - {source for source, _ in local.edges}
        regions[node.id] = (tuple(child for name, child in local_ids.items() if name in roots),
                            tuple(child for name, child in local_ids.items() if name in terminals))
        edges.update({(local_ids[source], local_ids[target]): None for source, target in local.edges})

        inputs = {}
        for (child, name), port in cards[node.id].input_map.items():
            inputs.setdefault(port, []).append({'node': local_ids[child], 'input': name})
        outputs = {}
        for port, reference in subflow.output_map.items():
            compiled = OutputRef(node=local_ids[reference.node], output=reference.output)
            lowered_ports[node.id, port] = compiled
            outputs[port] = compiled.model_dump(mode='json')
        evidence = {}
        for criterion in node.completion_criteria:
            reference = subflow.evidence[criterion]
            evidence[criterion] = {'node': local_ids[reference.node], 'output': reference.output}
        card_trace[node.id] = {'steps': list(local_ids.values()), 'inputs': inputs,
                               'outputs': outputs, 'evidence': evidence}

    for source, target in outer.edges:
        edges.update({(end, start): None for end in regions[source][1] for start in regions[target][0]})

    def resolved(reference: OutputRef) -> OutputRef:
        if reference.node in cards:
            return lowered_ports[reference.node, reference.output]
        return OutputRef(node=reference.node, output=reference.output)

    def card_input(card: PurposeNodeSpec, port: str):
        external = outer.bindings.get((card.id, port))
        if external is not None:
            return resolved(external)
        declaration = card.inputs[port]
        if not declaration.configured:
            outer.fail('INPUT_MISSING', 'Purpose input needs a binding or literal value',
                       outer.position(card.id, 'inputs', port), card.id)
        return declaration.value

    producers = _source_order(outer, cards, child_ids, producers)
    lowered = []
    computers = {}
    for node_id, (step, scope) in producers.items():
        assigned = scope.literals(step)
        reference_kinds = {}
        origin = origins[node_id]['node']
        if scope is outer:
            assigned.update({name: resolved(ref) for (target, name), ref in outer.bindings.items() if target == origin})
        else:
            assigned.update({name: OutputRef(node=child_ids[origin, ref.node], output=ref.output)
                             for (target, name), ref in scope.bindings.items() if target == step.id})
            assigned.update({name: card_input(outer.nodes[origin], port)
                             for (target, name), port in cards[origin].input_map.items() if target == step.id})
        for name, argument in assigned.items():
            if isinstance(argument, OutputRef):
                actual = purpose_output_kind(producers[argument.node][0], argument.output)
                reference_kinds[name] = actual
                scope.compatibility(actual, step, _input_kind(step, name), name,
                                    scope.position(step.id, 'inputs', name), reference=True)
        tool = _step_tool(step)
        lowered.append(NodeSpec(id=node_id, tool=tool,
                                inputs=_arguments(step, assigned, scope, reference_kinds=reference_kinds)))
        if isinstance(step, ComputerNodeSpec):
            computers[node_id] = step

    deliverables = tuple(DeliverableSpec(name=item.name, source=resolved(item.source)) for item in workflow.deliverables)
    try:
        execution = WorkflowSpec(schema_version=3, name=workflow.name, nodes=lowered,
                                 edges=tuple(EdgeSpec(source=source, target=target) for source, target in edges),
                                 deliverables=deliverables)
    except ValidationError:
        outer.fail('EXECUTION_SIZE', 'Expanded workflow exceeds the executor node limit', ('nodes',))
    return CompiledPurposeWorkflow(execution, _schedule(producers, edges), MappingProxyType(computers),
                                   {'steps': origins, 'purposes': card_trace})
