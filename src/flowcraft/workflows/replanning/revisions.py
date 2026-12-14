"""Checkpoint-bound revisions to the unfinished part of an admitted v5 execution."""
import json
from dataclasses import dataclass

from pydantic import ValidationError

from flowcraft.artifacts.data_transform import DATA_TOOLS
from flowcraft.artifacts.json_selection import JSON_SELECT
from flowcraft.execution.file_policy import Conflict
from flowcraft.workflows.definition import (FIXED_FILE_KINDS, TOOLS, EdgeSpec, NodeSpec, OutputRef,
                                         RevisedExecutionSpec, ValidatedWorkflow, WorkflowInvalid, resolve_inputs)
from flowcraft.workflows.replanning.table_routes import (TABLE_TOOL_ALTERNATIVES, TableRouteDecision,
                                                       can_replace_table_tool, propose_table_route)


LEGACY_STRATEGY = 'native-evidence-v1'
STRATEGY = 'native-evidence-v2'


@dataclass
class AdoptedRevision:
    validated: ValidatedWorkflow
    history: list


@dataclass
class PendingBranches:
    checkpoint_id: str


@dataclass
class DeclinedArchive:
    node_id: str


class PlanDecisionRequired(Exception):
    """This branch already has a checkpointed decision, so do not dispatch its tool."""


def enabled(manifest):
    return manifest.get('adaptive_planning') in (LEGACY_STRATEGY, STRATEGY)


def load_history(control, manifest):
    if 'purpose_workflow' not in manifest:
        return []
    raw = control.setting('plan_revisions')
    marker = manifest.get('adaptive_planning')
    if raw is None and marker is None:
        return []  # A run admitted before runtime revisions retains its original execution.
    if raw is None or not enabled(manifest):
        raise Conflict('The run and its bound revision strategy differ')
    journal = json.loads(raw)
    if marker != journal.get('strategy', LEGACY_STRATEGY):
        raise Conflict('The run and its bound revision strategy differ')
    if journal['base'] != manifest['version']:
        raise Conflict('The plan revisions belong to a different execution')
    return journal['entries']


def verify_checkpoint_progress(spec, values):
    completed = values.get('completed')
    outputs = values.get('outputs')
    if not isinstance(completed, list) or not isinstance(outputs, dict):
        raise Conflict('The checkpoint has no completed steps or outputs record')
    finished = set(completed)
    if (len(finished) != len(completed) or finished != outputs.keys()
            or not finished <= {node.id for node in spec.nodes}
            or any(edge.target in finished and edge.source not in finished for edge in spec.edges)):
        raise Conflict('Completed steps and checkpoint outputs differ from the execution graph')
    return finished


def verify_revision_boundary(spec, snapshot, step, added_steps=()):
    completed = verify_checkpoint_progress(spec, snapshot.values)
    if (tuple(snapshot.next) != (step,) or not any(node.id == step for node in spec.nodes)
            or step in completed or completed.intersection(added_steps)
            or any(edge.target == step and edge.source not in completed and edge.source not in added_steps
                   for edge in spec.edges)):
        raise Conflict('The plan adjustment does not match an unfinished step at the checkpoint')


def _replace_step(spec, node_id, replacement, prerequisite):
    original = next((node for node in spec.nodes if node.id == node_id), None)
    if not isinstance(original, NodeSpec) or replacement.id != node_id:
        raise Conflict('A revised step must keep its original identity')
    if replacement.inputs.get('target') != original.inputs.get('target'):
        raise Conflict('A plan revision cannot change the publication target')
    if replacement.tool != original.tool:
        if (TABLE_TOOL_ALTERNATIVES.get(original.tool) != replacement.tool or prerequisite is not None
                or not can_replace_table_tool(original)):
            raise Conflict('The tool has no admitted replacement for this revision')
        prior = TOOLS[original.tool]
        alternate = TOOLS[replacement.tool]
        if ((prior.effect, prior.retry, prior.outputs, prior.path_output_from, FIXED_FILE_KINDS.get(original.tool)) !=
                (alternate.effect, alternate.retry, alternate.outputs, alternate.path_output_from,
                 FIXED_FILE_KINDS.get(replacement.tool))
                or any(replacement.inputs.get(key) != original.inputs.get(key) for key in ('source', 'expected_sha256'))):
            raise Conflict('The replacement changes the step input, output or effect contract')
    elif prerequisite is not None:
        if (original.tool not in DATA_TOOLS or prerequisite.tool != JSON_SELECT
                or prerequisite.id.casefold() in {node.id.casefold() for node in spec.nodes}
                or prerequisite.inputs.get('target') is not None
                or any(prerequisite.inputs.get(key) != original.inputs.get(key) for key in ('source', 'expected_sha256'))
                or replacement.inputs != {**original.inputs, 'source': {'node': prerequisite.id, 'output': 'path'},
                                          'expected_sha256': {'node': prerequisite.id, 'output': 'sha256'}}):
            raise Conflict('The inserted step must prepare the original input inside the run')
    elif replacement.inputs != original.inputs:
        if original.tool not in DATA_TOOLS or replacement.inputs != {
                **original.inputs, 'record_mapping': replacement.inputs.get('record_mapping')}:
            raise Conflict('The revision changes unrelated step inputs')
    index = spec.nodes.index(original)
    inserted = (prerequisite, replacement) if prerequisite else (replacement,)
    nodes = [*spec.nodes[:index], *inserted, *spec.nodes[index + 1:]]
    edges = list(spec.edges)
    if prerequisite:
        # The new preparation inherits every original prerequisite, including order-only edges.
        edges.extend(EdgeSpec(source=edge.source, target=prerequisite.id) for edge in spec.edges if edge.target == node_id)
        edges.append(EdgeSpec(source=prerequisite.id, target=node_id))
    try:
        return RevisedExecutionSpec.model_validate({**spec.model_dump(mode='json'), 'nodes': nodes, 'edges': edges})
    except ValidationError:
        raise Conflict('The revised graph does not fit the execution contract') from None


