"""Check goals that can be tied to concrete outputs in an AI suggestion."""
from dataclasses import dataclass
from pathlib import PurePosixPath
import re

from flowcraft.execution.file_policy import Denied
from flowcraft.workspace.paths import workspace_path_parts
from flowcraft.workflows.definition import CONTENT_IMAGE_FORMATS, FIXED_OPERATION_SUFFIXES, TOOLS
from flowcraft.workflows.purpose.definition import (
    ComputerNodeSpec, ContentNodeSpec, FixedNodeSpec, PurposeDeliverable, PurposeNodeSpec, PurposeOutputRef,
    PurposePort, PurposeWorkflowInvalid, purpose_contract, purpose_output_kind,
)


_OUTPUT_CUE = re.compile(
    r'(?P<publish>另存[为成到至]|保存(?:[\w ]{0,16}?[为到至])?|写入|发布[到至]|导出[为到至]|输出[为到至]|'
    r'\b(?:save|write|publish|export)\b(?:[ \t]+[\w-]+){0,6}?[ \t]+(?:as|to|into)\b)'
    r'|交付(?:物)?|输出(?:文件)?(?:名为|为)?|(?:导出|生成|产出|创建)(?:为)?|'
    r'\b(?:deliver(?:ables?)?|produce|generate|create|export|outputs?)\b', re.I,
)
_FILE = re.compile(
    r'\s*(?:(?:[-*]|\d+[.)])\s+)?(?:`([^`\n]+)`|“([^”\n]+)”|「([^」\n]+)」|《([^》\n]+)》'
    r'|"([^"\n]+)"|\'([^\'\n]+)\'|([\w.\\/-]+?\.[a-z0-9]{1,12})'
    r'(?=$|[\s,，、。；;!！?？:)）]|\.(?:\s|$)|和|以及|及|与|或|并|后|再))', re.I,
)
_QUOTED = re.compile(r'`[^`\n]+`|“[^”\n]+”|「[^」\n]+」|《[^》\n]+》|"[^"\n]+"|\'[^\'\n]+\'')
_INTRO = re.compile(r'\s*(?:(?:以下|下列|[一二两三四五六七八九十\d]+\s*份)?'
                    r'(?:交付物|文件|结果|成果)(?=\s|[:：`“「《"\']))?\s*[:：]?')
_CLASSIFIER = re.compile(r'\s*(?:一|1)\s*(?:份|张|个)\s*')
_JOIN = re.compile(r'\s*(?:(?:[,，、]\s*)?(?:以及|并且|和|与|及|\band\b)|[,，、]|'
                   r'\n(?=\s*(?:[-*]|\d+[.)])\s))', re.I)
_OPTIONAL = re.compile(r'不要|不必|不用|无需|不需|不(?:再|得)|可选|可以|如果|如需|仅当|只有|'
                       r'\b(?:not|without|optional(?:ly)?|if)\b', re.I)
_SOURCE = re.compile(r'(?:读取|打开|检查|核对|来源[是为]?|输入[是为]?|使用|基于|从)\s*[\w.\\/-]*$')
_ALTERNATIVE = re.compile(r'\s*(?:[,，、]\s*)?(?:或者|或|[(（]?任选|\bor\b|\(?optional\b|\bif needed\b)', re.I)
_CLAUSE = re.compile(r'[。；;!！?？\n,，]|\.(?:\s|$)')
_SUFFIX = re.compile(r'\.[a-z0-9]{1,12}\Z', re.I)


@dataclass(frozen=True)
class NamedOutput:
    path: str
    publication: bool


