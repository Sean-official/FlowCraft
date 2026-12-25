"""Admission, frozen lineage and result projection for purpose workflows."""
import json
from dataclasses import replace

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.execution.failures import tagged
from flowcraft.execution.control import RuntimeControl
from flowcraft.workflows.definition import BACKGROUND_ARTIFACT, RETIRED_PURPOSE_TOOLS, WorkflowInvalid, validate_deliverables
from flowcraft.workflows.purpose.definition import (
    ComputerNodeSpec, ContentNodeSpec, PurposeWorkflowInvalid, PurposeWorkflowSpec, authored_input_types, compile_purpose,
)
from flowcraft.workflows.purpose.computer_steps import bind_computer_tasks, describe_computer_tasks
from flowcraft.workflows.purpose.business_agents import freeze_agents
from flowcraft.workflows.purpose.goal_contracts import freeze_goal_checks


def authored_step_location(workflow, origin, field=None):
    """Translate a lowered step and known field to the stored authoring graph."""
    index = next(index for index, node in enumerate(workflow.nodes) if node.id == origin['node'])
    node = step = workflow.nodes[index]
    location = ('nodes', index)
    if 'step' in origin:
        step_index = next(index for index, step in enumerate(node.subflow.nodes) if step.id == origin['step'])
        step = node.subflow.nodes[step_index]
        location += ('subflow', 'nodes', step_index)
    inputs = step.inputs if isinstance(step, ContentNodeSpec) else authored_input_types(
        BACKGROUND_ARTIFACT if isinstance(step, ComputerNodeSpec) else step.tool)
    if field in inputs:
        if step is not node:
            for mapping in node.subflow.input_map:
                if (mapping.node, mapping.input) == (step.id, field):
                    return ('nodes', index, 'inputs', mapping.port)
        return (*location, 'inputs', field)
    if field in {'capability', 'task', 'output', 'tool', 'instruction'}:
        return (*location, field)
    return location


def prepare_purpose(workflow: PurposeWorkflowSpec, capabilities):
    compiled = compile_purpose(workflow)
    for step in compiled.execution.nodes:
        if step.tool in RETIRED_PURPOSE_TOOLS:
            origin = compiled.trace['steps'][step.id]
            error = tagged(WorkflowInvalid('此操作已退役，请选择当前能力。'), 'INVALID_WORKFLOW', node_id=origin['node'])
            error.authored_location = authored_step_location(workflow, origin, 'tool')
            raise error
    capabilities = capabilities or {}
    for step_id, step in compiled.computer_steps.items():
        if step.capability not in capabilities:
            origin = compiled.trace['steps'][step_id]
            raise PurposeWorkflowInvalid('COMPUTER_UNAVAILABLE', 'The bound application capability is unavailable',
                                         authored_step_location(workflow, origin, 'capability'),
                                         origin['node'])
    try:
        tasks = bind_computer_tasks(compiled.computer_steps, capabilities)
    except (Denied, WorkflowInvalid) as error:
        if origin := compiled.trace['steps'].get(getattr(error, 'user_failure_node', None)):
            error.authored_location = authored_step_location(workflow, origin, getattr(error, 'user_failure_field', None))
        raise
    return compiled, tasks


def purpose_manifest(workflow, compiled, tasks):
    checks = freeze_goal_checks(workflow, compiled.trace)
    return {
        'version': workflow.digest,
        **({'goal_checks': checks} if checks else {}),
        'trace': compiled.trace,
        'agents': freeze_agents(workflow, compiled),
        'deliverable_sources': {item.name: item.source.model_dump(mode='json') for item in workflow.deliverables},
        'computer_steps': {step_id: step.model_dump(mode='json') for step_id, step in compiled.computer_steps.items()},
        'computer_admissions': describe_computer_tasks(compiled.computer_steps, tasks),
    }


