"""Present private preparation steps under the result they exclusively produce."""
from collections import defaultdict
from pathlib import PureWindowsPath

from flowcraft.artifacts.data_transform import DATA_EXPORT_CSV, DATA_EXPORT_XLSX, DATA_TRANSFORM, parse_table_rules
from flowcraft.artifacts.analysis_formats import OFFICE_REGION_EDITS
from flowcraft.workflows.definition import TOOLS
from flowcraft.workflows.replanning.scope import local_change_allowed
from flowcraft.workflows.purpose.definition import (
    FixedNodeSpec, InputRef, PurposeInput, PurposeInputMap, PurposeNodeSpec, PurposeOutputRef,
    PurposePort, PurposeSubflow, PurposeWorkflowInvalid, PurposeWorkflowSpec, file_input_fingerprints,
    purpose_contract, purpose_output_kind, validate_execution_candidate,
)


def _result_card(card_id, workflow, steps, result, delivery, internal, external, nodes, positions):
    target = result.inputs.get('target')
    filename = PureWindowsPath(target).name if isinstance(target, str) else None
    label = delivery or filename
    title = result.name or result.goal
    if not title and label:
        title = label
        if filename and label in (target, filename):
            action = TOOLS[result.tool].title or '生成文件'
            if result.tool in {DATA_EXPORT_CSV, DATA_EXPORT_XLSX}:
                aggregate = any(step.tool == DATA_TRANSFORM and parse_table_rules(step.inputs.get('rules', '{}')).group
                                for step in steps)
                action = '生成汇总表' if aggregate else '生成表格'
            elif result.tool == 'document.extract_structure':
                action = '提取文档结构'
            title = f'{action} · {filename}'
    title = (title or TOOLS[result.tool].title or workflow.name)[:120]
    ref = PurposeOutputRef(node=result.id, output='path')
    port = PurposePort(kind=purpose_output_kind(result, 'path'), label=(label or title)[:120])
    inputs = {edge.target.input: PurposeInput(kind=purpose_output_kind(nodes[edge.source.node], edge.source.output))
              for edge in external}
    card = PurposeNodeSpec(
        id=card_id, kind='purpose', name=title, purpose=result.goal or title, inputs=inputs,
        outputs={'path': port}, completion={'result': f'可核对交付结果「{label or title}」'},
        subflow=PurposeSubflow(
            nodes=tuple(steps), bindings=tuple(internal), source_positions={step.id: positions[step.id] for step in steps},
            input_map=tuple(PurposeInputMap(port=edge.target.input, node=edge.target.node, input=edge.target.input)
                            for edge in external),
            output_map={'path': ref}, evidence={'result': ref},
        ),
    )
    return card.model_copy(update={'review': purpose_contract(card)})


def _decision_boundary(node):
    """Keep external effects, joins and business rules independently reviewable."""
    if not local_change_allowed(node) or node.tool in OFFICE_REGION_EDITS:
        return True
    if node.goal_checks or node.suggest_pause_before or node.inputs.get('record_mapping'):
        return True
    if node.tool in {'file.find', 'file.collect', 'file.inspect', 'text.read', 'text.edit_preview',
                     'json.select', 'document.extract_structure', 'document.extract_text', 'archive.extract',
                     'data.join', 'data.query', 'data.chart'}:
        return True
    if node.tool == DATA_TRANSFORM:
        raw = node.inputs.get('rules', '{}')
        if not isinstance(raw, str):
            return True
        rules = parse_table_rules(raw)
        return bool(rules.where or rules.group or rules.ratios or rules.distinct_by
                    or rules.sort or rules.limit is not None or rules.select)
    return False


