"""Verify one grid selection in a fresh private Windows Character Map."""

from dataclasses import asdict
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import time
from uuid import uuid4

from PIL import Image, ImageChops

from flowcraft.computer.application_binding import executable_identity, require_idle
from flowcraft.computer.hosts.artifact_application import _child_environment_at
from flowcraft.computer.private_desktop import DesktopAPI, OwnedProcessJob, PrivateDesktopProcess
from flowcraft.computer.session import write_new
from flowcraft.computer.window_messages import BackgroundWindow, NativeWindow, WindowBinding
from flowcraft.execution.file_policy import Conflict
from flowcraft.records import durable_json


CASE = 'charmap_navigation'
GRID_CLASSES = {'chargridwclass', 'gridwndclass'}
SAMPLE_INTERVAL = .12


def grid_cell(image):
    """Use the center of column 13, row 2 of the observed 20 by 10 grid."""
    def lines(view, cells, start):
        candidates = set()
        for x in range(start, view.width * 29 // 30):
            column = view.crop((x, 0, x + 1, view.height))
            if sum(column.histogram()[:162]) > view.height / 2:
                candidates.add(x)
        matches = [(first, step) for first in candidates for step in range(12, 90)
                   if all(first + i * step in candidates for i in range(1, cells + 1))]
        if len(matches) != 1:
            raise ValueError('Unrecognized Character Map grid')
        return matches[0]

    mono = image.convert('L')
    left, width = lines(mono, 20, mono.width // 30)
    top, height = lines(mono.transpose(Image.Transpose.TRANSPOSE), 10, mono.height // 6)
    return left + 12 * width + width // 2, top + height + height // 2, width, height


def magnified_cell(before, after, cell):
    """Check for the same glyph at twice the size in the in-grid preview."""
    x, y, width, height = cell

    def ink(image, dx, dy):
        region = image.crop((x - dx, y - dy, x + dx, y + dy)).convert('L')
        mask = region.point(lambda value: 255 if value < 155 else 0)
        bounds = mask.getbbox()
        if not bounds or min(bounds[:2]) < 1 or bounds[2] >= region.width or bounds[3] >= region.height:
            return None
        return mask.crop(bounds)

    small = ink(before, width // 2 - 2, height // 2 - 2)
    large = ink(after, 5 * width // 4, 7 * height // 8)
    if small is None or large is None or large.height < 2 * small.height or large.width < 2 * small.width:
        return False
    difference = ImageChops.difference(small.resize((24, 24)), large.resize((24, 24)))
    return sum(level * count for level, count in enumerate(difference.histogram())) / (24 * 24 * 255) < .24


def _cell_evidence(before, after, cell):
    if before.size != after.size:
        return {'cell_changed': False, 'magnified_cell': False}
    x, y, width, height = cell
    bounds = x - width, y - height, x + width, y + height
    changed = ImageChops.difference(before.crop(bounds), after.crop(bounds)).getbbox() is not None
    return {'cell_changed': changed, 'magnified_cell': changed and magnified_cell(before, after, cell)}


def _signature(frame):
    return frame['sha256'], frame['geometry']


class CharacterMapWindow(BackgroundWindow):
    def image(self, frame):
        data = (self.directory / (frame['frame_id'] + '.png')).read_bytes()
        if sha256(data).hexdigest() != frame['sha256']:
            raise Conflict('Character Map frame changed on disk')
        with Image.open(BytesIO(data)) as image:
            return image.convert('RGB')

    def _grid_hit(self, frame, x, y):
        hwnd, point = self.native.hit(x, y)
        self._target(frame, hwnd)
        if hwnd == self.binding.hwnd or not any(
            control['hwnd'] == hwnd and control['class'].casefold() in GRID_CLASSES
            for control in frame['controls']
        ):
            raise Conflict('Character Map selection does not target the owned character grid')
        return hwnd, point

    def select_cell(self, frame, cell, verify):
        x, y, _, _ = cell
        current = self._fresh(frame['frame_id'])
        hwnd, point = self._grid_hit(current, x, y)

        def dispatch():
            if self._grid_hit(current, x, y) != (hwnd, point):
                raise Conflict('Character Map grid receiver moved')
            self.native.private_focus(hwnd)
            self.native.post_pixel_click(hwnd, point, 'left')

        return self._act(frame['frame_id'], str(uuid4()), 'click',
                         {'method': 'queued_messages', 'hwnd': hwnd, 'x': x, 'y': y,
                          'private_focus': True}, dispatch, verify)


def _check_selection(window, result):
    before = window.observe()
    deadline = time.monotonic() + 3.5
    samples = 1
    while time.monotonic() < deadline:
        time.sleep(SAMPLE_INTERVAL)
        current = window.observe()
        samples += 1
        if _signature(before) == _signature(current):
            before = current
            break
        before = current
    else:
        raise Conflict('Character Map frame did not stabilize before input')
    result.update(before_frame=before, render_method=before['method'], readback=True,
                  stable={'status': 'SATISFIED', 'samples': samples})
    original = window.image(before)
    cell = grid_cell(original)
    result['cell'] = dict(zip(('x', 'y', 'width', 'height'), cell, strict=True))
    previous = None
    samples = 0

    def verify():
        nonlocal previous, samples
        after = window.observe()
        samples += 1
        if after['geometry'] != before['geometry']:
            raise Conflict('Character Map moved after selection')
        if after['sha256'] == before['sha256']:
            previous = None
            return False
        result.setdefault('change', {'status': 'SATISFIED', 'samples': samples})
        result['after_frame'] = after
        result.update(_cell_evidence(original, window.image(after), cell))
        matched = result['magnified_cell']
        if matched and previous and _signature(previous) == _signature(after):
            result['settled'] = {'status': 'SATISFIED', 'samples': samples}
            return True
        previous = after if matched else None
        return False

    result['action'] = window.select_cell(before, cell, verify)
    return result['action']['state'] == 'VERIFIED'


def _wait_for_window(api, desktop, process, check):
    import win32con
    import win32gui
    import win32process

    prior = None
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        check()
        if process.poll() is not None:
            raise Conflict('Character Map exited before its window appeared')
        roots = [
            hwnd for hwnd in api.windows(api.thread_handle())
            if win32process.GetWindowThreadProcessId(hwnd)[1] == process.pid
            and win32gui.IsWindowVisible(hwnd) and not win32gui.GetWindow(hwnd, win32con.GW_OWNER)
        ]
        if len(roots) == 1 and roots[0] == prior:
            return WindowBinding(prior, process.pid, process.created, desktop)
        prior = roots[0] if len(roots) == 1 else None
        time.sleep(SAMPLE_INTERVAL)
    raise Conflict('Character Map did not identify a unique owned private window')


def _cleanup(work, job, process, binding):
    import win32con
    import win32gui

    cleanup = {'confirmed': False, 'window_released': False, 'processes_released': False}
    try:
        if binding and process.poll() is None:
            # Cleanup can proceed after cancellation only while ownership and the inactive
            # Desktop are independently re-proven. Never send a second close.
            NativeWindow(binding).check()
            if not job.contains(process):
                raise Conflict('Character Map process left its owned job')
            write_new(work / 'close-intent.json', asdict(binding))
            win32gui.PostMessage(binding.hwnd, win32con.WM_CLOSE, 0, 0)
        if process is not None:
            process.wait(4)
    except Exception as error:
        cleanup['close_error_type'] = type(error).__name__
    try:
        root_released = process is None or process.poll() is not None
        remaining = job.active_count()
        cleanup.update(window_released=root_released, root_process_released=root_released,
                       active_job_processes=remaining, processes_released=root_released and remaining == 0)
        cleanup['confirmed'] = cleanup['processes_released']
    except Exception as error:
        cleanup['observation_error_type'] = type(error).__name__
    finally:
        try:
            if process is not None:
                process.close()
        finally:
            job.close()
            durable_json(work / 'application-cleanup.json', cleanup)
    return cleanup


def probe_charmap(directory, request, check, result):
    import psutil
    import win32api

    desktop = request['desktop']
    api = DesktopAPI()
    work = directory / 'charmap'
    work.mkdir()
    executable, digest = executable_identity(Path(win32api.GetSystemDirectory()) / 'charmap.exe')
    require_idle(executable)
    environment = _child_environment_at(work)
    check()
    write_new(work / 'application-launch-intent.json',
              {'executable': str(executable), 'sha256': digest, 'desktop': desktop})
    result.update(application=executable.name, execution_kind='background_win32')
    job = OwnedProcessJob()
    process = binding = None
    try:
        process = PrivateDesktopProcess([executable], desktop, env=environment, cwd=work, job=job)
        identity = {'pid': process.pid, 'created': process.created}
        durable_json(work / 'application-process.json', identity)
        owner = psutil.Process(process.pid)
        if not job.contains(process) or Path(owner.exe()) != executable or owner.create_time() != process.created:
            raise Conflict('Character Map process identity did not match its launch')
        result['process'] = identity
        binding = _wait_for_window(api, desktop, process, check)
        result['target'] = asdict(binding)
        durable_json(directory / 'target.json', result['target'])
        window = CharacterMapWindow(binding, work / 'actions', check=check)
        result['capability_passed'] = _check_selection(window, result)
        result['navigation'] = result['capability_passed']
    finally:
        cleanup = _cleanup(work, job, process, binding)
        result.update(target_closed=cleanup['window_released'], target_process_exited=cleanup['processes_released'],
                      cleanup_confirmed=cleanup['confirmed'], cleanup=cleanup)
