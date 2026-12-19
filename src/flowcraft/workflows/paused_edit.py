"""Checkpoint-bound author edits. The admission files remain immutable.

The revision journal records intent first. A pending edit is finished only by
rebinding a new LangGraph checkpoint and publishing the paused report. No tool
or model is invoked during a preview, an edit, or crash reconciliation.
"""
import json
from pathlib import Path

from langgraph.graph import START

from flowcraft.execution.action_ledger import Ledger
from flowcraft.execution.control import RuntimeControl, executor_lock
from flowcraft.execution.file_policy import Conflict
from flowcraft.records import json_digest
from flowcraft.workflows import runner
from flowcraft.workflows.canvas_layout import checked_layout
from flowcraft.workflows.plan_diff import describe_changes
from flowcraft.workflows.definition import ContentProcessInputs, OutputRef, ValidatedWorkflow, validate_workflow
from flowcraft.workflows.replanning.scope import downstream, local_change_allowed
from flowcraft.workflows.purpose.business_agents import agent_progress
from flowcraft.workflows.purpose.definition import PurposeWorkflowSpec, compile_purpose
from flowcraft.workflows.purpose.execution_plan import (
    prepare_purpose, purpose_manifest, purpose_progress,
    read_purpose_snapshot, restore_computer_tasks, run_deliverables,
)
from flowcraft.workflows.purpose.task_progress import freeze_requirements, task_progress
from flowcraft.workflows.purpose.goal_contracts import freeze_goal_checks
from flowcraft.workflows.purpose.goal_review import preview_checks
from flowcraft.workflows.replanning import revisions


class PausedEditConflict(Conflict):
    """Only fixed, user-facing messages are exposed by the HTTP handler."""


def _last_edit(history):
    return next((row for row in reversed(history) if row['method'] == 'manual_edit'), None)


def effective_manifest(manifest, history):
    row = _last_edit(history)
    if not row:
        return manifest
    edit = row['edit']
    return {**manifest, 'purpose_workflow': edit['purpose'], 'schedule': edit['schedule'],
            'edit_revision': row['revision'], 'delivery_archive': bool(edit['purpose']['deliverable_sources'])}


def project_edited_run(run_dir, job):
    """Use the committed run-local document rather than the on-disk authoring file."""
    if not job.get('edit_revision'):
        return
    manifest, base = runner.saved_run(run_dir)
    history = revisions.load_history(RuntimeControl(run_dir, create=False), manifest)
    spec = revisions.rebuild_execution_graph(base, history)
    row = _last_edit(history)
    if not row or row['revision'] != job['edit_revision']:
        raise Conflict('Run and edit journal disagree')
    edit = row['edit']
    job.update(workflow=spec.model_dump(mode='json'), purpose_document=edit['workflow'],
               purpose_workflow=edit['purpose'], editing_layout=edit['layout'])


def _execution_edges(validated):
    """Project the actual revised graph, including inserted preparation and ordering edges."""
    data = set()
    for target, inputs in validated.inputs.items():
        if isinstance(inputs, ContentProcessInputs):
            refs = (material.source for material in inputs.materials.values())
        else:
            refs = (value for _, value in inputs)
        data.update((source.node, target) for source in refs if isinstance(source, OutputRef))
    return [{'source': edge.source, 'target': edge.target,
             'kind': 'data' if (edge.source, edge.target) in data else 'order'}
            for edge in validated.spec.edges]


def _affected(old, new, changed_goals=()):
    """Compare compiled inputs and order edges, then invalidate downstream."""
    previous = {node.id: node for node in old.nodes}
    current = {node.id: node for node in new.nodes}
    changed = {key for key in previous.keys() | current.keys() if previous.get(key) != current.get(key)}
    changed.update(changed_goals)
    before = {(edge.source, edge.target) for edge in old.edges}
    after = {(edge.source, edge.target) for edge in new.edges}
    changed.update(target for _, target in before ^ after)
    return downstream(new, changed)


