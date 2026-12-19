"""Verify or select a synthetic archive entry through a v5 application grant. No model calls."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from uuid import uuid4

from flowcraft.computer.input_observation import InputIsolationMonitor
from flowcraft.computer.private_desktop import enable_physical_dpi
from flowcraft.computer.task_service import BASE
from flowcraft.diagnostics.archive_probe import MEMBER, _resolve, _sample
from flowcraft.execution.control import Budget, RunOptions
from flowcraft.paths import PROJECT_ROOT
from flowcraft.records import durable_json
from flowcraft.workflows.purpose.computer_steps import visual_application_capability
from flowcraft.workflows.purpose.definition import validate_purpose_editor
from flowcraft.workflows.runner import run_workflow


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=('7zip_member', 'winrar_toolbar', 'winrar_select', 'bandizip_select'), required=True)
    parser.add_argument('--no-pointer-motion', action='store_true', help='Skip mouse device timing correlation; still check cursor, focus and foreground changes')
    args = parser.parse_args()
    case = args.case
    selecting = case in {'winrar_select', 'bandizip_select'}
    if case == '7zip_member':
        application, label, role, goal = '7zip_read', MEMBER, 'listitem', '核对列表是否显示指定条目'
    elif selecting:
        application, label, role, goal = case, MEMBER, 'listitem', '在压缩包中选中指定的中文条目并核对'
    else:
        application, label, role, goal = 'winrar_read', '信息', 'button', '核对 WinRAR 工具栏是否显示信息按钮'
    enable_physical_dpi()
    root = PROJECT_ROOT / '.runtime'
    workspace = root / 'interface-checks' / uuid4().hex
    workspace.mkdir(parents=True)
    archive = workspace / 'sample.zip'
    original = _sample(selection=True)
    archive.write_bytes(original)
    fingerprint = sha256(original).hexdigest()
    capability = visual_application_capability(
        id='archive', binding=_resolve(application), input_suffix='.zip', output_kind='json', output_suffix='.json',
        visual={'allow_synthetic_frames': True, 'synthetic_input_sha256': [fingerprint], 'model': 'offline-check'},
        verify={'state':'selected' if selecting else 'present', 'label':label, 'role':role, 'select_if_needed':selecting},
    )
    workflow = validate_purpose_editor({
        'schema_version':5, 'name':'核对压缩包界面', 'order':[], 'bindings':[],
        'nodes':[{'kind':'computer', 'id':'inspect', 'capability':'archive', 'task':goal,
                  'inputs':{'source':{'path':archive.name,'sha256':fingerprint}}, 'output':{'kind':'json','format':'json'}}],
        'deliverables':[{'name':'界面核验记录','source':{'node':'inspect','output':'path'}}],
    })
    # Starting a node and selecting its execution route both consume action budget.
    options = RunOptions(budget=Budget(max_seconds=100, max_actions=8, max_model_calls=0, max_tokens=0))
    with InputIsolationMonitor(correlate_pointer_motion=not args.no_pointer_motion) as monitor:
        result, directory = run_workflow(workflow, workspace, root / 'workflows', computer_authorized=True,
                                         computer_capabilities={'archive': capability}, options=options)
    observation = monitor.report()
    summary = {'case':case, 'status': result['status'], 'directory': str(directory), 'input_unchanged': archive.read_bytes()==original,
               'model_calls': result['runtime']['model_calls'], 'isolation': observation['no_input_changes_observed'],
               'changes': observation['observed_change_counts'], 'samples': observation['sample_count']}
    summary.update({key: observation[key] for key in ('sample_errors', 'first_change_ms', 'max_cursor_distance_px',
                                                     'pointer_motion', 'isolation_diagnostics') if key in observation})
    handoff = directory / 'artifact-handoffs' / 'inspect.json'
    if handoff.exists():
        child = BASE / 'runs' / json.loads(handoff.read_bytes())['child_run_id']
        summary['child'] = str(child)
        if (child / 'report.json').exists():
            report = json.loads((child / 'report.json').read_bytes())
            summary['cleanup'] = all((report.get('worker_released'), report.get('desktop_released'),
                                      report.get('cleanup',{}).get('confirmed')))
            summary['actions'] = report.get('session_ledger',{}).get('verified_count')
            if selecting:
                history = report.get('task',{}).get('history',[])
                summary['selection_verified'] = (len(history)==1 and history[0]['state']=='VERIFIED'
                    and history[0]['backend']=='native_uia_selection' and history[0]['verification']=='target_selected')
                ledger = BASE / 'sessions' / child.name / 'computer.sqlite3'
                if ledger.is_file():
                    summary['observation_count'] = sum(1 for _ in (ledger.parent / 'frames').glob('*.json'))
                    from contextlib import closing
                    with closing(sqlite3.connect(ledger.as_uri()+'?mode=ro', uri=True)) as db:
                        summary['approvals'] = db.execute('SELECT COUNT(*) FROM approvals').fetchone()[0]
    if result['status'] == 'SUCCEEDED':
        output = Path(result['outputs']['inspect']['path'])
        checks = json.loads(output.read_bytes())['checks']
        if selecting and summary.get('selection_verified'):
            summary['selection_readback_reused'] = bool(checks and checks[0].get('frame_id')
                                                       and checks[0]['frame_id'] == history[0].get('after_frame_id'))
        expected = 'selected' if selecting else 'present'
        summary['verified'] = len(checks)==1 and checks[0]['passed'] is True and checks[0]['conditions']=={expected:True}
    summary['passed'] = (summary.get('verified') is True and summary.get('cleanup') is True and summary['isolation']
                         and summary['model_calls']==0 and summary.get('actions')==int(selecting) and summary['input_unchanged']
                         and (not selecting or summary.get('selection_verified') is True and summary.get('approvals')==0))
    durable_json(workspace / 'acceptance.json', summary)
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if summary['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
