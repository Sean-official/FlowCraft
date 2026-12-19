"""Frozen business responsibilities and checkpoint-backed, port-level handoffs."""
from langgraph.graph import END

from flowcraft.execution.file_policy import Denied
from flowcraft.workflows.definition import (
    BACKGROUND_ARTIFACT, BACKGROUND_ARTIFACT_TOOL, CONTENT_PROCESS, CONTENT_PROCESS_TOOL,
    FIXED_FILE_KINDS, TOOLS,
)
from flowcraft.workflows.purpose.definition import (
    ComputerNodeSpec, ContentNodeSpec, PurposeNodeSpec, authored_input_types, file_input_fingerprints,
)
from flowcraft.workflows.purpose.step_receipts import read_step_receipts


def _operation(step):
    if isinstance(step, ComputerNodeSpec):
        return BACKGROUND_ARTIFACT, BACKGROUND_ARTIFACT_TOOL, step.task, step.output.kind
    if isinstance(step, ContentNodeSpec):
        return CONTENT_PROCESS, CONTENT_PROCESS_TOOL, step.instruction, step.output.kind
    return step.tool, TOOLS[step.tool], step.goal or step.name or step.tool, FIXED_FILE_KINDS.get(step.tool, 'file')


def freeze_agents(workflow, compiled):
    """Freeze only data needed to explain the adopted division of work or schedule its steps."""
    origins = compiled.trace['steps']
    execution = {step.id: step.inputs for step in compiled.execution.nodes}
    result = {}
    for node in workflow.nodes:
        grouped = isinstance(node, PurposeNodeSpec)
        expansion = compiled.trace['purposes'].get(node.id)
        members = {step.id: step for step in node.subflow.nodes} if grouped else {node.id: node}
        operations = {}
        scope = set()
        for step_id in expansion['steps'] if grouped else (node.id,):
            step = members[origins[step_id].get('step', node.id)]
            tool, definition, _, _ = _operation(step)
            options = step.agent if isinstance(step, ContentNodeSpec) else None
            scope.add(tool)
            if options:
                scope.update(options.tools)
            if isinstance(step, ComputerNodeSpec):
                scope.add(step.capability)
            bound = execution[step_id]
            if isinstance(step, ContentNodeSpec):
                sources = [material['source']['path'] for material in bound['materials'].values()
                           if 'path' in material['source']]
            else:
                sources = [bound[field] for field in file_input_fingerprints(tool)
                           if isinstance(bound.get(field), str)]
            operations[step_id] = {'tool': tool, 'verification': definition.verifier,
                                   'workspace_files': sources, 'local_decisions': bool(options)}
            if options:
                operations[step_id]['agent'] = options.model_dump(mode='json')
        if grouped:
            goal = node.purpose
            inputs = {name: port.kind for name, port in node.inputs.items()}
            outputs = {name: {'kind': port.kind, 'source': expansion['outputs'][name]}
                       for name, port in node.outputs.items()}
            completion = dict(node.completion_criteria)
        else:
            tool, definition, goal, output_kind = _operation(node)
            inputs = ({name: port.kind for name, port in node.inputs.items()}
                      if isinstance(node, ContentNodeSpec) else authored_input_types(tool))
            outputs = {'path': {'kind': output_kind, 'source': {'node': node.id, 'output': 'path'}}}
            completion = {'path': definition.verifier}
        result[node.id] = {
            'goal': goal, 'inputs': inputs, 'outputs': outputs, 'completion': completion,
            'tools': sorted(scope), 'steps': operations,
            'bindings': {link.target.input: link.source.model_dump(mode='json') for link in workflow.bindings
                         if link.target.node == node.id},
            'after': [edge.source for edge in workflow.order if edge.target == node.id],
        }
    return result


def _report_contracts(frozen, report):
    """Attribute repairs to their original owner without modifying scheduling or permissions."""
    contracts = frozen.get('agents', {})
    updates = [item for item in report.get('plan_revisions', ())
               if not item.get('superseded') and (item.get('added_steps') or item.get('replacement_tool'))]
    if not updates:
        return contracts
    projections = {}
    for owner, contract in contracts.items():
        steps = {}
        for step, definition in contract['steps'].items():
            for revision in updates:
                if revision['node_id'] != step:
                    continue
                for added in revision['added_steps']:
                    if added in report['nodes']:
                        steps[added] = {'tool': revision['method'], 'local_decisions': False}
                if replacement := revision.get('replacement_tool'):
                    definition = {**definition, 'tool': replacement}
            steps[step] = definition
        projections[owner] = {**contract, 'steps': steps}
    return projections


def agent_progress(frozen, report, *, control=None):
    """Read outputs only from the originating checkpoint of this run."""
    contracts = _report_contracts(frozen, report)
    states, available = report['nodes'], report.get('outputs', {})
    receipts = read_step_receipts(control, contracts, report) if contracts and control else {}
    projections = {}
    for agent, contract in contracts.items():
        steps = contract['steps']
        card = report.get('purpose_progress', {}).get(agent, {})
        status = card.get('status') or states.get(agent, 'PENDING')
        handoffs = {}
        for name, port in contract['outputs'].items():
            ref = port['source']
            value = available.get(ref['node'], {})
            if status == 'SUCCEEDED' and ref['output'] in value:
                handoffs[name] = {**ref, 'kind': port['kind'], 'sha256': value.get('sha256')}
        projections[agent] = {'status': status, 'outputs': handoffs}
        projections[agent]['steps'] = {step: receipts[step] for step in steps if step in receipts}
    for agent, contract in contracts.items():
        current = projections[agent]
        current['waiting_inputs'] = {name: ref for name, ref in contract['bindings'].items()
                                     if ref['output'] not in projections[ref['node']]['outputs']}
        current['ready_inputs'] = {name: ref for name, ref in contract['bindings'].items()
                                   if name not in current['waiting_inputs']}
        current['waiting_for'] = [node for node in contract['after']
                                  if projections[node]['status'] != 'SUCCEEDED']
        if current['status'] == 'PENDING' and (current['waiting_inputs'] or current['waiting_for']):
            current['status'] = 'BLOCKED'
    return projections


def ready_router(validated, policy, contracts, *, checked_steps=()):
    """Prefer ready branches with present materials. A missing input still reaches normal admission."""
    parents = {node: set() for node in validated.order}
    for edge in validated.spec.edges:
        parents[edge.target].add(edge.source)
    sources = {step: data['workspace_files'] for agent in contracts.values() for step, data in agent['steps'].items()}

    def route(state):
        completed = set(state['completed'])
        ready = [step for step in validated.order if step not in completed and parents[step] <= completed]
        blocked = state.get('plan_blocks', {})
        # A deferred plan decision must be resolved before opening a second, editable stop.
        if blocked:
            ready = ([step for step in ready if step not in blocked and step not in checked_steps]
                     or [step for step in ready if step in blocked] or ready)
        if len(ready) < 2:
            return ready[0] if ready else END
        for step in ready:
            try:
                present = all(policy.scoped(path).is_file() for path in sources.get(step, ()))
            except (Denied, OSError, RuntimeError):
                # Only the step itself can classify an admission failure.
                return step
            if present:
                return step
        return ready[0]
    return route
