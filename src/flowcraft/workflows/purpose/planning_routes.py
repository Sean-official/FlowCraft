"""Check requested applications and recommend the smaller of two valid AI suggestions."""
from flowcraft.workflows.definition import BROWSER_CU_TOOLS
from flowcraft.workflows.nodes.office import TOOLS as OFFICE_OPERATIONS
from flowcraft.workflows.purpose.catalog import application_mentions, application_references, required_application_names
from flowcraft.workflows.purpose.definition import (
    ComputerNodeSpec, ContentNodeSpec, FixedNodeSpec, PurposeNodeSpec, PurposeWorkflowInvalid,
)


def requested_applications(available, instruction):
    names = [name for entry in available['computer'] for name in (entry.get('name'), entry['id']) if name]
    refs = application_references([*names, *required_application_names(instruction)], instruction)
    return {entry['id'] for entry in available['computer'] if any(
        refs.get(name, (None, None))[1] == 'required' for name in (entry.get('name'), entry['id']))}


def check_application_route(nodes, available, instruction, discovery=None):
    apps = {name: set() for name in required_application_names(instruction)}
    for tool, (_, _, name) in OFFICE_OPERATIONS.items():
        routes = apps.setdefault(name, set())
        if tool in available['tools']:
            routes.add(('fixed', tool))
    for entry in [*available['computer'], *(discovery or {}).get('applications', ())]:
        name = entry.get('name')
        if name:
            if name.casefold() in ('word', 'excel'):
                name = 'Microsoft ' + name.title()
            routes = apps.setdefault(name, set())
            if key := entry.get('capability') or entry.get('id'):
                routes.add(('computer', key))
                apps.setdefault(key, set()).add(('computer', key))
    used = set()
    for node in nodes:
        steps = node.subflow.nodes if isinstance(node, PurposeNodeSpec) and node.subflow else (node,)
        for step in steps:
            if isinstance(step, ComputerNodeSpec):
                used.add(('computer', step.capability))
            elif isinstance(step, FixedNodeSpec):
                used.add(('fixed', step.tool))
    required = []
    for mention in application_mentions(apps, instruction):
        routes = set().union(*(apps[name] for name in mention.aliases))
        if mention.intent == 'excluded' and routes & used:
            raise PurposeWorkflowInvalid('APPLICATION_EXCLUDED', 'Excluded application in proposed route', ('nodes',))
        if mention.intent != 'required':
            continue
        if required and mention.joiner in {'or', '或者', '或是', '或', '、', ','}:
            required[-1].append((mention.joiner, routes))
        else:
            required.append([(None, routes)])
    # A comma-separated list becomes a choice only with an actual "or"
    # between application mentions. A separate required app has its own group.
    selected = set()
    for group in required:
        choices = [routes for _, routes in group]
        if any(joiner in {'or', '或者', '或是', '或'} for joiner, _ in group):
            choices = [set().union(*choices)]
        for routes in choices:
            if not routes:
                raise PurposeWorkflowInvalid('APPLICATION_UNAVAILABLE', 'Required application has no registered route', ('nodes',))
            if not routes & used:
                raise PurposeWorkflowInvalid('APPLICATION_REQUIRED', 'Requested application missing from proposed route', ('nodes',))
            selected.update(routes & used)
    return selected


def _optional_label(step, requested_apps):
    if isinstance(step, ContentNodeSpec):
        return '模型处理 · ' + step.instruction
    if isinstance(step, ComputerNodeSpec) and step.capability not in requested_apps and not step.inputs.get('target'):
        return '应用操作 · ' + step.task
    if isinstance(step, FixedNodeSpec) and step.tool in BROWSER_CU_TOOLS and not step.inputs.get('target'):
        return '网页采集 · ' + (step.inputs.get('task') or step.id)
    return None


def _shorten(graph, roots, retained, requested_apps, omitted, prefix=''):
    if not roots:
        return graph
    optional = {}
    for step in graph.nodes:
        label = _optional_label(step, requested_apps)
        if label and step.id not in retained:
            optional[step.id] = label
    needed = set(roots) | {step.id for step in graph.nodes if step.id not in optional}
    while True:
        sources = {edge.source.node for edge in graph.bindings if edge.target.node in needed}
        # A prerequisite of a retained effect is meaningful, while putting an
        # unused model call last does not establish a use for its result.
        sources.update(edge.source for edge in graph.order if edge.target in needed)
        if sources <= needed:
            break
        needed.update(sources)
    removed = optional.keys() - needed
    if not removed:
        return graph
    omitted.extend(f'{prefix}{step.id} · {optional[step.id][:110]}' for step in graph.nodes if step.id in removed)
    return graph.model_copy(update={
        'nodes': tuple(step for step in graph.nodes if step.id not in removed),
        'bindings': tuple(edge for edge in graph.bindings if edge.target.node not in removed),
        'order': tuple(edge for edge in graph.order if edge.target not in removed),
    })


def recommended_card(card, previous, requested_apps, omitted):
    subflow = card.subflow
    if not subflow:
        return card
    roots = {ref.node for ref in (*subflow.output_map.values(), *subflow.evidence.values())}
    retained = {entry.node for entry in subflow.input_map}
    if previous and previous.subflow:
        retained.update(step.id for step in previous.subflow.nodes)
    shorter = _shorten(subflow, roots, retained, requested_apps, omitted, prefix=card.id + '/')
    return card if shorter is subflow else card.model_copy(update={'subflow': shorter})


def recommended_workflow(workflow, requested_apps, omitted):
    roots = {item.source.node for item in workflow.deliverables}
    roots.update(node.id for node in workflow.nodes if isinstance(node, (FixedNodeSpec, ComputerNodeSpec))
                 and isinstance(node.inputs.get('target'), str) and node.inputs['target'])
    graph = _shorten(workflow, roots, (), requested_apps, omitted)
    nodes = tuple(recommended_card(node, None, requested_apps, omitted)
                  if isinstance(node, PurposeNodeSpec) else node for node in graph.nodes)
    return graph if all(a is b for a, b in zip(nodes, graph.nodes)) else graph.model_copy(update={'nodes': nodes})
