"""Checkpoint-bound revisions to the unfinished part of an admitted v5 execution."""
import json
from dataclasses import dataclass

from pydantic import ValidationError

from flowcraft.artifacts.data_transform import DATA_TOOLS, DATA_TRANSFORM
from flowcraft.artifacts.json_selection import JSON_SELECT
from flowcraft.execution.file_policy import Conflict
from flowcraft.workflows.definition import (CONTENT_PROCESS, FIXED_FILE_KINDS, TOOLS, EdgeSpec, NodeSpec, OutputRef,
                                         RevisedExecutionSpec, ValidatedWorkflow, WorkflowInvalid, resolve_inputs)
from flowcraft.workflows.replanning.table_routes import (TABLE_TOOL_ALTERNATIVES, TableRouteDecision,
                                                       can_replace_table_tool, propose_table_route)
from flowcraft.workflows.replanning.column_routes import COLUMN_BINDING, COLUMN_FAILURES, column_options, rebind_column
from flowcraft.workflows.replanning.chart_routes import BAR_CHART, CHART_FAILURES, as_bar_chart, trial_bar_chart
from flowcraft.workflows.replanning.scope import downstream, local_change_allowed, repair_scope
from flowcraft.workflows.replanning import pagination
from flowcraft.workflows.nodes import material_dispatch


LEGACY_STRATEGY = 'native-evidence-v1'
TABLE_STRATEGY = 'native-evidence-v2'
COLUMN_STRATEGY = 'native-evidence-v3'
STRATEGY = 'native-evidence-v4'


def supports_columns(manifest):
    return manifest.get('adaptive_planning') in (COLUMN_STRATEGY, STRATEGY)


def repairable_failure(manifest, code):
    return (code in {'DATA_INPUT_INVALID', 'PUBLIC_WEB_COVERAGE', material_dispatch.CHOICE_REQUIRED}
            or supports_columns(manifest) and code in COLUMN_FAILURES
            or manifest.get('adaptive_planning') == STRATEGY and code in CHART_FAILURES)


@dataclass
class AdoptedRevision:
    validated: ValidatedWorkflow
    history: list


@dataclass
class PendingBranches:
    checkpoint_id: str


@dataclass
class DeclinedRepair:
    node_id: str
    kind: str


class PlanDecisionRequired(Exception):
    """This branch already has a checkpointed decision, so do not dispatch its tool."""


def enabled(manifest):
    return manifest.get('adaptive_planning') in (LEGACY_STRATEGY, TABLE_STRATEGY) or supports_columns(manifest)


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
    if not supports_columns(manifest) and any(row['method'] == COLUMN_BINDING for row in journal['entries']):
        raise Conflict('Column repair was not admitted for this run')
    if marker != STRATEGY and any(row['method'] in (BAR_CHART, pagination.METHOD) for row in journal['entries']):
        raise Conflict('This operation change was not admitted for the run')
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


def _replace_step(spec, node_id, replacement, prerequisite, *, column_change=None, bar_chart=False):
    original = next((node for node in spec.nodes if node.id == node_id), None)
    if not isinstance(original, NodeSpec) or replacement.id != node_id:
        raise Conflict('A revised step must keep its original identity')
    if replacement.inputs.get('target') != original.inputs.get('target'):
        raise Conflict('A plan revision cannot change the publication target')
    if bar_chart:
        if prerequisite is not None or as_bar_chart(spec, original) != replacement:
            raise Conflict('The repair must only change the chart type')
    elif column_change is not None:
        if prerequisite is not None or rebind_column(original, *column_change) != replacement:
            raise Conflict('The repair must only change the confirmed source column')
        affected = downstream(spec, [node_id])
        if any(not local_change_allowed(node) for node in spec.nodes if node.id in affected):
            raise Conflict('A dependent step requires separate authorization')
    elif replacement.tool != original.tool:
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
    if row['method'] == material_dispatch.METHOD:
        original = next((node for node in spec.nodes if node.id == row['node_id']), None)
        if (replacement != original or replacement.tool != CONTENT_PROCESS or prerequisite is not None
                or not (replacement.inputs.get('agent') or {}).get('dispatch')
                or not row.get('selected') or not row.get('evidence_sha256')):
            raise Conflict('A dispatch decision must preserve the original step and its authority')
        return spec
    column_change = (row.get('requested_column'), row.get('selected')) if row['method'] == COLUMN_BINDING else None
    if row['method'] == BAR_CHART and row.get('selected') != 'bar':
        raise Conflict('Missing confirmation of the chart type')
    if row['method'] == pagination.METHOD and (row.get('selected') != pagination.USE_PAGE
            or replacement.tool != 'browser.collect' or prerequisite is not None):
        raise Conflict('The page must be approved for the original collection step')
    return _replace_step(spec, row['node_id'], replacement, prerequisite, column_change=column_change,
                         bar_chart=row['method'] == BAR_CHART)


