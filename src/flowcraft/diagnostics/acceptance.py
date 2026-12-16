"""Keep operation, cleanup and passive input evidence independent in compatibility reports."""


def assess(report, *, effect, cleanup):
    child = report.get('worker', {})
    monitor = report.get('host_input_observation', {})
    cancelled = report.get('case') == 'native_cancel' and child.get('error_type') == 'RunCancelled'
    task_verified = (
        effect is True and not report.get('error_type') and not report.get('worker_timeout')
        and report.get('worker_exit_code', 0) == 0
        and (not child.get('error_type') or cancelled)
    )
    released = cleanup is True and report.get('desktop_released') is True
    isolated = (
        report.get('input_desktop_changed') is False and report.get('target_escaped_to_host') is False
        and monitor.get('no_input_changes_observed') is True and monitor.get('running') is False
    )
    return {'task_verified': task_verified, 'cleanup_confirmed': released,
            'isolation_observed': isolated, 'passed': task_verified and released and isolated}
