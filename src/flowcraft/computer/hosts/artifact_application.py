"""Private GUI host for an operator's admitted local file conversion."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import PureWindowsPath
import re
import unicodedata

from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.computer.application_binding import require_idle, verify_binding, verify_window_module
from flowcraft.records import durable_json
from flowcraft.computer.artifact_handoff import admit_artifact_application, check_application_output_name, exchange_paths
from flowcraft.execution.process_environment import helper_environment
from flowcraft.computer.session import safe, write_new
from flowcraft.computer.hosts.artifact_window import ArtifactWindow
from flowcraft.computer.hosts.selection_policy import load_terminal_selection_grant
from flowcraft.computer.hosts.window_process import bind_window_process
from flowcraft.computer.hosts.artifact_output import OutputReadback, WorkingCopyBaseline, file_info as _file_info, read_private_file as _read_private_file
from flowcraft.computer.hosts.session_host import OwnedBackgroundWindow, _private_thread
from flowcraft.records import utc
from flowcraft.computer.private_desktop import DesktopAPI, OwnedProcessJob, PrivateDesktopProcess


def application_paths(directory, exchange, output_name=None):
    """The only file arguments and destination inside the application's data directory."""
    work = safe(directory / 'application')
    if output_name is not None:
        check_application_output_name(output_name, exchange.source.suffix, exchange.output.suffix)
    return work / exchange.source.name, work / (output_name or exchange.output.name)


def _literal_text(value):
    """Admit ordinary UI values while withholding general path and command syntax."""
    return not PureWindowsPath(value).is_reserved() and (
        bool(re.fullmatch(r'[+-]?[0-9]+\.[0-9]+', value))
        or bool(re.fullmatch(r'(?:[0-9]{1,6}\.)?[0-9]{1,2}:[0-5][0-9]:[0-5][0-9](?:\.[0-9]{1,7})?', value))
        # Common Chinese text and numeric measurements in a form. Keep path
        # separators, environment expansion and arbitrary extensions out.
        or all(unicodedata.category(char)[0] in 'LMN' or char in ' _+-=<>(),≤≥≠，。！？、；：（）【】《》“”‘’—…'
               for char in re.sub(r'(?<=[0-9])\.(?=[0-9])', '', value))
    )


def artifact_policy(source, output, *, screenshot_only=False, screenshot_keys=(), verify_picker_input=None,
                    terminal_selection=None):
    paths = (source,) if output is None else (source, output)
    file_values = {os.path.normcase(value) for path in paths for value in (str(path), path.name)}

    def policy(action, observation, prepared):
        target = prepared.target
        if (observation is not None and isinstance(observation.capture.private, dict)
                and observation.capture.private.get('private_shell_namespace') is True):
            from flowcraft.computer.shell_dialog import staged_file_action, save_dialog_controls
            opening = save_dialog_controls(observation.capture) is None
            if opening and verify_picker_input is None:
                return 'deny'
            expected = staged_file_action(observation, source if opening else None, output)
            if (expected is None or expected != action or target is None or target.id != action.target):
                return 'deny'
            if opening:
                verify_picker_input()
            # The filename is supplied by the host. Committing still needs an
            # independent operator decision, bound to the filled-in dialog.
            return 'allow' if action.action == 'type_text' and prepared.effect == 'interaction' else 'approve'
        if getattr(prepared, 'backend', None) == 'native_file_open_menu':
            if (verify_picker_input is not None and action.action == 'open' and target is not None
                    and target.id == action.target and isinstance(observation.capture.private, dict)
                    and observation.capture.private.get('file_open_target') == target):
                verify_picker_input()
                return 'approve'
            return 'deny'
        if target is None:
            if (screenshot_only and action.target is None and isinstance(observation.capture.private, dict)
                    and observation.capture.private.get('screenshot_only') is True):
                if (prepared.backend == 'screenshot_click' and action.action == 'click'
                        and action.x is not None and action.y is not None):
                    return 'approve'
                if prepared.backend == 'screenshot_key' and action.action == 'press_key' and action.key in screenshot_keys:
                    return 'approve'
            return 'deny'
        if action.action == 'type_text':
            value = action.text
            if action.mode == 'insert':
                selection = prepared.metadata.get('selection_before')
                if target.value is None or selection is None:
                    return 'deny'
                start, end = selection
                value = target.value[:start] + value + target.value[end:]
            if os.path.normcase(value) not in file_values and not _literal_text(value):
                return 'deny'
        if (action.action == 'press_key' and action.key in {'Backspace', 'Delete'}
                and target.role in {'edit', 'document'}
                and (target.value is None or not _literal_text(target.value))):
            return 'deny'
        if action.action == 'scroll' and prepared.effect == 'interaction':
            return 'allow'
        if (action.action == 'select_text' or action.action == 'key_combo' and action.shortcut == 'select_all'):
            if (prepared.effect == 'interaction' and prepared.backend == 'native_edit_message'
                    and prepared.metadata.get('method') == 'EM_SETSEL' and target.role == 'edit'
                    and target.focused and not target.sensitive):
                return 'allow'
        if (output is None and not screenshot_only and terminal_selection is not None
                and terminal_selection.allow(action, observation, prepared)):
            return 'allow'
        return 'approve'

    return policy


