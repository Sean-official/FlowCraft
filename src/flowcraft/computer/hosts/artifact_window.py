"""Read-only task-window admission and normal closing of the same private application."""

from dataclasses import asdict, dataclass
from pathlib import Path
import re
import time

from flowcraft.computer.hosts.session_host import _private_thread, active_owned_binding
from flowcraft.computer.private_desktop import window_thread_matches_desktop
from flowcraft.computer.session import write_new
from flowcraft.computer.window_messages import NativeWindow, WindowBinding
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.records import durable_json


ADMISSION_TIMEOUT = 20
CLEANUP_TIMEOUT = 12
PASSIVE_JOB_WAIT = 240
POLL_INTERVAL = .05
MAX_CLOSE_REQUESTS = 8


def _caption_names(title, path):
    # A full caption component may be a basename, full path, or path into a container.
    name = path.name.casefold()
    full = str(path).replace('/', '\\').casefold()
    # Match the whole expected filename before interpreting title separators.
    # Parentheses, brackets and a spaced dash may all belong to the filename.
    value = title.replace('/', '\\').casefold()
    separator = r'\s+[-–—|:]\s+|[\[\]()"«»]'
    expected = rf'(?:{re.escape(full)}|{re.escape(name)})'
    return re.search(rf'(?:^|{separator})[ *\t]*{expected}(?:\\|[ *\t]*(?:$|{separator}))', value) is not None


def _line_text(text):
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _mdi_client_class(name):
    name = name.casefold()
    # WinForms registers a versioned superclass for the native MDICLIENT.
    return name == 'mdiclient' or re.fullmatch(r'windowsforms[0-9]+\.mdiclient\.app\..+', name) is not None


def _task_text(raw):
    if not 0 < len(raw) <= 8195:
        return None
    try:
        value = _line_text(raw.decode('utf-8-sig'))
    except UnicodeError:
        return None
    if (not value.strip() or len(value.encode('utf-16-le')) > 4096
            or any(ord(ch) < 32 and ch not in '\t\n' for ch in value)):
        return None
    return value


@dataclass(frozen=True)
class TaskWindow:
    binding: WindowBinding
    thread_id: int
    evidence: str
    edit_hwnd: int | None = None
    mdi_client: int | None = None
    mdi_child: int | None = None


