"""Evaluate frozen requirements on verified inputs before dispatch, reuse or publication."""

from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.definition import OutputRef, resolve_inputs
from flowcraft.workflows.purpose.goal_contracts import GOAL_TOOLS
from flowcraft.workflows.replanning.table_routes import verified_input


def review_step(validated, policy, outputs, step, frozen, check):
    """Only literal project files and already-bound intermediate artifacts may be inspected."""
    from flowcraft.workflows.purpose.goal_rules import review_goals

    checks = frozen['goal_checks'][step]
    node = next(n for n in validated.spec.nodes if n.id == step)
    if any(GOAL_TOOLS[g['kind']] != node.tool for g in checks):
        raise Conflict('A checked operation no longer matches its business requirement')
    inputs = validated.inputs[step]
    arguments = resolve_inputs(inputs, outputs)
    keys = {'source': 'expected_sha256', 'second_source': 'second_sha256'}

    def load(port):
        expected = arguments[keys[port]]
        source = (
            policy.bound(arguments[port])
            if isinstance(getattr(inputs, port), OutputRef)
            else policy.scoped(arguments[port])
        )
        try:
            raw = verified_input(source, expected, policy.max_bytes, check)
        except FileNotFoundError:
            raise tagged(Denied('The selected material is missing'), 'INPUT_MISSING', field=port) from None
        return source.suffix.casefold(), raw

    check()
    issue = review_goals(node.tool, arguments, checks, load=load, max_bytes=policy.max_bytes, check=check)
    check()
    if not issue:
        return None
    if patch := issue.get('patch'):
        # A card input may be connected to more than one internal operation.
        # Never turn a local suggestion into an unreviewed change to its siblings.
        trace = frozen['trace']
        owner = trace['steps'][step]['node']
        for port, links in trace['purposes'].get(owner, {}).get('inputs', {}).items():
            if any(link['node'] == step and link['input'] in patch for link in links):
                if len(links) == 1:
                    issue['input_port'] = port
                else:
                    issue.pop('patch')
                    issue['actual'] += '。多个步骤共用这项设置，请核对步骤组的输入'
                break
    return {'step': step, **issue}


def preview_checks(validated, frozen, retained, policy, check):
    """Never trial stale outputs. Pending dependencies are checked in the live runner."""
    goals = frozen.get('goal_checks', {})
    reviews, waiting = [], []
    for step in validated.order:
        if step not in goals or step in retained:
            continue
        if any(isinstance(v, OutputRef) and v.node not in retained for _, v in validated.inputs[step]):
            waiting.append(step)
            continue
        try:
            issue = review_step(validated, policy, retained, step, frozen, check)
        except Denied as error:
            # An unexpanded JSON table can still use the normal, checkpointed structure repair.
            # Do not run that repair in a preview or weaken resource/identity failures.
            args = resolve_inputs(validated.inputs[step], retained)
            if (
                getattr(error, 'user_failure_code', None) != 'DATA_INPUT_INVALID'
                or GOAL_TOOLS[goals[step][0]['kind']] != 'data.transform'
                or args.get('record_mapping')
                or not args['source'].lower().endswith('.json')
            ):
                raise
            waiting.append(step)
            continue
        if issue:
            reviews.append(issue)
    return reviews, waiting