def _can_refine(routes, step, method):
    """Only advance from a structural repair to a binding, or a binding to presentation."""
    previous = routes.get(step, ())
    if not previous:
        return True
    if len(previous) != 1:
        return False
    row, = previous
    if method == BAR_CHART:
        return row['method'] == COLUMN_BINDING and row['replacement']['tool'] == 'data.chart'
    if method != COLUMN_BINDING:
        return False
    return (row['method'] in {DATA_TRANSFORM, JSON_SELECT} and row['replacement']['tool'] == DATA_TRANSFORM
            and bool(row['prerequisite'] or row['replacement']['inputs'].get('record_mapping')))


def _remember_route(routes, row):
    step = row['node_id']
    if not _can_refine(routes, step, row['method']):
        raise Conflict('An adopted plan repair cannot repeat or replace another choice')
    routes[step] = (*routes.get(step, ()), row)


def active_routes(history):
    routes = {}
    for row in history:
        if row['method'] == 'manual_edit':
            routes = {step: routes[step] for step in row['edit']['carry']}
        else:
            _remember_route(routes, row)
    return routes


def rebuild_execution_graph(base, history):
    spec = base
    routes = {}
    for index, row in enumerate(history, 1):
        if row['revision'] != index or row['parent'] != spec.digest:
            raise Conflict('The plan revision chain is inconsistent')
        if row['method'] == 'manual_edit':
            from flowcraft.workflows.paused_edit import replay_edit
            spec, routes = replay_edit(spec, row, routes)
        else:
            _remember_route(routes, row)
            spec = apply_route(spec, row)
        if spec.digest != row['version']:
            raise Conflict('The saved plan revision changed')
    return spec


def summarize_history(history):
    fields = ('revision', 'node_id', 'method', 'reason', 'added_steps', 'checkpoint_id', 'evidence_sha256', 'version',
              'previous_tool', 'replacement_tool', 'requested_column', 'repair_scope')
    active = active_routes(history)
    summary = []
    for row in history:
        item = {key: row[key] for key in (*fields, 'selected') if key in row}
        if row['method'] == 'manual_edit':
            item['invalidated_steps'] = row['edit']['invalidated_steps']
        if row['method'] != 'manual_edit' and not any(row is item for item in active.get(row['node_id'], ())):
            item['superseded'] = True
        summary.append(item)
    return summary


def accepts_choice(decision, choice):
    return isinstance(choice, str) and (choice in (decision.get('options') or ())
            or decision.get('kind') in ('browser_archive', 'browser_page', 'chart_type', material_dispatch.METHOD)
            and choice == decision.get('decline_option'))


def _commit_revision(control, manifest, history, snapshot, checked, parent, replacement, prerequisite, *,
                     method, reason, evidence_sha256, choice, previous_tool=None, requested_column=None):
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
    if requested_column is not None:
        row['requested_column'] = requested_column
    if supports_columns(manifest):
        row['repair_scope'] = repair_scope(checked.spec, snapshot.values['completed'], replacement.id)
        # An inserted prerequisite is part of the repair, not an independent branch.
        row['repair_scope']['independent'] -= len(row['added_steps'])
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