class ArtifactWindow:
    def __init__(self, directory, api, process, identity, source, source_sha256, raw, output, output_present,
                 *, check_window_process=None, pixels_only=False):
        self.directory = directory
        self.api = api
        self.process = process
        self.identity = identity
        self.desktop = identity['desktop']
        self.source = source
        self.pixels_only = pixels_only
        self.document = {'name': source.name, 'sha256': source_sha256}
        self.text = _task_text(raw)
        self.output = output
        self.output_present = output_present
        self.check_window_process = check_window_process
        self.root = None
        self._initial_modals = None

    def check_process(self):
        import psutil

        _private_thread(self.api, self.desktop)
        if self.process.poll() is None:
            if self.check_window_process is not None:
                self.check_window_process()
            try:
                current = psutil.Process(self.process.pid)
                if (current.create_time() == self.process.created
                        and Path(current.exe()) == Path(self.identity['executable'])):
                    return
            except psutil.NoSuchProcess:
                pass
        raise tagged(Conflict('Admitted application process exited or changed'), 'APPLICATION_NOT_READY')

    def _check_time(self, deadline):
        if time.monotonic() >= deadline:
            raise TimeoutError('Task window verification reached its time limit')
        self.check_process()

    def _thread(self, hwnd):
        import win32gui
        import win32process
        from pywintypes import error as WindowsError

        if not win32gui.IsWindow(hwnd):
            return None
        try:
            thread, pid = win32process.GetWindowThreadProcessId(hwnd)
            if pid == self.process.pid and window_thread_matches_desktop(self.api, hwnd, thread, pid, self.desktop):
                return thread
        except (OSError, WindowsError):
            if win32gui.IsWindow(hwnd):
                raise
        return None

    def _binding(self, hwnd):
        return WindowBinding(hwnd, self.process.pid, self.process.created, self.desktop)

    def _caption(self, hwnd, *, include_output):
        import win32gui

        title = win32gui.GetWindowText(hwnd)
        if _caption_names(title, self.source):
            return 'staged_input_caption'
        if (include_output and self.output is not None and _caption_names(title, self.output)
                and self.output_present()):
            return 'staged_output_caption'
        return None

    def _root_role(self, hwnd):
        """A framework may own its main form via a hidden, enabled helper.

        A disabled owner signals a modal. Even a modal repeating the exact
        staged filename cannot establish a task window in its own right.
        """
        import win32gui

        seen = {hwnd}
        role = 'root'
        owner = win32gui.GetWindow(hwnd, 4)  # GW_OWNER
        while owner:
            if owner in seen or len(seen) >= 16 or self._thread(owner) is None:
                return 'unconfirmed'
            seen.add(owner)
            if not win32gui.IsWindowEnabled(owner):
                role = 'modal'
            elif role == 'root' and win32gui.IsWindowVisible(owner):
                role = 'owned'
            owner = win32gui.GetWindow(owner, 4)
        return role

    def _active_document(self, binding, client, check, *, include_output):
        import win32gui

        if not self._thread(client) or not win32gui.IsWindowVisible(client):
            return None
        if not _mdi_client_class(win32gui.GetClassName(client)):
            return None
        native = NativeWindow(binding, check=check)
        child = native.send(client, 0x229)  # WM_MDIGETACTIVE, null optional output pointer
        if not child or not self._thread(child) or not win32gui.IsWindowVisible(child):
            return None
        if win32gui.GetParent(child) != client:
            return None
        native.check(child)
        caption = self._caption(child, include_output=include_output)
        if caption and native.send(client, 0x229) == child:
            return child, caption.replace('_caption', '_mdi_caption')
        return None

    def _read_text(self, binding, hwnd, check):
        import win32gui

        if (not self._thread(hwnd) or not win32gui.IsWindowVisible(hwnd)
                or win32gui.GetClassName(hwnd).lower() != 'edit'
                or not win32gui.GetWindowLong(hwnd, -16) & 0x4):  # ES_MULTILINE
            return False
        native = NativeWindow(binding, check=check)
        value = native.read_edit_text(hwnd)
        return value is not None and _line_text(value) == self.text

    def _match(self, hwnd, thread, deadline, *, include_output):
        import win32gui

        binding = self._binding(hwnd)
        edits, clients = [], []

        def visit(child, _):
            if self._thread(child) and win32gui.IsWindowVisible(child):
                kind = win32gui.GetClassName(child).casefold()
                if _mdi_client_class(kind):
                    clients.append(child)
                elif kind == 'edit' and self.text is not None and len(edits) <= 32:
                    edits.append(child)
            return True

        win32gui.EnumChildWindows(hwnd, visit, None)

        def check():
            self._check_time(deadline)

        if clients:
            if len(clients) == 1:
                active = self._active_document(binding, clients[0], check, include_output=include_output)
                if active:
                    child, proof = active
                    return TaskWindow(binding, thread, proof, mdi_client=clients[0], mdi_child=child)
            return None
        caption = self._caption(hwnd, include_output=include_output)
        if caption:
            return TaskWindow(binding, thread, caption)
        if len(edits) > 32:
            return None
        for edit in edits:
            check()
            try:
                if self._read_text(binding, edit, check):
                    return TaskWindow(binding, thread, 'staged_input_text', edit)
            except TimeoutError:
                if time.monotonic() >= deadline:
                    raise
        return None

    def _observe(self, deadline, *, include_output=False):
        import win32gui
        from pywintypes import error as WindowsError

        self.check_process()
        visible = {}
        for hwnd in self.api.windows(self.api.thread_handle()):
            thread = self._thread(hwnd)
            if thread and win32gui.IsWindowVisible(hwnd):
                visible[hwnd] = thread
        matches = []
        modals = 0
        startup_dialog = False
        changed = False
        for hwnd, thread in visible.items():
            if time.monotonic() >= deadline:
                return None, {'state': 'OBSERVATION_TIMEOUT', 'visible_windows': len(visible)}
            try:
                role = self._root_role(hwnd)
                if role != 'root':
                    modals += role == 'modal'
                    continue
                match = self._match(hwnd, thread, deadline, include_output=include_output)
                if self._thread(hwnd) != thread or not win32gui.IsWindowVisible(hwnd):
                    changed = True
                elif match is not None:
                    matches.append(match)
                elif self.root is None and not startup_dialog:
                    try:
                        startup_dialog = win32gui.GetClassName(hwnd) == '#32770'
                    except WindowsError:
                        pass  # This optional label cannot prevent admission of another window.
            except TimeoutError:
                return None, {'state': 'OBSERVATION_TIMEOUT', 'visible_windows': len(visible)}
            except WindowsError:
                if self._thread(hwnd) == thread:
                    raise
                changed = True
        if changed:
            state = 'WINDOWS_CHANGING'
        elif len(matches) == 1:
            state = 'MATCHED'
        elif matches:
            state = 'AMBIGUOUS_TASK_WINDOWS'
        elif modals:
            state = 'STARTUP_MODAL_BLOCKED'
        elif startup_dialog:
            state = 'STARTUP_DIALOG_VISIBLE'
        else:
            state = 'TASK_DOCUMENT_UNCONFIRMED' if visible else 'NO_VISIBLE_WINDOW'
        return (matches[0] if state == 'MATCHED' else None,
                {'state': state, 'visible_windows': len(visible), 'task_window_matches': len(matches),
                 'owned_modals': modals})

    def _check_window(self, window, *, include_output, code, deadline, wait_for_document=False):
        import win32gui
        from pywintypes import error as WindowsError

        def check():
            self._check_time(deadline)

        hwnd = window.binding.hwnd
        while True:
            check()
            try:
                if self._thread(hwnd) != window.thread_id:
                    break
                if win32gui.IsWindowVisible(hwnd) and self._root_role(hwnd) == 'root':
                    if window.mdi_client:
                        active = self._active_document(window.binding, window.mdi_client, check, include_output=include_output)
                        proven = active and active[0] == window.mdi_child
                    else:
                        proven = self._caption(hwnd, include_output=include_output) or (
                            window.edit_hwnd and self._read_text(window.binding, window.edit_hwnd, check))
                    if proven and self._thread(hwnd) == window.thread_id:
                        return
            except WindowsError:
                if self._thread(hwnd) == window.thread_id:
                    raise
            if (not wait_for_document or self._thread(hwnd) != window.thread_id
                    or time.monotonic() + POLL_INTERVAL >= deadline):
                break
            # An owned window can briefly lose its document caption while a
            # command completes. Poll only the admitted HWND until proof is back.
            time.sleep(POLL_INTERVAL)
        raise tagged(Conflict('The bound window no longer proves the admitted task document'), code)

    def _is_message_prompt(self, hwnd, *, active):
        """Prove a native message surface from its children without reading their labels."""
        import win32gui
        from pywintypes import error as WindowsError

        def widget(handle):
            name = win32gui.GetClassName(handle).casefold()
            winforms = re.fullmatch(r'windowsforms[0-9]+\.([a-z0-9_]+)\..+', name)
            return ('form_' + winforms[1]) if winforms else name

        if widget(hwnd) not in ('#32770','form_window'):
            return False
        handles, parents, layouts = {hwnd}, set(), set()
        valid, has_text, has_button = True, False, False

        def visit(child, _):
            nonlocal valid, has_text, has_button
            if len(handles)>64 or child in handles or not self._thread(child):
                valid = False
                return False
            kind = widget(child)
            style = win32gui.GetWindowLong(child, -16)
            visible = bool(win32gui.IsWindowVisible(child))
            if kind in ('button','form_button') and (style & 0x0f) in (0, 1, 14, 15):
                has_button |= visible and (not active or bool(win32gui.IsWindowEnabled(child)))
            elif kind in ('static','form_static') and (style & 0x1f) != 13:  # SS_OWNERDRAW
                has_text |= visible and (style & 0x1f) in (0, 1, 2, 11, 12)  # native text styles
            elif kind == 'form_window':
                layouts.add(child)
            else:  # no editor, list, browser, or opaque custom surface
                valid = False
                return False
            handles.add(child)
            parents.add(win32gui.GetParent(child))
            return True

        try:
            win32gui.EnumChildWindows(hwnd, visit, None)
        except WindowsError:
            if valid:  # Some pywin32 builds report a deliberate callback stop as an error.
                raise
        return valid and has_text and has_button and parents <= handles and layouts <= parents

    def _admission_surface(self, window):
        """Return the exact message-box chain above this already proven document."""
        import win32gui

        root = window.binding
        active = active_owned_binding(root, self.api, ignore_independent_windows=True, pixels_only=self.pixels_only)
        if active == root:
            if not win32gui.IsWindowEnabled(root.hwnd):
                raise Conflict('The disabled document has no active message prompt')
            return ()
        current, chain = active.hwnd, []
        visible = [hwnd for hwnd in self.api.windows(self.api.thread_handle()) if win32gui.IsWindowVisible(hwnd)]
        while current != root.hwnd:
            thread = self._thread(current)
            owner = win32gui.GetWindow(current, 4)  # GW_OWNER
            if (len(chain)>=8 or not thread or not self._thread(owner) or owner not in visible
                    or win32gui.IsWindowEnabled(owner) or
                    [hwnd for hwnd in visible if win32gui.GetWindow(hwnd,4)==owner] != [current]):
                raise Conflict('Startup dialog has no unique disabled document owner')
            if not self._is_message_prompt(current, active=current==active.hwnd):
                raise Conflict('Startup surface is not a verified native message prompt')
            chain.append((current,thread,owner))
            current = owner
        return tuple(reversed(chain))

    def check_task_window(self):
        self._check_window(self.root, include_output=True, code='RESOURCE_CHANGED', deadline=time.monotonic() + 2,
                           wait_for_document=True)
        if self.initial_prompt_pending:
            from pywintypes import error as WindowsError
            try:
                current = self._admission_surface(self.root)
            except (Conflict, Denied, OSError, WindowsError) as error:
                raise tagged(Conflict('The initial owned prompt cannot be confirmed'), 'RESOURCE_CHANGED') from error
            if current != self._initial_modals[:len(current)]:
                raise tagged(Conflict('The initial owned prompt or its owner changed'), 'RESOURCE_CHANGED')
            self._initial_modals = current

    @property
    def initial_prompt_pending(self):
        return self._initial_modals is not None

    def check_initial_input(self, observation):
        """Keep initial-window evidence live until the first authorized dispatch."""
        if not self.initial_prompt_pending:
            return
        self.check_task_window()
        binding = asdict(self.root.binding)
        if self._initial_modals:
            binding['hwnd'] = self._initial_modals[-1][0]
        if observation.capture.binding != binding:
            raise tagged(Conflict('The approved frame is outside the current startup prompt'), 'RESOURCE_CHANGED')
        self._initial_modals = None

    def _record(self, window):
        return {**self.identity, **asdict(window.binding), 'thread_id': window.thread_id,
                'document': self.document, 'evidence': window.evidence,
                **({'edit_hwnd': window.edit_hwnd} if window.edit_hwnd else {}),
                **({'mdi_client': window.mdi_client, 'mdi_child': window.mdi_child} if window.mdi_client else {})}

    def admit(self, check):
        from pywintypes import error as WindowsError
        path = self.directory / 'application-admission.json'
        deadline = time.monotonic() + ADMISSION_TIMEOUT
        observation = {'state': 'OBSERVING'}
        durable_json(path, observation)
        prior = None
        samples = unconfirmed = 0
        states = {}
        last_reported = None
        try:
            while time.monotonic() < deadline:
                check()
                window, observation = self._observe(deadline)
                samples += 1
                if window is not None:
                    try:
                        surface = self._admission_surface(window)
                        if (window, surface) == prior:
                            self._check_window(window, include_output=False, code='APPLICATION_NOT_READY',
                                               deadline=deadline)
                            NativeWindow(window.binding, check=self.check_process).check()
                            if self._admission_surface(window) != surface:
                                raise Conflict('Startup window changed during document verification')
                            initial = {'initial_surface':'owned_modal'} if surface else {}
                            write_new(self.directory / 'application-window.json', {**self._record(window), **initial})
                            self.root = window
                            self._initial_modals = surface or None
                            observation.update(state='CONFIRMED', evidence=window.evidence, **initial)
                            states['CONFIRMED'] = 1
                            return window.binding
                        else:
                            observation['state'] = 'WINDOWS_CHANGING'
                    except (Conflict, Denied, OSError, WindowsError):
                        observation['state'] = 'TASK_WINDOW_BLOCKED'
                        window = None
                if window is None:
                    unconfirmed += 1
                state = observation['state']
                states[state] = states.get(state, 0) + 1
                if state != last_reported:
                    durable_json(path, {**observation, 'samples': samples, 'unconfirmed_samples': unconfirmed,
                                        'observed_states': states})
                    last_reported = state
                prior = (window,surface) if window is not None else None
                time.sleep(POLL_INTERVAL)
        except Exception as error:
            observation.update(state='OBSERVATION_INTERRUPTED', error_type=type(error).__name__)
            raise
        finally:
            observation.update(samples=samples, unconfirmed_samples=unconfirmed, observed_states=states)
            durable_json(path, observation)
        code = 'APPLICATION_STARTUP_DIALOG_VISIBLE' if observation['state']=='STARTUP_DIALOG_VISIBLE' else 'APPLICATION_NOT_READY'
        raise tagged(Conflict('A unique private task document was not confirmed'), code)

    def _normal_close_binding(self, root):
        import win32gui

        return (root if win32gui.IsWindowEnabled(root.hwnd) else
                active_owned_binding(root, self.api, ignore_independent_windows=True, pixels_only=self.pixels_only))

    def _close_target(self, window, attempts, deadline):
        import win32gui

        root = window.binding

        def check_task():
            self._check_window(window, include_output=self.root is not None, code='APPLICATION_NOT_READY',
                               deadline=deadline)

        try:
            check_task()
            active = self._normal_close_binding(root)
            thread = self._thread(active.hwnd)
            if thread is None or (active.hwnd, thread) in attempts:
                return None
        except (Conflict, Denied):
            return None

        native = NativeWindow(active, check=self.check_process)
        intent = {**self.identity, **asdict(active), 'thread_id': thread, 'task_window': self._record(window)}
        write_new(self.directory / f'application-close-intent-{len(attempts) + 1}.json', intent)
        target = (active.hwnd, thread)
        attempt = attempts[target] = {'hwnd': active.hwnd, 'thread_id': thread, 'posted': False}
        check_task()
        native.check()
        if self._normal_close_binding(root) != active or self._thread(active.hwnd) != thread:
            raise Conflict('Close target changed after the normal close intent')
        attempt['posted'] = None
        win32gui.PostMessage(active.hwnd, 0x10, 0, 0)  # WM_CLOSE
        attempt['posted'] = True
        return target

    def close(self, job, *, wait_for_descendants=None):
        """Post a normal close only to a proven task window (or its owned modal)."""
        deadline = time.monotonic() + CLEANUP_TIMEOUT
        registered = {(self.root.binding.hwnd, self.root.thread_id)} if self.root else set()
        attempts = {}
        pending = None
        prior = None
        observation = None
        error_type = None
        job_processes_at_root_exit = None
        while time.monotonic() < deadline:
            try:
                root_exited = self.process.poll() is not None
                if root_exited:
                    remaining = job.active_count()
                    if job_processes_at_root_exit is None:
                        job_processes_at_root_exit = remaining
                    if remaining == 0:
                        break
                if not root_exited and error_type is None:
                    self.check_process()
                    if pending and self._thread(pending[0]) != pending[1]:
                        pending = None
                    if pending is None and len(attempts) < MAX_CLOSE_REQUESTS:
                        window, observation = self._observe(deadline, include_output=self.root is not None)
                        if window:
                            registered.add((window.binding.hwnd, window.thread_id))
                            if window == prior:
                                pending = self._close_target(window, attempts, deadline)
                        prior = window
            except Exception as error:
                # Stop sending closes when an attempt cannot be confirmed. Keep observing exits.
                error_type = type(error).__name__
            time.sleep(POLL_INTERVAL)

        root_exited = self.process.poll() is not None
        remaining = job.active_count()
        waited = None
        if root_exited and remaining and wait_for_descendants is not None:
            # Some OS helpers outlive a normally closed application. Keep the
            # original job handle and observe membership without sending input.
            started = time.monotonic()
            until = started + PASSIVE_JOB_WAIT
            while remaining and time.monotonic() < until:
                try:
                    wait_for_descendants()
                except Exception as error:
                    error_type = type(error).__name__
                    break
                time.sleep(min(.5, max(0, until-time.monotonic())))
                remaining = job.active_count()
            waited = round(time.monotonic() - started, 3)
        windows_left = []
        window_released = root_exited
        try:
            if not root_exited and registered:
                self.check_process()
                windows_left = [(hwnd, thread) for hwnd, thread in sorted(registered) if self._thread(hwnd) == thread]
                window_released = not windows_left and observation is not None and observation['state'] in {
                    'NO_VISIBLE_WINDOW', 'TASK_DOCUMENT_UNCONFIRMED'}
            for (hwnd, thread), attempt in attempts.items():
                attempt['target_released'] = root_exited or self._thread(hwnd) != thread
        except Exception as error:
            error_type = error_type or type(error).__name__
        result = {'confirmed': root_exited and remaining == 0 and window_released,
                  'window_released': window_released, 'root_process_released': root_exited,
                  'processes_released': root_exited and remaining == 0, 'job_released': remaining == 0,
                  'active_job_processes': remaining, 'job_processes_at_root_exit': job_processes_at_root_exit,
                  'close_attempts': list(attempts.values())}
        if error_type:
            result['error_type'] = error_type
        if waited is not None:
            result['passive_job_wait_seconds'] = waited
        if observation is not None:
            result['last_window_observation'] = observation
        if windows_left:
            result['remaining_task_windows'] = [{'hwnd': hwnd, 'thread_id': thread} for hwnd, thread in windows_left]
        if remaining:
            self._record_remaining_members(job, result)
        return result

    def _record_remaining_members(self, job, result):
        import psutil

        try:
            members = []
            for pid in sorted(pid for pid in job.active_pids() if pid)[:64]:
                try:
                    members.append({'pid': pid, 'created': psutil.Process(pid).create_time()})
                except psutil.NoSuchProcess:
                    continue
            still_in_job = set(job.active_pids())
            result['remaining_job_processes'] = [member for member in members if member['pid'] in still_in_job]
        except Exception as error:
            result['job_observation_error_type'] = type(error).__name__