def group_draft_results(workflow: PurposeWorkflowSpec) -> PurposeWorkflowSpec:
    """Group a validated, newly planned graph without adding dependencies or tool calls."""
    nodes = {node.id: node for node in workflow.nodes}
    incoming = defaultdict(list)
    consumers = defaultdict(set)
    for binding in workflow.bindings:
        incoming[binding.target.node].append(binding)
        consumers[binding.source.node].add(binding.target.node)

    deliveries = {item.source.node: item.name for item in reversed(workflow.deliverables)}
    ordered = {endpoint for edge in workflow.order for endpoint in (edge.source, edge.target)}
    eligible = set()
    for node in workflow.nodes:
        if not isinstance(node, FixedNodeSpec) or node.id in ordered:
            continue
        definition = TOOLS[node.tool]
        if definition.retry != 'verified_only' or _decision_boundary(node):
            continue
        bound = node.inputs.keys() | {edge.target.input for edge in incoming[node.id]}
        # Leave an operator's pending file selection visible at its original step.
        fields = definition.inputs.model_fields
        if any(port not in bound and (fields[port].is_required() or fields[digest].is_required())
               for port, digest in file_input_fingerprints(node.tool).items()):
            continue
        eligible.add(node.id)

    # A named publication, declared goal, shared result or delivery owns its own
    # boundary. Upstream preparation can belong to it, but cannot cross it.
    next_step = {}
    for name in eligible:
        node = nodes[name]
        if name in deliveries or node.goal or node.inputs.get('target') or len(consumers[name]) != 1:
            continue
        consumer, = consumers[name]
        if consumer in eligible:
            next_step[name] = consumer

    groups = defaultdict(list)
    for node in workflow.nodes:
        sink = node.id
        while sink in next_step:
            sink = next_step[sink]
        groups[sink].append(node)

    positions = {name: index for index, name in enumerate(nodes)}
    used_ids = {name.casefold() for name in nodes}
    cards = {}
    owners = {}
    serial = 0
    for sink, steps in groups.items():
        if len(steps) < 2:
            continue
        members = {step.id for step in steps}
        bindings = [edge for step in steps for edge in incoming[step.id]]
        internal = [edge for edge in bindings if edge.source.node in members]
        external = [edge for edge in bindings if edge.source.node not in members]
        roots = members - {edge.target.node for edge in internal}
        # The compiler connects each outer prerequisite to *all* card roots.
        # Only lift an external binding if its original edge stays identical.
        if external and (len(roots) != 1 or any(edge.target.node not in roots for edge in external)):
            continue
        # With several unrelated results, keep an unnamed branch visible rather
        # than labelling every branch with the name of the whole workflow.
        result = nodes[sink]
        if len(groups) > 1 and not (result.name or result.goal or deliveries.get(sink)
                                    or result.inputs.get('target') or TOOLS[result.tool].title):
            continue
        serial += 1
        while f'work_{serial}' in used_ids:
            serial += 1
        card_id = f'work_{serial}'
        cards[steps[0].id] = _result_card(card_id, workflow, steps, result, deliveries.get(sink),
                                          internal, external, nodes, positions)
        owners.update(dict.fromkeys(members, card_id))

    if not cards:
        return workflow
    visible = tuple(cards.get(node.id, node) for node in workflow.nodes if node.id in cards or node.id not in owners)
    bindings = []
    def outer_source(ref):
        return ref.model_copy(update={'node': owners[ref.node]}) if ref.node in owners else ref

    for edge in workflow.bindings:
        source = outer_source(edge.source)
        receiver = owners.get(edge.target.node, edge.target.node)
        if source.node != receiver:
            bindings.append(edge.model_copy(update={'source': source, 'target': InputRef(node=receiver, input=edge.target.input)}))
    deliveries = tuple(item.model_copy(update={'source': outer_source(item.source)}) for item in workflow.deliverables)
    result = workflow.model_copy(update={'nodes': visible, 'bindings': tuple(bindings), 'deliverables': deliveries})
    try:
        validate_execution_candidate(result)
    except PurposeWorkflowInvalid:
        # Grouping is a presentation preference. The caller has already
        # validated the unchanged flat candidate under its own port contracts.
        return workflow
    return result