def _browser_page_revision(validated, control, manifest, snapshot, step, history, validate, *, decision, choice):
    from flowcraft.records import json_digest
    from flowcraft.workflows.web_collection import _state_key

    if (manifest.get('adaptive_planning') != STRATEGY
            or manifest.get('browser_page_strategy') != pagination.STRATEGY
            or not pagination.eligible(validated.inputs[step]) or step in active_routes(history)):
        return None
    state = json.loads(control.setting(_state_key(step)) or '{}')
    offer = pagination.stopped_offer(control, step, state)
    if not offer:
        if choice is not None:
            raise Conflict('The observed page is no longer available')
        return None
    digest = json_digest(offer)
    preview = {'node_id': step, 'kind': 'browser_page', 'evidence_sha256': digest,
               'page_number': offer['page'], 'page_count': offer['pages'],
               'collected': offer['retained'], 'total': offer['total'],
               'options': [pagination.USE_PAGE], 'decline_option': pagination.DECLINE_PAGE}
    if choice is None:
        return {**preview, 'reason': f'「下一页」链接已失效。同一列表还提供了第 {offer["page"]} 页的直接入口。'}
    if not decision or any(decision.get(k) != v for k, v in preview.items()):
        raise Conflict('Page or retained records changed since the review')
    if choice == pagination.DECLINE_PAGE:
        return DeclinedRepair(step, preview['kind'])
    if choice != pagination.USE_PAGE:
        raise Conflict('The observed page was not selected')
    node = next(n for n in validated.spec.nodes if n.id == step)
    checked = validate(_replace_step(validated.spec, step, node, None))
    return _commit_revision(control, manifest, history, snapshot, checked, validated.spec.digest, node, None,
                            method=pagination.METHOD, evidence_sha256=digest, choice=choice,
                            reason=f'经确认，保留已采集的 {offer["retained"]} 条记录，从第 {offer["page"]} 页继续。')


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
        return DeclinedRepair(step, 'browser_archive')
    if choice != USE_OBSERVED_ARCHIVE:
        raise Conflict('The archive choice is unavailable')
    revised = validate(_replace_step(validated.spec, step, node, None))
    return _commit_revision(control, manifest, history, snapshot, revised, validated.spec.digest, node, None,
                            method='browser.archive', reason=f"经确认改用「{offer['label']}」，从已核验记录继续采集。",
                            evidence_sha256=digest, choice=choice)


def _column_revision(spec, original, source, expected_sha256, policy, control, manifest, snapshot,
                     history, validate, decision, choice):
    affected = downstream(spec, [original.id])
    if any(not local_change_allowed(node) for node in spec.nodes if node.id in affected):
        return None
    proposal = column_options(spec, original, source=source, expected_sha256=expected_sha256,
                              max_bytes=policy.max_bytes, check=control.check)
    if proposal is None:
        if choice is not None:
            raise Conflict('No compatible column is available')
        return None
    if choice is None:
        return {'kind': COLUMN_BINDING, 'node_id': original.id, 'evidence_sha256': expected_sha256,
                'requested_column': proposal.requested, 'column_usage': proposal.usage,
                'checked_steps': list(proposal.checked_steps), 'downstream_rejections': proposal.downstream_rejections,
                'reason': f'{proposal.usage}需要的「{proposal.requested}」无法唯一匹配。请确认应使用哪一列。',
                'options': list(proposal.replacements)}
    if (not decision or decision.get('kind') != COLUMN_BINDING or decision.get('node_id') != original.id
            or decision.get('requested_column') != proposal.requested
            or decision.get('evidence_sha256') != expected_sha256
            or choice not in decision.get('options', ()) or choice not in proposal.replacements):
        raise Conflict('The chosen column no longer matches the admitted step and source')
    replacement = proposal.replacements[choice]
    revision = _replace_step(spec, original.id, replacement, None, column_change=(proposal.requested, choice))
    try:
        checked = validate(revision)
    except WorkflowInvalid:
        raise Conflict('The selected column is incompatible with the admitted plan') from None
    return _commit_revision(control, manifest, history, snapshot, checked, spec.digest, replacement, None,
                            method=COLUMN_BINDING, requested_column=proposal.requested,
                            reason=f'经确认，{proposal.usage}使用「{choice}」代替「{proposal.requested}」。',
                            evidence_sha256=expected_sha256, choice=choice)


def _chart_revision(spec, original, source, args, policy, control, manifest, snapshot, history, validate,
                    failure, decision, choice):
    replacement = trial_bar_chart(spec, original, source, args, max_bytes=policy.max_bytes, check=control.check)
    if replacement is None:
        if choice is not None:
            raise Conflict('No verified replacement chart is available')
        return None
    reason = ('饼图绘制工具不可用。' if failure['code'] == 'PIE_RENDERER_UNAVAILABLE'
              else '分类过多或数值不符合饼图要求。')
    offer = {'kind': 'chart_type', 'node_id': original.id, 'evidence_sha256': args['expected_sha256'],
             'reason': reason + '已在本机试绘条形图，是否改用这种方式展示原数据？',
             'options': ['bar'], 'decline_option': 'decline_chart'}
    if choice is None:
        return offer
    if not decision or any(decision.get(k) != v for k, v in offer.items() if k != 'reason'):
        raise Conflict('The proposed chart is no longer current')
    if choice == offer['decline_option']:
        return DeclinedRepair(original.id, offer['kind'])
    if choice != 'bar':
        raise Conflict('Only a bar chart is available for this change')
    try:
        checked = validate(_replace_step(spec, original.id, replacement, None, bar_chart=True))
    except WorkflowInvalid:
        raise Conflict('The selected chart is incompatible with the admitted plan') from None
    return _commit_revision(control, manifest, history, snapshot, checked, spec.digest, replacement, None,
                            method=BAR_CHART, reason=reason + '经确认改绘条形图，保留分类、原始数值和保存位置。',
                            evidence_sha256=args['expected_sha256'], choice=choice)