def _check_capabilities(old, new, changed):
    # An unchanged model/desktop node with different upstream data would
    # silently change the material covered by the original authorization.
    for node in (*old.nodes, *new.nodes):
        if node.id not in changed:
            continue
        if not local_change_allowed(node):
            raise PausedEditConflict('修改会影响需要单独授权的操作或材料。请保留相关分支，或另开一次运行并重新授权。')


def _carry(candidate, routes, carry):
    if not set(carry) <= routes.keys():
        raise Conflict('An adopted route is missing')
    for step in carry:
        for route in routes[step]:
            candidate = revisions.apply_route(candidate, route)
    return candidate


def replay_edit(previous, row, routes):
    edit = row['edit']
    if (json_digest(edit) != row['evidence_sha256'] or edit['parent'] != previous.digest
            or edit['checkpoint_id'] != row['checkpoint_id']):
        raise Conflict('Paused edit identity changed')
    workflow = PurposeWorkflowSpec.model_validate(edit['workflow'])
    compiled = compile_purpose(workflow)
    if (workflow.digest != edit['purpose']['version'] or compiled.trace != edit['purpose']['trace']
            or freeze_goal_checks(workflow, compiled.trace) != edit['purpose'].get('goal_checks', {})):
        raise Conflict('Paused edit lineage changed')
    candidate = _carry(compiled.execution, routes, edit['carry'])
    _check_capabilities(previous, candidate, _affected(previous, candidate, edit.get('changed_goals', ())))
    return candidate, {step: routes[step] for step in edit['carry']}


def _checkpoint(run_dir, validated, manifest, ledger, policy):
    return runner.graph_for(validated, policy, ledger, run_dir / 'checkpoints.sqlite3',
                            lambda *a, **kw: None, manifest=manifest)


def _check_effects(run_dir, manifest, spec, ledger, control):
    if (ledger.undecided_effects(manifest['run_id']) or runner.requires_workflow_route_review(run_dir, spec)
            or runner._content_request_unconfirmed(control, runner.content_step_ids(spec))):
        raise PausedEditConflict('上次操作的结果尚未确认，请先核对执行记录。')


