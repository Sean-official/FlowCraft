"""Exercise the same local dialog resolver used by the visual task loop, without a model."""
from dataclasses import asdict, replace
import time

from flowcraft.computer.hosts.session_host import open_background_session
from flowcraft.computer.records import read_record
from flowcraft.computer.shell_dialog import staged_file_action, wait_for_file_action
from flowcraft.diagnostics.controls_fixture import CONTROLS_MODE
from flowcraft.diagnostics.winforms_host import open_fixture_host
from flowcraft.execution.file_policy import Conflict


def probe_picker(directory, desktop, mode, check, result):
    with open_fixture_host(directory, desktop, check, file_dialog=mode) as host:
        if mode == CONTROLS_MODE:
            from flowcraft.diagnostics.controls_probe import probe_controls

            try:
                probe_controls(directory, host, check, result)
            finally:
                result['cleanup_confirmed'] = host.close().get('confirmed') is True
                result['target_closed'] = result['cleanup_confirmed']
            return
        fixture = host.resources['test_directory']
        source = fixture / 'sample.txt' if mode == 'open' else None
        output = fixture / 'result.txt' if mode == 'save' else None

        def policy(action, observation, prepared):
            expected = staged_file_action(observation, source, output)
            return 'allow' if expected is not None and action == expected else 'deny'

        session = open_background_session(replace(host, policy=policy), directory / 'session', check=check)
        try:
            deadline = time.monotonic() + 8
            first = session.observe()
            while first.capture.binding == asdict(host.binding) and time.monotonic() < deadline:
                check()
                time.sleep(.1)
                first = session.observe()
            if first.capture.binding == asdict(host.binding):
                raise Conflict('The fixture did not open a separate dialog')
            for expected in ('type_text', 'click'):
                action = wait_for_file_action(session, first, source, output)
                if action is None or action.action != expected:
                    raise Conflict('Expected one local filename field and one commit button')
                receipt = session.act(session.refresh(action))
                if receipt['state'] != 'VERIFIED':
                    raise Conflict('The file dialog action was not verified')
                result[expected + '_verified'] = True
                current = session.observe()
                if expected == 'type_text' and current.capture.binding != first.capture.binding:
                    raise Conflict('File dialog changed after typing')
                first = current
            result['returned_to_owner'] = first.capture.binding == asdict(host.binding)
            result['path_verified'] = read_record(fixture / 'selection.json')['matched'] is True
            result['capability_passed'] = result['path_verified'] and result['returned_to_owner']
        finally:
            result['cleanup_confirmed'] = session.close().get('confirmed') is True
            result['target_closed'] = result['cleanup_confirmed']