def _dispatch_revision(validated, policy, control, manifest, snapshot, step, history, decision, choice):
    # Confirm a binding, not a replacement tool. Keep the executable and grant identical.
    nodes = {node.id: node for node in validated.spec.nodes}
    original = nodes[step]
    inputs = validated.inputs[step]
    if (getattr(original, 'tool', None) != CONTENT_PROCESS or not inputs.agent or not inputs.agent.dispatch
            or step in active_routes(history)):
        raise Conflict('This step has no open dispatch choice')
    args = resolve_inputs(inputs, snapshot.values['outputs'], nodes=nodes)
    plan = material_dispatch.inspect_material(policy, args, control.check)
    offer = material_dispatch.review_offer(control, step, plan, inputs.agent.dispatch)
    if choice is None:
        return offer
    if not decision or any(decision.get(key) != value for key, value in offer.items()):
        raise Conflict('The material or its suggested binding changed')
    if choice == material_dispatch.DECLINE:
        return DeclinedRepair(step, material_dispatch.METHOD)
    if choice not in offer['options']:
        raise Conflict('The chosen binding is outside the reviewed options')
    label = offer['option_labels'][choice]
    return _commit_revision(control, manifest, history, snapshot, validated, validated.spec.digest, original, None,
                            method=material_dispatch.METHOD, reason=f'经确认，本次使用「{label}」处理材料。',
                            evidence_sha256=plan.source['sha256'], choice=choice)


def resolve_plan_change(validated, policy, control, manifest, snapshot, failure, history, validate, *, decision=None, choice=None):
    """Run only between actions, after the caller checks the run's side-effect ledgers."""
    if not failure or len(snapshot.next) != 1:
        return None
    step, = snapshot.next
    verify_revision_boundary(validated.spec, snapshot, step)
    if failure.get('node_id', step) != step:
        return None
    if failure['code'] == material_dispatch.CHOICE_REQUIRED:
        return _dispatch_revision(validated, policy, control, manifest, snapshot, step, history, decision, choice)
    if failure['code'] == 'PUBLIC_WEB_COVERAGE':
        page = _browser_page_revision(validated, control, manifest, snapshot, step, history, validate,
                                      decision=decision, choice=choice)
        if page is not None:
            return page
        revision = _browser_archive_revision(validated, control, manifest, snapshot, step, history, validate,
                                             decision=decision, choice=choice)
        return revision or {'node_id': step, 'reason': '已有网页记录可以核对，但来源覆盖或排名尚未证实。请查看采集记录，补充可验证的来源或修订交付范围。', 'options': []}
    column_failure = supports_columns(manifest) and failure['code'] in COLUMN_FAILURES
    chart_failure = manifest['adaptive_planning'] == STRATEGY and failure['code'] in CHART_FAILURES
    method = BAR_CHART if chart_failure else COLUMN_BINDING if column_failure else None
    if (not method and failure['code'] != 'DATA_INPUT_INVALID'
            or not _can_refine(active_routes(history), step, method)):
        return None
    nodes = {node.id: node for node in validated.spec.nodes}
    original = nodes[step]
    if not isinstance(original, NodeSpec):
        return None
    args = resolve_inputs(validated.inputs[step], snapshot.values['outputs'], nodes=nodes)
    if not args.get('source') or not args.get('expected_sha256'):
        return None
    source = (policy.bound(args['source']) if isinstance(validated.inputs[step].source, OutputRef)
              else policy.scoped(args['source']))
    if chart_failure:
        return _chart_revision(validated.spec, original, source, args, policy, control, manifest, snapshot,
                               history, validate, failure, decision, choice)
    if column_failure:
        return _column_revision(validated.spec, original, source, args['expected_sha256'], policy,
                                control, manifest, snapshot, history, validate, decision, choice)
    proposal = propose_table_route(original, failure, source=source,
                             expected_sha256=args['expected_sha256'], max_bytes=policy.max_bytes,
                             occupied_ids=nodes.keys(), check=control.check, choice=choice,
                             review_plan_changes=manifest['purpose_workflow'].get('review_plan_changes', False),
                             replace_tool=(not manifest['purpose_workflow'].get('goal_checks', {}).get(step)
                                           and (manifest['adaptive_planning'] == TABLE_STRATEGY
                                                or supports_columns(manifest))))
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