def read_purpose_snapshot(run_dir, manifest, execution):
    try:
        workflow = PurposeWorkflowSpec.model_validate_json((run_dir / 'authored-workflow.json').read_bytes())
        frozen = manifest['purpose_workflow']
        setting = RuntimeControl(run_dir, create=False).setting('purpose_binding')
        if (setting is None or json.loads(setting) != frozen or workflow.digest != frozen['version']
                or set(frozen['trace']['steps']) != {node.id for node in execution.nodes}):
            raise Conflict('The frozen purpose definition or lineage changed')
        # The two persisted copies must still describe the independently authored requirements.
        declared = freeze_goal_checks(workflow, frozen['trace'])
        if declared != frozen.get('goal_checks', {}) or (declared and compile_purpose(workflow).trace != frozen['trace']):
            raise Conflict('The saved business goals no longer match the authored workflow')
    except (OSError, ValueError) as error:
        raise Conflict('The frozen purpose definition is unreadable') from error
    return workflow


def restore_computer_tasks(run_dir, manifest, execution, capabilities):
    read_purpose_snapshot(run_dir, manifest, execution)
    frozen = manifest['purpose_workflow']
    steps = {step_id: ComputerNodeSpec.model_validate(step) for step_id, step in frozen['computer_steps'].items()}
    tasks = bind_computer_tasks(steps, capabilities or {})
    if describe_computer_tasks(steps, tasks) != frozen['computer_admissions']:
        raise Denied('The admitted computer capability differs from the frozen run')
    return tasks


def run_deliverables(execution, manifest):
    declarations = validate_deliverables(execution)
    if 'purpose_workflow' not in manifest:
        return declarations
    computer = manifest['purpose_workflow']['computer_steps']
    return tuple(
        replace(item, kind=computer[item.source.node]['output']['kind'])
        if item.fixed_file and item.source.node in computer else item for item in declarations
    )


def purpose_progress(trace, report):
    state = report['nodes']
    results = report.get('outputs', {})
    waiting = (report.get('pending_approval') or {}).get('action_id')
    if report.get('live_approval'):
        waiting = report['live_approval']['node_id']
    failure = (report.get('failure') or {}).get('node_id')
    progress = {}
    for card, expansion in trace['purposes'].items():
        steps = {
            trace['steps'][step]['step']: 'WAITING_APPROVAL' if step == waiting else state.get(step, 'PENDING')
            for step in expansion['steps']
        }
        completed = sum(value == 'SUCCEEDED' for value in steps.values())
        pending_checks = [
            criterion for criterion, source in expansion['evidence'].items()
            if source['output'] not in results.get(source['node'], {})
        ]
        card_outputs = {
            port: results[source['node']][source['output']]
            for port, source in expansion['outputs'].items()
            if source['output'] in results.get(source['node'], {})
        }
        if completed == len(steps):
            available = len(card_outputs) == len(expansion['outputs']) and not pending_checks
            status = 'SUCCEEDED' if available else 'NEEDS_REVIEW'
        elif 'WAITING_APPROVAL' in steps.values():
            status = 'WAITING_APPROVAL'
        elif set(steps.values()) & {'FAILED', 'NEEDS_REVIEW', 'CANCELLED', 'REJECTED', 'BUDGET_EXCEEDED'}:
            status = report['status'] if report['status'] in {
                'NEEDS_REVIEW', 'CANCELLED', 'REJECTED', 'BUDGET_EXCEEDED', 'CONFLICT'
            } else 'FAILED'
        elif report['status'] == 'PAUSED' and (completed or set(expansion['steps']).intersection(report.get('next_nodes', ()))):
            status = 'PAUSED'
        elif 'WAITING_CHOICE' in steps.values() and 'RUNNING' not in steps.values():
            status = 'WAITING_CHOICE'
        elif 'RUNNING' in steps.values() or completed:
            status = report['status'] if report['status'] in {'CANCELLED', 'INTERRUPTED', 'BUDGET_EXCEEDED'} else 'RUNNING'
        else:
            status = 'PENDING'
        progress[card] = {
            'status': status, 'steps': steps, 'completed': completed, 'total': len(steps),
            'failure': trace['steps'].get(failure, {}).get('step') if failure in expansion['steps'] else None,
            'unverified_completion': pending_checks,
            'outputs': card_outputs if status == 'SUCCEEDED' else {},
        }
    return progress
