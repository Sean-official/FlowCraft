"""Attribute workflow tool attempts and model usage to the owning execution step."""
from collections import Counter


def start_step(control, step):
    with control.db() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('active_workflow_step', ?)", (step,))


def record_tool_call(control, step):
    # Count entry into the tool. Physical effects remain in their own guarded ledgers.
    with control.db() as db:
        db.execute("INSERT INTO settings VALUES (?, '1') ON CONFLICT(key) DO UPDATE SET value=value+1",
                   ('step_call_count:' + step,))


def read_step_receipts(control, contracts, report):
    with control.db(read_only=True) as db:
        calls = {key.removeprefix('step_call_count:'): int(value) for key, value in
                 db.execute("SELECT key, value FROM settings WHERE key GLOB 'step_call_count:*'")}
        open_requests = {row[0] for row in db.execute(
            "SELECT id FROM models WHERE state IN ('IN_FLIGHT','UNKNOWN') AND id NOT GLOB 'content-retry-original:*'")}
        active = db.execute("SELECT value FROM settings WHERE key='active_workflow_step'").fetchone()
    metrics = control.model_call_metrics()
    counts = Counter(row['step_id'] for row in metrics if row.get('step_id'))
    unmatched = open_requests.difference(row['request_id'] for row in metrics)
    result = {}
    for contract in contracts.values():
        for step, definition in contract['steps'].items():
            receipt = {'tool': definition['tool'], 'calls': calls.get(step, 0),
                       'model_calls': counts[step], 'status': report['nodes'].get(step, 'PENDING')}
            if unmatched and active and step == active[0]:
                receipt['unconfirmed_requests'] = len(unmatched)
            if reused := report.get('reused_outputs', {}).get(step):
                receipt['reused_from'] = reused
            if definition['local_decisions']:
                from flowcraft.workflows.nodes.material_agent import agent_step_receipt
                decision = agent_step_receipt(control, step)
                # A declined choice never calls the material tool again. Project the durable
                # run outcome over its outstanding offer without hiding uncertain requests.
                if (decision and decision.get('dispatch') and decision['status'] == 'NEEDS_REVIEW'
                        and report.get('status') in {'REJECTED', 'CANCELLED'} and not open_requests):
                    decision['status'] = 'REJECTED' if receipt['status'] == 'REJECTED' else 'CANCELLED'
                    decision['dispatch']['reason'] = '本次运行已停止，未采用候选项。'
                elif decision and decision.get('dispatch') and receipt['status'] == 'WAITING_CHOICE':
                    decision['status'] = 'WAITING_CHOICE'
                receipt['decision'] = decision
            result[step] = receipt
    return result