def _child_environment_at(directory):
    profile = directory / 'application-profile'
    temp = directory / 'application-temp'
    overrides = {'USERPROFILE': profile, 'HOME': profile, 'APPDATA': profile / 'Roaming',
                 'LOCALAPPDATA': profile / 'Local', 'TEMP': temp, 'TMP': temp}
    # Native file dialogs resolve these folders inside the fresh profile.
    # An absent shell Desktop opens a modal error before the filename field.
    for location in {*overrides.values(), profile / 'Desktop', profile / 'Documents'}:
        location.mkdir(parents=True, exist_ok=True)
    env = {key: value for key, value in helper_environment().items()
           if key.upper() not in {*overrides, 'HOMEDRIVE', 'HOMEPATH'}}
    env.update({key: str(value) for key, value in overrides.items()})
    env.update(HOMEDRIVE=profile.drive, HOMEPATH=str(profile)[len(profile.drive):])
    return env


@contextmanager
def open_artifact_application_host(directory, desktop, check, *, window_factory=ArtifactWindow):
    """Launch the exact admitted executable with one private input-file argument."""
    directory = safe(directory)
    application, handoff = admit_artifact_application(directory)
    readback_only = handoff.get('readback_only') is True
    binding = application.binding
    exchange = exchange_paths(directory, handoff)
    source, output = application_paths(directory, exchange, handoff.get('application_output_name'))
    raw = _read_private_file(exchange.source, exchange.max_bytes)
    if hashlib.sha256(raw).hexdigest() != handoff['source_sha256'] or exchange.output.exists():
        raise Conflict('Admitted artifact exchange changed before application launch')
    executable = verify_binding(binding)
    require_idle(executable)
    window_module = application.window_module
    window_executable = executable
    if window_module is not None:
        window_executable = verify_window_module(window_module, executable)
        require_idle(window_executable)
    api = DesktopAPI()
    _private_thread(api, desktop)
    source.parent.mkdir()
    with source.open('xb') as stream:
        stream.write(raw)
    opened = source
    working = None
    if application.working_copy:
        with safe(output).open('xb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        opened = output
        working = WorkingCopyBaseline(output, exchange.max_bytes, handoff['source_sha256'],
                                      directory/'working-copy-before-input.json')
    env = _child_environment_at(directory)
    if application.dpi_compatibility == 'high_dpi_aware':
        # This exact display shim is bound in the host's registration. Its
        # environment is scoped to this launch and is never inherited from the user.
        env['__COMPAT_LAYER'] = 'HIGHDPIAWARE'
    check()
    write_new(directory / 'application-launch-intent.json',
              {'application_digest': binding.digest, 'desktop': desktop, 'input': source.name,
               'output': output.name, 'at': utc(),
               **({'working_copy':True, 'opened_document':opened.name, 'seed_sha256':handoff['source_sha256']} if working else {}),
               **({'dpi_compatibility': application.dpi_compatibility} if application.dpi_compatibility else {}),
               **({'window_module': window_module.model_dump()} if window_module is not None else {})})
    job = OwnedProcessJob()
    launcher = process = task_window = cleanup = accepted = None
    result_verified = False

    readback = OutputReadback(output, exchange.max_bytes)

    def check_source():
        if _read_private_file(source, exchange.max_bytes) != raw:
            raise Conflict('Application changed its admitted input copy')

    def observed_output(*, wait_for_creation=False):
        check_source()
        if working is not None and working.pre_input_digest is None:
            readback.status = 'awaiting_input'
            return None
        excluded = (working.seed_digest, working.pre_input_digest) if working else ()
        sample = readback.wait(check, wait_for_creation=wait_for_creation, unchanged_digests=excluded)
        if sample is None:
            if readback.status not in ('not_observed','working_copy_unchanged'):
                raise Conflict('The staged output did not finish writing or pass its format check')
            return None
        task_window.check_task_window()
        check_source()
        readback.status = 'unconfirmed'
        return sample

    def artifact_ready(_observation, *, wait_for_creation=False):
        nonlocal accepted
        accepted = None
        accepted = observed_output(wait_for_creation=wait_for_creation)
        return accepted is not None

    def metadata():
        if working:
            current = working.metadata()
            return {**current, 'private_output_present':current['working_copy_changed'], 'private_output_created':True}
        try:
            size = _file_info(output, exchange.max_bytes).st_size
            return {'private_output_present': size > 0, 'private_output_created': True}
        except FileNotFoundError:
            return {'private_output_present': False, 'private_output_created': False}
        except PermissionError:
            return {'private_output_present': False, 'private_output_created': True}

    def clicked(before, _target, after):
        if working:
            prior_state = before.private['host_metadata']
            prior = prior_state['working_copy_digest'] if prior_state['working_copy_input_started'] else working.pre_input_digest
            current = after.private['host_metadata']
            if not prior or not current.get('working_copy_changed') or current['working_copy_digest'] == prior:
                return False
            sample = observed_output()
            return sample is not None and hashlib.sha256(sample).hexdigest() == current['working_copy_digest']
        return (not before.private['host_metadata']['private_output_created']
                and after.private['host_metadata']['private_output_present'] and observed_output() is not None)

    def close():
        nonlocal cleanup, result_verified
        if cleanup is not None:
            return cleanup
        try:
            if task_window is not None:
                cleanup = task_window.close(job, wait_for_descendants=check)
            else:
                remaining = job.active_count()
                released = (remaining == 0 and (process is None or process.poll() is not None)
                            and (launcher is None or launcher.poll() is not None))
                cleanup = {'confirmed': released, 'processes_released': released,
                           'active_job_processes': remaining}
        except Exception as error:
            cleanup = {'confirmed': False, 'error_type': type(error).__name__}
        finally:
            try:
                try:
                    if launcher is not None:
                        cleanup['launcher_released'] = launcher.poll() is not None
                        cleanup['window_process_released'] = (process.poll() is not None if process is not None
                                                              else job.active_count() == 0)
                        cleanup['confirmed'] &= cleanup['launcher_released'] and cleanup['window_process_released']
                    if process is not None:
                        process.close()
                finally:
                    try:
                        if launcher is not None:
                            launcher.close()
                    finally:
                        job.close()
            except Exception as error:
                cleanup.update(confirmed=False, error_type=type(error).__name__)
        if cleanup['confirmed'] and (readback_only and task_window is not None and task_window.root is not None
                                     or accepted is not None):
            try:
                if _read_private_file(exchange.source, exchange.max_bytes) != raw:
                    raise Conflict('Artifact exchange changed after GUI verification')
                if readback_only:
                    if _read_private_file(source, exchange.max_bytes) != raw or safe(output).exists():
                        raise Conflict('Terminal task changed its admitted input or created an output file')
                else:
                    check_source()
                    readback.status = 'changed_after_close'
                    if _read_private_file(output, exchange.max_bytes, completed_output=True) != accepted:
                        raise Conflict('Application output changed after GUI verification')
                    readback.status = 'unconfirmed'
                check()
                if not readback_only:
                    with safe(exchange.output).open('xb') as stream:
                        stream.write(accepted)
                        stream.flush()
                        os.fsync(stream.fileno())
                result_verified = True
            except Exception as error:
                cleanup['artifact_transfer_error_type'] = type(error).__name__
        if not readback_only:
            evidence = {'status': readback.status if cleanup['confirmed'] else 'cleanup_unconfirmed',
                        'samples': readback.samples}
            if result_verified:
                evidence.update(status='verified', size=len(accepted), sha256=hashlib.sha256(accepted).hexdigest())
            cleanup['artifact_readback'] = evidence
        durable_json(directory / 'application-cleanup.json', cleanup)
        return cleanup

    try:
        process = PrivateDesktopProcess([executable, opened], desktop, env=env, cwd=source.parent, job=job)
        if window_module is not None:
            launcher, process = process, None
            write_new(directory / 'application-launcher.json',
                      {'pid': launcher.pid, 'created': launcher.created, 'desktop': desktop,
                       'executable': str(executable), 'sha256': binding.sha256})
            process = bind_window_process(job, launcher, window_executable, window_module, executable, check)
        identity = {'pid': process.pid, 'created': process.created, 'desktop': desktop, 'executable': str(window_executable)}
        if launcher is not None:
            identity.update(launcher_pid=launcher.pid, launcher_created=launcher.created, sha256=window_module.sha256)
        write_new(directory / 'application-process.json', identity)
        task_window = window_factory(directory, api, process, identity, opened, handoff['source_sha256'],
                                       raw, None if readback_only else output,
                                       lambda: metadata()['private_output_present'],
                                       check_window_process=process.check_binding if launcher is not None else None,
                                       pixels_only=application.screenshot_only)
        root = task_window.admit(check)
        terminal_selection = load_terminal_selection_grant(directory, handoff, root)
        screenshot_access = None
        if application.screenshot_only:
            from flowcraft.computer.screenshot_surface import ScreenshotAccess
            screenshot_access = ScreenshotAccess(keys=application.screenshot_keys) if application.screenshot_keys else ScreenshotAccess()
        resources = {source.name: source}
        if not readback_only:
            resources[output.name] = output
        write_new(directory / 'resources.json', {name: str(path) for name, path in resources.items()})
        before_input = working.before_input if working else None
        if task_window.initial_prompt_pending:
            def before_input(action_id, observation):
                task_window.check_initial_input(observation)
                if working:
                    working.before_input(action_id, observation)
        yield OwnedBackgroundWindow(
            root, handoff['resource_key'], task_window.check_task_window, close,
            policy=artifact_policy(opened, None if readback_only else output, screenshot_only=application.screenshot_only,
                                   verify_picker_input=check_source if not working and not readback_only else None,
                                   screenshot_keys=application.screenshot_keys, terminal_selection=terminal_selection),
            click_verifier=None if readback_only else clicked,
            verify_result=lambda: result_verified, metadata=None if readback_only else metadata,
            resources=resources, synthetic=application.allow_synthetic_frames,
            artifact_ready=None if readback_only else artifact_ready,
            wait_for_artifact=None if readback_only else lambda observation: artifact_ready(observation, wait_for_creation=True),
            allow_local_visual=application.allow_local_visual,
            screenshot_access=screenshot_access,
            before_input=before_input,
            terminal_selection=terminal_selection,
            drag_reorder=application.drag_reorder, ignore_independent_windows=True,
        )
    finally:
        close()