def _plan(run_dir, manifest, base, history, control, expected_checkpoint, workflow, layout, capabilities):
    report = json.loads((run_dir / 'report.json').read_bytes())
    if report['status'] == 'RUNNING' and control.manual_pause_checkpoint():
        # A worker may exit between committing its pause receipt and publishing the report.
        report = runner.workflow_status(run_dir, _stopped=True)
    if (not revisions.enabled(manifest) or not manifest['purpose_workflow'].get('agents')
            or report['status'] != 'PAUSED' or report.get('checkpoint_id') != expected_checkpoint
            or not expected_checkpoint or control.manual_pause_checkpoint() != expected_checkpoint
            or report.get('plan_decision') or report.get('pending_approval')
            or not runner.report_matches_manifest(report, manifest)
            or report.get('plan_revisions', []) != revisions.summarize_history(history)):
        raise PausedEditConflict('暂停位置或计划已更新，请重新打开这次运行。')
    control.check()
    tasks = restore_computer_tasks(run_dir, manifest, base, capabilities)
    current = revisions.rebuild_execution_graph(base, history)
    active = effective_manifest(manifest, history)
    policy = runner.workflow_file_policy(Path(manifest['workspace']))
    old = validate_workflow(current, policy, artifact_tasks=tasks, allow_content=True, runtime_revision=True)
    ledger = Ledger(run_dir / 'actions.sqlite3')
    _check_effects(run_dir, manifest, current, ledger, control)
    with _checkpoint(run_dir, old, active, ledger, policy) as graph:
        snapshot = graph.get_state({'configurable': {'thread_id': manifest['run_id']}})
    state = snapshot.values
    if (not snapshot.next or snapshot.config['configurable']['checkpoint_id'] != expected_checkpoint
            or state.get('run_id') != manifest['run_id'] or state.get('version') != manifest['version']
            or state.get('plan_revision', 0) != len(history) or state.get('plan_blocks')
            or state.get('revision_version', manifest['version']) != current.digest):
        raise PausedEditConflict('当前检查点与执行计划不一致，请重新核对。')
    completed = revisions.verify_checkpoint_progress(current, state)
    runner.verify_outputs(policy, state, current)

    compiled, new_tasks = prepare_purpose(workflow, capabilities)
    validate_workflow(compiled.execution, policy, artifact_tasks=new_tasks, allow_content=True)
    frozen = purpose_manifest(workflow, compiled, new_tasks)
    for key in ('computer_steps', 'computer_admissions'):
        if frozen[key] != active['purpose_workflow'][key]:
            raise PausedEditConflict('此次编辑会改变已授权的电脑操作，请新建运行并重新授权。')
    if active['purpose_workflow'].get('review_plan_changes'):
        frozen['review_plan_changes'] = True
    # Keep previous table selections only where the entire dependency chain is unchanged.
    last = _last_edit(history)
    previous_document = (last['edit']['workflow'] if last else
                         read_purpose_snapshot(run_dir, manifest, base).model_dump(mode='json'))
    previous_authoring = compile_purpose(previous_document).execution if last else base
    prior_goals = active['purpose_workflow'].get('goal_checks', {})
    next_goals = frozen.get('goal_checks', {})
    changed_goals = sorted(key for key in prior_goals.keys() | next_goals.keys()
                           if prior_goals.get(key) != next_goals.get(key))
    modified = _affected(previous_authoring, compiled.execution, changed_goals)
    routes = revisions.active_routes(history)
    carry = [step for step in routes if step not in modified]
    candidate = _carry(compiled.execution, routes, carry)
    validated = validate_workflow(candidate, policy, artifact_tasks=new_tasks,
                                  allow_content=True, runtime_revision=True)
    changed = _affected(current, candidate, changed_goals)
    # A breakpoint follows an operation, not a row number. Parameter edits keep it.
    # Reusing a step id for a different tool or a different card must not silently move it.
    stops = control.breakpoint_report()
    targets = [*stops['pause_before'], stops.get('paused_before')]
    prior_nodes = {node.id: node.tool for node in current.nodes}
    next_nodes = {node.id: node.tool for node in candidate.nodes}
    old_trace = active['purpose_workflow']['trace']['steps']
    new_trace = frozen['trace']['steps']
    def origin(trace, key):
        value = trace.get(key, {})
        return value.get('node'), value.get('step')
    invalidated_stops = [key for key in targets if key and (
        key not in next_nodes or prior_nodes.get(key) != next_nodes[key]
        or origin(old_trace, key) != origin(new_trace, key))]
    _check_capabilities(current, candidate, changed)
    if runner.uses_public_browser(candidate):
        runner._saved_browser_authorization(control, manifest, validated)
    if any(ledger.get_proposal(manifest['run_id'], step) for step in changed):
        raise PausedEditConflict('修改会影响已经准备或完成的写入。请保留该分支，避免重复提交。')
    for node in current.nodes:
        if node.id in completed & changed and node.inputs.get('target') is not None:
            raise PausedEditConflict('修改会使已经写出的文件失效。请保留该分支，或另开一次运行。')
    before_deliveries = run_deliverables(current, active)
    after_deliveries = run_deliverables(candidate, {'purpose_workflow': frozen})
    captured = {item.source.node for item in before_deliveries} & completed
    selected = {item.source.node for item in after_deliveries} & completed
    deliveries_changed = (current.deliverables != candidate.deliverables
                          or active['purpose_workflow']['deliverable_sources'] != frozen['deliverable_sources'])
    if captured & changed or (deliveries_changed and (captured or selected - changed)):
        raise PausedEditConflict('交付清单涉及已经完成的步骤，请保留已归档的交付及其来源。')
    frozen['requirements'] = freeze_requirements(workflow, frozen, after_deliveries)
    kept = completed - changed
    pending = [key for key in validated.order if key not in kept]
    if not pending:
        raise PausedEditConflict('调整后没有待执行的步骤，请保留至少一个待执行步骤。')
    edit = dict(parent=current.digest, checkpoint_id=expected_checkpoint, run_id=manifest['run_id'],
                workflow=workflow.model_dump(mode='json'), layout=layout, purpose=frozen,
                carry=carry, schedule=list(validated.order),
                retained_steps=[step for step in state['completed'] if step in kept],
                invalidated_steps=[step for step in state['completed'] if step in changed],
                invalidated_breakpoints=invalidated_stops,
                affected_steps=[step for step in validated.order if step in changed],
                pending_steps=pending)
    if changed_goals:
        edit['changed_goals'] = changed_goals
    retained = {key: state['outputs'][key] for key in kept}
    issues, waiting = preview_checks(validated, frozen, retained, policy, control.check)
    return edit, validated, previous_document, issues, waiting