def _relative_path(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return '/'.join(workspace_path_parts(value))
    except Denied:
        return None


def named_outputs(instruction: str) -> tuple[NamedOutput, ...]:
    """Retain only filenames immediately governed by an explicit output request."""
    goals = {}
    quoted = [match.span() for match in _QUOTED.finditer(instruction) if _SUFFIX.search(match[0][1:-1])]
    for cue in _OUTPUT_CUE.finditer(instruction):
        leading = _CLAUSE.split(instruction[:cue.start()])[-1]
        if (_OPTIONAL.search(leading) or any(start < cue.start() < end for start, end in quoted)
                or (_SOURCE.search(leading) and not re.search(r'(?:并|再|后)\s*$', leading))):
            continue
        index = _INTRO.match(instruction, cue.end()).end()
        # Preserve quoted names, explicit save paths and names like "一份.csv".
        if cue[0] in {'生成', '创建', '产出', '导出', '输出', '交付'}:
            if (unit := _CLASSIFIER.match(instruction, index)) and _FILE.match(instruction, unit.end()):
                index = unit.end()
        names = []
        while match := _FILE.match(instruction, index):
            value = next(value for value in match.groups() if value is not None)
            path = _relative_path(value) if _SUFFIX.search(value) else None
            if not path:
                break
            names.append(path)
            index = match.end()
            separator = _JOIN.match(instruction, index)
            if not separator:
                break
            index = separator.end()
        if _ALTERNATIVE.match(instruction, index):
            continue
        for path in names:
            key = path.casefold()
            publication = cue.group('publish') is not None or '/' in path
            if key not in goals or publication:
                goals[key] = NamedOutput(path, publication)
    return tuple(goals.values())


@dataclass(frozen=True)
class _Producer:
    owner: int
    step: FixedNodeSpec | ComputerNodeSpec | ContentNodeSpec
    sources: tuple[PurposeOutputRef, ...]
    target: str | None


def _target(step, mapped=None):
    if isinstance(step, ComputerNodeSpec) or isinstance(step, FixedNodeSpec) and TOOLS[step.tool].path_output_from == 'target':
        return _relative_path(step.inputs.get('target') or (mapped or {}).get(step.id))
    return None


def _mapped_targets(card):
    return {entry.node: card.inputs[entry.port].value for entry in card.subflow.input_map if entry.input == 'target'}


def _producers(workflow):
    for index, node in enumerate(workflow.nodes):
        if not isinstance(node, PurposeNodeSpec):
            yield _Producer(index, node, (PurposeOutputRef(node=node.id, output='path'),), _target(node))
            continue
        mapped = _mapped_targets(node)
        for step in node.subflow.nodes:
            sources = tuple(PurposeOutputRef(node=node.id, output=port) for port, ref in node.subflow.output_map.items()
                            if ref.node == step.id and ref.output == 'path')
            yield _Producer(index, step, sources, _target(step, mapped))


def _suffixes(step, target, available):
    def suffix(value):
        return '.' + value.lower().lstrip('.')

    if target:
        return {PurePosixPath(target).suffix.casefold()}
    if isinstance(step, ContentNodeSpec):
        return {'.txt' if step.output.kind == 'text' else '.json'}
    if isinstance(step, ComputerNodeSpec):
        extension = step.output.format or next((item['format'] for item in available['computer']
                                                if item['id'] == step.capability), None)
        return {suffix(extension)} if extension else set()
    definition = available['tools'][step.tool]
    extension = definition.get('publication_suffix') or step.inputs.get('format')
    if isinstance(extension, str):
        return {suffix(extension)}
    if step.tool == 'text.write':
        return {'.txt'}
    return FIXED_OPERATION_SUFFIXES.get(step.tool, {}).get('target', set())


def _binding_suffixes(step, target, available):
    if isinstance(step, FixedNodeSpec) and step.tool == 'file.find':
        pattern = step.inputs.get('pattern')
        if isinstance(pattern, str) and not any(char in pattern for char in '*?['):
            return {PurePosixPath(pattern).suffix.casefold()}
    return _suffixes(step, target, available)


def _register_delivery(workflow, producer, name):
    if len(name) > 120:
        name = PurePosixPath(name).name
        name = name if len(name) <= 120 else name[:119] + '…'
    if any(item.name.casefold() == name.casefold() for item in workflow.deliverables):
        raise PurposeWorkflowInvalid('DELIVERY_GOAL_MISSING', '请为任务点名的文件分别设置可区分的交付名称。', ('deliverables',))
    if producer.sources:
        source = producer.sources[0]
    else:
        card = workflow.nodes[producer.owner]
        names = {name.casefold() for name in card.outputs}
        serial = 1
        while f'result_{serial}' in names:
            serial += 1
        port = f'result_{serial}'
        source = PurposeOutputRef(node=card.id, output=port)
        reference = PurposeOutputRef(node=producer.step.id, output='path')
        subflow = card.subflow.model_copy(update={'output_map': {**card.subflow.output_map, port: reference}})
        updated = card.model_copy(update={'outputs': {**card.outputs, port: PurposePort(
            kind=purpose_output_kind(producer.step, 'path'), label=name)}, 'subflow': subflow})
        updated = PurposeNodeSpec.model_validate(updated.model_dump(mode='json'))
        updated = updated.model_copy(update={'review': purpose_contract(updated)})
        index = producer.owner
        workflow = workflow.model_copy(update={'nodes': (*workflow.nodes[:index], updated, *workflow.nodes[index + 1:])})
    delivery = PurposeDeliverable(name=name, source=source)
    return workflow.model_copy(update={'deliverables': (*workflow.deliverables, delivery)})


def _missing_deliveries(goals, location):
    names = '、'.join(f'「{PurePosixPath(goal.path).name[:60]}」' for goal in goals[:3])
    extra = f'等 {len(goals)} 份文件' if len(goals) > 3 else ''
    return PurposeWorkflowInvalid('DELIVERY_GOAL_MISSING', f'请为任务点名的{names}{extra}补齐各自的生产步骤和交付来源。',
                                  location)


def check_named_deliveries(workflow, goals, available):
    if not goals:
        return workflow
    producers = tuple(_producers(workflow))
    by_source = {ref: index for index, producer in enumerate(producers) for ref in producer.sources}
    original_deliveries = workflow.deliverables
    declared = {by_source[item.source] for item in original_deliveries if item.source in by_source}
    selected = set()
    unmatched = []
    for goal in goals:
        name = goal.path.casefold()
        matches = {i for i, result in enumerate(producers) if result.target and result.target.casefold() == name}
        declared_matches = {by_source[item.source] for item in original_deliveries
                            if item.name.casefold() == name and item.source in by_source}
        if not goal.publication and not matches:
            extension = PurePosixPath(name).suffix
            matches = {i for i in declared_matches
                       if extension in _suffixes(producers[i].step, producers[i].target, available)}
        if declared_matches:
            matches &= declared_matches
        matches -= selected
        if len(matches) != 1:
            unmatched.append((goal, not matches and not declared_matches and not goal.publication))
            continue
        index, = matches
        selected.add(index)
        if index not in declared:
            workflow = _register_delivery(workflow, producers[index], goal.path)

    if len(unmatched) == 1 and unmatched[0][1]:
        goal = unmatched[0][0]
        extension = PurePosixPath(goal.path).suffix.casefold()
        # A single unnamed managed delivery with a known format can carry a
        # requested delivery label. A separately named or published file is fixed.
        choices = [i for i in declared - selected if producers[i].target is None
                   and _suffixes(producers[i].step, None, available) == {extension}
                   and not any(_SUFFIX.search(delivery.name) and by_source.get(delivery.source) == i
                               for delivery in workflow.deliverables)]
        if len(choices) == 1 and len(goal.path) <= 120:
            index, = choices
            deliveries = list(workflow.deliverables)
            position = next(i for i, item in enumerate(deliveries) if by_source.get(item.source) == index)
            deliveries[position] = PurposeDeliverable(name=goal.path, source=deliveries[position].source)
            return workflow.model_copy(update={'deliverables': tuple(deliveries)})
    if unmatched:
        raise _missing_deliveries([goal for goal, _ in unmatched], ('deliverables',))
    return workflow


def check_card_publications(card, goals):
    mapped = _mapped_targets(card)
    targets = {target.casefold() for step in card.subflow.nodes if (target := _target(step, mapped))}
    missing = [goal for goal in goals if goal.publication and goal.path.casefold() not in targets]
    if missing:
        raise _missing_deliveries(missing, ('subflow', 'nodes'))


def _accepted_suffixes(step, port, available):
    if isinstance(step, FixedNodeSpec):
        return FIXED_OPERATION_SUFFIXES.get(step.tool, {}).get(port)
    if isinstance(step, ContentNodeSpec):
        return {'.jpg', *(f'.{suffix}' for suffix in CONTENT_IMAGE_FORMATS)} if step.inputs[port].kind == 'image' else None
    capability = next(item for item in available['computer'] if item['id'] == step.capability)
    field = {'source': 'input_format', 'target': 'format'}.get(port)
    extension = capability.get(field)
    return {'.' + extension.lower().lstrip('.')} if extension else None


def _check_format(actual, step, port, available, location):
    accepted = _accepted_suffixes(step, port, available)
    if actual and accepted and actual.isdisjoint(accepted):
        raise PurposeWorkflowInvalid('DEPENDENCY_FORMAT', 'File format is incompatible with this operation',
                                     location, step.id)


def _check_target_format(step, available, location, *, mapped=None):
    if target := _target(step, mapped):
        actual = {PurePosixPath(target).suffix.casefold()}
        _check_format(actual, step, 'target', available, (*location, 'inputs', 'target'))


def check_card_formats(card, available, *, location=('subflow',)):
    mapped = _mapped_targets(card)
    steps = {step.id: step for step in card.subflow.nodes}
    for index, step in enumerate(card.subflow.nodes):
        _check_target_format(step, available, (*location, 'nodes', index), mapped=mapped)
    for index, binding in enumerate(card.subflow.bindings):
        source = steps[binding.source.node]
        receiver = steps[binding.target.node]
        actual = _binding_suffixes(source, _target(source, mapped), available)
        _check_format(actual, receiver, binding.target.input, available, (*location, 'bindings', index, 'target'))


def check_draft_formats(workflow, available):
    producers = {ref: _binding_suffixes(producer.step, producer.target, available)
                 for producer in _producers(workflow) for ref in producer.sources}
    nodes = {node.id: node for node in workflow.nodes}
    for index, node in enumerate(workflow.nodes):
        if isinstance(node, PurposeNodeSpec):
            check_card_formats(node, available, location=('nodes', index, 'subflow'))
        else:
            _check_target_format(node, available, ('nodes', index))
    for index, binding in enumerate(workflow.bindings):
        actual = producers.get(binding.source, set())
        node = nodes[binding.target.node]
        location = ('bindings', index, 'target')
        if isinstance(node, PurposeNodeSpec):
            steps = {step.id: step for step in node.subflow.nodes}
            for entry in node.subflow.input_map:
                if entry.port == binding.target.input:
                    _check_format(actual, steps[entry.node], entry.input, available, location)
        else:
            _check_format(actual, node, binding.target.input, available, location)


def _check_connections(graph, anchors, location):
    # An unconnected branch is meaningful only when it declares its own goal.
    if not anchors:
        return
    neighbours = {node.id: set() for node in graph.nodes}
    for edge in graph.bindings:
        neighbours[edge.source.node].add(edge.target.node)
        neighbours[edge.target.node].add(edge.source.node)
    for edge in graph.order:
        neighbours[edge.source].add(edge.target)
        neighbours[edge.target].add(edge.source)
    pending = list(anchors)
    connected = set(pending)
    while pending:
        unseen = neighbours[pending.pop()] - connected
        pending.extend(unseen)
        connected.update(unseen)
    for index, step in enumerate(graph.nodes):
        if step.id not in connected:
            raise PurposeWorkflowInvalid('STEP_UNLINKED', 'Step has no connection to a result or check',
                                         (*location, 'nodes', index), step.id)


def _required_operation(step, required_routes):
    return ((isinstance(step, ComputerNodeSpec) and ('computer', step.capability) in required_routes)
            or (isinstance(step, FixedNodeSpec) and ('fixed', step.tool) in required_routes))


def _goal_or_publication(step, mapped=None):
    return _target(step, mapped) or getattr(step, 'goal', None)


def check_card_connections(card, required_routes, *, location=('subflow',), previous=None):
    subflow = card.subflow
    mapped = _mapped_targets(card)
    anchors = {ref.node for ref in subflow.output_map.values()}
    anchors.update(subflow.evidence[name].node for name in card.completion_criteria)
    anchors.update(step.id for step in subflow.nodes if _goal_or_publication(step, mapped))
    if not anchors:
        return
    anchors.update(step.id for step in subflow.nodes if _required_operation(step, required_routes))
    if previous and previous.subflow:
        anchors.update(step.id for step in subflow.nodes if step in previous.subflow.nodes)
    _check_connections(subflow, anchors, location)


def check_draft_connections(workflow, required_routes):
    anchors = {item.source.node for item in workflow.deliverables}
    application_steps = set()
    for index, node in enumerate(workflow.nodes):
        if isinstance(node, PurposeNodeSpec):
            check_card_connections(node, required_routes, location=('nodes', index, 'subflow'))
            mapped = _mapped_targets(node)
            if node.outputs or node.completion_criteria or any(_goal_or_publication(step, mapped) for step in node.subflow.nodes):
                anchors.add(node.id)
            if any(_required_operation(step, required_routes) for step in node.subflow.nodes):
                application_steps.add(node.id)
        elif _goal_or_publication(node):
            anchors.add(node.id)
        elif _required_operation(node, required_routes):
            application_steps.add(node.id)
    if anchors:
        _check_connections(workflow, anchors | application_steps, ())