def apply_route(spec, row):
    try:
        prerequisite = NodeSpec.model_validate(row['prerequisite']) if row['prerequisite'] else None
        replacement = NodeSpec.model_validate(row['replacement'])
    except ValidationError:
        raise Conflict('The saved revision has an invalid step') from None
    if row['added_steps'] != ([prerequisite.id] if prerequisite else []):
        raise Conflict('The saved revision has an inconsistent list of inserted steps')
    return _replace_step(spec, row['node_id'], replacement, prerequisite)


def active_routes(history):
    routes = {}
    for row in history:
        if row['method'] == 'manual_edit':
            routes = {step: routes[step] for step in row['edit']['carry']}
        else:
            routes[row['node_id']] = row
    return routes


def rebuild_execution_graph(base, history):
    spec = base
    routes = {}
    for index, row in enumerate(history, 1):
        if row['revision'] != index or row['parent'] != spec.digest or row['node_id'] in routes:
            raise Conflict('The plan revision chain is inconsistent')
        if row['method'] == 'manual_edit':
            from flowcraft.workflows.paused_edit import replay_edit
            spec, routes = replay_edit(spec, row, routes)
        else:
            spec = apply_route(spec, row)
            routes[row['node_id']] = row
        if spec.digest != row['version']:
            raise Conflict('The saved plan revision changed')
    return spec


def summarize_history(history):
    fields = ('revision', 'node_id', 'method', 'reason', 'added_steps', 'checkpoint_id', 'evidence_sha256', 'version',
              'previous_tool', 'replacement_tool')
    active = active_routes(history)
    summary = []
    for row in history:
        item = {key: row[key] for key in (*fields, 'selected') if key in row}
        if row['method'] == 'manual_edit':
            item['invalidated_steps'] = row['edit']['invalidated_steps']
        if row['method'] != 'manual_edit' and active.get(row['node_id']) is not row:
            item['superseded'] = True
        summary.append(item)
    return summary


def accepts_choice(decision, choice):
    return choice in (decision.get('options') or ()) or (decision.get('kind') == 'browser_archive'
                                                        and choice == decision.get('decline_option'))


def _commit_revision(control, manifest, history, snapshot, checked, parent, replacement, prerequisite, *,
                     method, reason, evidence_sha256, choice, previous_tool=None):
    row = {'revision': len(history) + 1, 'node_id': replacement.id, 'reason': reason,
           'method': method, 'added_steps': [prerequisite.id] if prerequisite else [],
           'checkpoint_id': snapshot.config['configurable']['checkpoint_id'],
           'parent': parent, 'version': checked.spec.digest, 'evidence_sha256': evidence_sha256,
           'replacement': replacement.model_dump(mode='json'),
           'prerequisite': prerequisite.model_dump(mode='json') if prerequisite else None}
    if previous_tool is not None and previous_tool != replacement.tool:
        row.update(previous_tool=previous_tool, replacement_tool=replacement.tool)
    if choice is not None:
        row['selected'] = choice
    current = [*history, row]
    with control.db() as db:
        db.execute('BEGIN IMMEDIATE')
        saved = db.execute("SELECT value FROM settings WHERE key='plan_revisions'").fetchone()
        old = json.loads(saved[0]) if saved else {}
        if (old.get('base') != manifest['version'] or old.get('entries') != history
                or old.get('strategy', LEGACY_STRATEGY) != manifest['adaptive_planning']):
            raise Conflict('The plan was already revised')
        db.execute("UPDATE settings SET value=? WHERE key='plan_revisions'",
                   (json.dumps({**old, 'entries': current}, ensure_ascii=False),))
    return AdoptedRevision(checked, current)