def _append_intent(control, manifest, history, row):
    with control.db() as db:
        db.execute('BEGIN IMMEDIATE')
        current = json.loads(db.execute("SELECT value FROM settings WHERE key='plan_revisions'").fetchone()[0])
        if (current.get('base') != manifest['version'] or current['entries'] != history
                or db.execute("SELECT 1 FROM settings WHERE key IN ('cancelled','pending_edit')").fetchone()):
            raise PausedEditConflict('运行已改变，请刷新后重新预览。')
        current['entries'].append(row)
        db.execute("UPDATE settings SET value=? WHERE key='plan_revisions'",
                   (json.dumps(current, ensure_ascii=False),))
        db.execute("INSERT INTO settings VALUES('pending_edit',?)", (row['request_id'],))


def finish_pending_edit(run_dir, control):
    """Called under run_lock. Each crash point is restartable without executing a step."""
    request_id = control.setting('pending_edit')
    if not request_id or control.setting('cancelled'):
        return
    manifest, base = runner.saved_run(run_dir)
    history = revisions.load_history(control, manifest)
    row = history[-1]
    if row.get('request_id') != request_id or row['method'] != 'manual_edit':
        raise Conflict('Pending edit and revision history disagree')
    spec = revisions.rebuild_execution_graph(base, history)
    effective = effective_manifest(manifest, history)
    effective['plan_revisions'] = revisions.summarize_history(history)
    edit = row['edit']
    policy = runner.workflow_file_policy(Path(manifest['workspace']))
    ledger = Ledger(run_dir / 'actions.sqlite3')
    validated = ValidatedWorkflow(spec, tuple(edit['schedule']), {})
    config = {'configurable': {'thread_id': manifest['run_id']}}
    with _checkpoint(run_dir, validated, effective, ledger, policy) as graph:
        current = graph.get_state(config)
        old_id = row['checkpoint_id']
        if current.config['configurable']['checkpoint_id'] == old_id:
            state = current.values
            if (state.get('plan_revision', 0) != len(history) - 1
                    or state.get('revision_version', manifest['version']) != row['parent']
                    or control.manual_pause_checkpoint() != old_id):
                raise Conflict('Paused revision parent differs from the checkpoint')
            kept = edit['retained_steps']
            values = {**state, 'completed': kept, 'outputs': {key: state['outputs'][key] for key in kept},
                      'reused_outputs': {k: v for k, v in state.get('reused_outputs', {}).items() if k in kept},
                      'plan_revision': len(history), 'revision_version': spec.digest, 'plan_blocks': {}}
            revisions.verify_checkpoint_progress(spec, values)
            graph.update_state(config, values, as_node=START)
            current = graph.get_state(config)
        if (current.values.get('plan_revision') != len(history)
                or current.values.get('revision_version') != spec.digest
                or current.values.get('completed') != edit['retained_steps']
                or current.values.get('run_id') != manifest['run_id'] or not current.next):
            raise Conflict('Edited checkpoint does not match the adopted plan')
        revisions.verify_checkpoint_progress(spec, current.values)
        checkpoint = current.config['configurable']['checkpoint_id']
        if control.manual_pause_checkpoint() != checkpoint:
            if removed := edit.get('invalidated_breakpoints'):
                control.rebind_manual_pause(old_id, checkpoint, invalidated_breakpoints=removed)
            else:
                control.rebind_manual_pause(old_id, checkpoint)
    report = runner.snapshot_report(effective, current, ledger, 'ManualPause')
    report.update(runtime=control.summary(), failure=None, **control.breakpoint_report())
    frozen = effective['purpose_workflow']
    report['purpose_progress'] = purpose_progress(frozen['trace'], report)
    report['business_agents'] = agent_progress(frozen, report, control=control)
    report['task_progress'] = task_progress(frozen['requirements'], report)
    runner.write_json(run_dir / 'report.json', report)
    receipt = {key: report[key] for key in ('run_id', 'status', 'version', 'checkpoint_id')}
    with control.db() as db:
        db.execute('BEGIN IMMEDIATE')
        db.execute("INSERT INTO settings VALUES(?,?)",
                   ('edit_receipt:' + request_id, json.dumps({'payload': row['payload'], 'receipt': receipt})))
        db.execute("DELETE FROM settings WHERE key='pending_edit'")
    return receipt


