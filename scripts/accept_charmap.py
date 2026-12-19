"""Run the isolated Character Map grid selection once."""

import argparse
import json
from pathlib import Path

from flowcraft.computer.private_desktop import enable_physical_dpi
from flowcraft.diagnostics.background_probe import CHARMAP, controller
from flowcraft.execution.control import executor_lock
from flowcraft.paths import PROJECT_ROOT


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-pointer-motion', action='store_true', help='Skip mouse device timing correlation; still check cursor, focus and foreground changes')
    args = parser.parse_args()
    enable_physical_dpi()
    with executor_lock(PROJECT_ROOT / '.runtime/workflows'):
        report = controller(CHARMAP, correlate_pointer_motion=not args.no_pointer_motion)
    summary = {key: report[key] for key in ('case', 'task_verified', 'cleanup_confirmed', 'isolation_observed', 'passed')}
    summary['report'] = str(Path(report['directory']) / 'report.json')
    for key in ('pointer_motion', 'isolation_diagnostics'):
        if key in report.get('host_input_observation', {}):
            summary[key] = report['host_input_observation'][key]
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