def _browser_archive_revision(validated, control, manifest, snapshot, step, history, validate, *, decision, choice):
    from flowcraft.records import json_digest
    from flowcraft.workflows.web_collection import DECLINE_OBSERVED_ARCHIVE, USE_OBSERVED_ARCHIVE, stopped_archive_offer

    node = next(item for item in validated.spec.nodes if item.id == step)
    offer = (stopped_archive_offer(control, step) if getattr(node, 'tool', None) == 'browser.collect'
             and step not in active_routes(history) else None)
    if not offer:
        if choice is not None:
            raise Conflict('The observed archive is no longer available')
        return None
    digest = json_digest(offer)
    if choice is None:
        return {'node_id': step, 'kind': 'browser_archive', 'evidence_sha256': digest,
                'reason': f"下一页返回 HTTP {offer['http_status']}。本页提供了同一站点的备用归档。",
                'archive_label': offer['label'], 'archive_scope': offer['scope_text'],
                'options': [USE_OBSERVED_ARCHIVE], 'decline_option': DECLINE_OBSERVED_ARCHIVE}
    if (decision.get('kind') != 'browser_archive' or decision.get('node_id') != step
            or decision.get('evidence_sha256') != digest):
        raise Conflict('The observed archive changed')
    if choice == DECLINE_OBSERVED_ARCHIVE:
        return DeclinedArchive(step)
    if choice != USE_OBSERVED_ARCHIVE:
        raise Conflict('The archive choice is unavailable')
    revised = validate(_replace_step(validated.spec, step, node, None))
    return _commit_revision(control, manifest, history, snapshot, revised, validated.spec.digest, node, None,
                            method='browser.archive', reason=f"经确认改用「{offer['label']}」，从已核验记录继续采集。",
                            evidence_sha256=digest, choice=choice)


def resolve_plan_change(validated, policy, control, manifest, snapshot, failure, history, validate, *, decision=None, choice=None):
    """Run only between actions, after the caller checks the run's side-effect ledgers."""
    if not failure or len(snapshot.next) != 1:
        return None
    step, = snapshot.next
    verify_revision_boundary(validated.spec, snapshot, step)
    if failure['code'] == 'PUBLIC_WEB_COVERAGE':
        revision = _browser_archive_revision(validated, control, manifest, snapshot, step, history, validate,
                                             decision=decision, choice=choice)
        return revision or {'node_id': step, 'reason': '已有网页记录可以核对，但来源覆盖或排名尚未证实。请查看采集记录，补充可验证的来源或修订交付范围。', 'options': []}
    if failure['code'] != 'DATA_INPUT_INVALID' or step in active_routes(history):
        return None
    nodes = {node.id: node for node in validated.spec.nodes}
    original = nodes[step]
    args = resolve_inputs(validated.inputs[step], snapshot.values['outputs'], nodes=nodes)
    if not args.get('source') or not args.get('expected_sha256'):
        return None
    source = (policy.bound(args['source']) if isinstance(validated.inputs[step].source, OutputRef)
              else policy.scoped(args['source']))
    proposal = propose_table_route(original, failure, source=source,
                             expected_sha256=args['expected_sha256'], max_bytes=policy.max_bytes,
                             occupied_ids=nodes.keys(), check=control.check, choice=choice,
                             review_plan_changes=manifest['purpose_workflow'].get('review_plan_changes', False),
                             replace_tool=manifest['adaptive_planning'] == STRATEGY)
    if proposal is None:
        if choice is not None:
            raise Conflict('The selected route is no longer available')
        return None
    if choice is not None and (isinstance(proposal, TableRouteDecision) or decision.get('node_id') != step
                               or decision.get('evidence_sha256') != proposal.evidence_sha256
                               or decision.get('option_methods', {}).get(choice) != proposal.option_method):
        raise Conflict('The selected evidence or route changed')
    if isinstance(proposal, TableRouteDecision):
        result = {'node_id': step, 'reason': proposal.reason, 'evidence_sha256': proposal.evidence_sha256,
                  'options': list(proposal.options), 'option_methods': proposal.option_methods}
        if proposal.option_counts is not None:
            result['option_counts'] = proposal.option_counts
        return result
    added = proposal.prerequisite
    revision = _replace_step(validated.spec, step, proposal.replacement, added)
    try:
        checked = validate(revision)
    except WorkflowInvalid:
        raise Conflict('The revised plan is incompatible with the workflow') from None
    return _commit_revision(control, manifest, history, snapshot, checked, validated.spec.digest,
                            proposal.replacement, added, method=added.tool if added else proposal.replacement.tool,
                            reason=proposal.reason, evidence_sha256=proposal.evidence_sha256, choice=choice,
                            previous_tool=original.tool)