def _paused_edit(run_dir, *, expected_version, expected_checkpoint, workflow, layout, computer_capabilities,
                 request_id=None, preview_digest=None):
    with executor_lock(run_dir.parent), runner.run_lock(run_dir):
        manifest, base = runner.saved_run(run_dir)
        if expected_version != manifest['version']:
            raise PausedEditConflict('原运行版本已改变，请重新打开。')
        try:
            layout = checked_layout(layout, workflow).model_dump(mode='json')
        except ValueError:
            raise PausedEditConflict('画布位置与编辑后的节点不一致，请重新打开。') from None
        control = RuntimeControl.for_execution(run_dir)
        finish_pending_edit(run_dir, control)
        if request_id is not None:
            payload = json_digest([expected_version, expected_checkpoint, preview_digest,
                                   workflow.model_dump(mode='json'), layout])
            if receipt := control.setting('edit_receipt:' + request_id):
                saved = json.loads(receipt)
                if payload != saved['payload']:
                    raise PausedEditConflict('不能重复使用其他修改的确认记录。')
                return saved['receipt']
        history = revisions.load_history(control, manifest)
        edit, validated, previous, issues, waiting = _plan(
            run_dir, manifest, base, history, control, expected_checkpoint, workflow, layout, computer_capabilities)
        digest = json_digest(edit)
        if request_id is None:
            return {'preview_digest': digest, 'purpose_trace': edit['purpose']['trace'],
                    'changes': describe_changes(previous, edit['workflow']),
                    'execution_edges': _execution_edges(validated),
                    'goal_reviews': issues, 'pending_goal_steps': waiting,
                    'goals_changed': bool(edit.get('changed_goals')),
                    **{k: edit[k] for k in ('invalidated_steps', 'retained_steps', 'pending_steps',
                                             'affected_steps', 'invalidated_breakpoints')}}
        if digest != preview_digest:
            raise PausedEditConflict('计划与预览不一致，请重新检查影响范围。')
        if issues:
            raise PausedEditConflict('修改后仍有步骤不符合核对要求。请先调整处理规则或核实材料。')
        reason = (f"保留 {len(edit['retained_steps'])} 步的结果，"
                  f"原有 {len(edit['invalidated_steps'])} 步的结果不再沿用，"
                  f"接下来执行 {len(edit['pending_steps'])} 步。")
        row = dict(revision=len(history) + 1, method='manual_edit', node_id='@plan', added_steps=[],
                   checkpoint_id=expected_checkpoint, parent=edit['parent'], version=validated.spec.digest,
                   evidence_sha256=digest, reason=reason, edit=edit, request_id=request_id, payload=payload)
        _append_intent(control, manifest, history, row)
        return finish_pending_edit(run_dir, control)


def preview_paused_edit(run_dir, *, expected_version, expected_checkpoint, workflow, layout, computer_capabilities=None):
    return _paused_edit(run_dir, expected_version=expected_version, expected_checkpoint=expected_checkpoint,
                        workflow=workflow, layout=layout, computer_capabilities=computer_capabilities)


def edit_paused_workflow(run_dir, *, expected_version, expected_checkpoint, workflow, layout,
                         request_id, preview_digest, computer_capabilities=None):
    return _paused_edit(run_dir, expected_version=expected_version, expected_checkpoint=expected_checkpoint,
                        workflow=workflow, layout=layout, computer_capabilities=computer_capabilities,
                        request_id=str(request_id), preview_digest=preview_digest)
