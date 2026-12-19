"""Run selected menu, list and dialog scenarios serially. No document typing or model calls."""

import argparse
import json
import time
import uuid

from flowcraft.computer.private_desktop import enable_physical_dpi
from flowcraft.diagnostics import background_probe, vscode_probe
from flowcraft.execution.control import executor_lock
from flowcraft.paths import PROJECT_ROOT
from flowcraft.records import durable_json

CASES = ('7zip_select', 'winrar_select', 'picker_open', 'picker_save', 'vscode_menu', 'linguist_read',
         '7zip_test', 'winrar_info', 'winrar_open', 'bandizip_read', 'bandizip_select', 'bandizip_open',
         'picker_controls', 'picker_relayout', 'vscode_palette')


def run_case(case, *, correlate_pointer_motion=False):
    if case not in CASES:
        raise ValueError('Choose one of the fixed interface scenarios')
    if case == 'vscode_menu':
        return vscode_probe.run('native-menu', correlate_pointer_motion=correlate_pointer_motion)
    if case == 'vscode_palette':
        return vscode_probe.run('native-palette', correlate_pointer_motion=correlate_pointer_motion)
    return background_probe.controller(case, correlate_pointer_motion=correlate_pointer_motion)


def run_matrix(cases, repeat, path, *, correlate_pointer_motion=False):
    """Persist the requested order and the first failure before considering another case."""
    queue = list(cases) * repeat
    results = []
    matrix = {'cases': results, 'not_run': queue, 'passed': False, 'model_calls': 0}
    durable_json(path, matrix)
    for case in queue:
        started = time.monotonic()
        try:
            report = run_case(case, correlate_pointer_motion=True) if correlate_pointer_motion else run_case(case)
            summary = {key: report[key] for key in ('task_verified', 'cleanup_confirmed',
                                                    'isolation_observed', 'passed', 'directory')}
            summary['changes'] = report['host_input_observation'].get('observed_change_counts')
            for key in ('pointer_motion', 'isolation_diagnostics'):
                if key in report['host_input_observation']:
                    summary[key] = report['host_input_observation'][key]
            summary['error_type'] = report.get('error_type') or report.get('worker', {}).get('error_type')
        except Exception as error:
            summary = {'passed': False, 'error_type': type(error).__name__}
        summary.update(case=case, seconds=round(time.monotonic() - started, 2))
        results.append(summary)
        matrix['not_run'] = queue[len(results):]
        matrix['passed'] = not matrix['not_run'] and all(row['passed'] for row in results)
        durable_json(path, matrix)
        print(json.dumps(summary, ensure_ascii=False), flush=True)
        if not summary['passed']:
            break
    return matrix


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', choices=CASES, required=True,
                        help='Repeat this option to select multiple installed apps.')
    parser.add_argument('--repeat', type=int, default=1, choices=range(1, 11))
    parser.add_argument('--no-pointer-motion', action='store_true', help='Skip mouse device timing correlation; still check cursor, focus and foreground changes')
    options = parser.parse_args()
    enable_physical_dpi()
    directory = PROJECT_ROOT / '.runtime' / 'interaction-matrix'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{uuid.uuid4()}.json'
    with executor_lock(PROJECT_ROOT / '.runtime/workflows'):
        matrix = run_matrix(options.case, options.repeat, path, correlate_pointer_motion=not options.no_pointer_motion)
    print(json.dumps({'matrix': str(path), 'passed': matrix['passed'], 'not_run': matrix['not_run']},
                     ensure_ascii=False))
    return 0 if matrix['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
