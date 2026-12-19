"""7-Zip's result can be owned by the hidden progress dialog of the admitted ZIP."""

import hashlib
import re

from flowcraft.computer.hosts.artifact_output import read_private_file
from flowcraft.computer.hosts.artifact_window import ArtifactWindow
from flowcraft.computer.native_driver import NativeContext, OwnedWindowTransition
from flowcraft.computer.window_messages import NativeWindow
from flowcraft.execution.file_policy import Conflict
from flowcraft.records import json_digest


_TEST_TITLE = re.compile(r'(?:(?:[1-9]?[0-9]|100)% )?(?:正在测试|Testing)', re.IGNORECASE)


class ArchiveTestWindow(ArtifactWindow):
    """Extend only this fixed diagnostic's already admitted document lifetime."""

    testing = False

    def begin_test(self):
        if self.root is None or self.testing:
            raise Conflict('The admitted archive test can only be dispatched once')
        self.check_task_window()
        data = read_private_file(self.source, 4096)
        if hashlib.sha256(data).hexdigest() != self.document['sha256']:
            raise Conflict('The staged test archive changed before dispatch')
        self.testing = True

    def _progress_root(self, hwnd):
        import win32gui

        if (not self.testing or self.root is None or hwnd != self.root.binding.hwnd
                or self._thread(hwnd) != self.root.thread_id or win32gui.GetClassName(hwnd) != '7-Zip::FM'):
            return False
        title = win32gui.GetWindowText(hwnd)
        return title.endswith(' 7-Zip') and _TEST_TITLE.fullmatch(title.removesuffix(' 7-Zip')) is not None

    def _caption(self, hwnd, *, include_output):
        return (super()._caption(hwnd, include_output=include_output)
                or ('staged_archive_test_caption' if self._progress_root(hwnd) else None))

    def result_binding(self):
        import win32gui

        if self.root is None or not self._progress_root(self.root.binding.hwnd):
            return None
        root = self.root.binding
        windows = self.api.windows(self.api.thread_handle())
        progress = {hwnd for hwnd in windows if win32gui.GetWindow(hwnd, 4) == root.hwnd and self._thread(hwnd)
                    and win32gui.GetClassName(hwnd) == '#32770'
                    and _TEST_TITLE.fullmatch(win32gui.GetWindowText(hwnd))}
        results = [hwnd for hwnd in windows if win32gui.GetWindow(hwnd, 4) in progress and self._thread(hwnd)
                   and win32gui.IsWindowVisible(hwnd) and win32gui.IsWindowEnabled(hwnd)
                   and win32gui.GetClassName(hwnd) == '#32770' and win32gui.GetWindowText(hwnd) == '7-Zip']
        if len(results) > 1:
            raise OwnedWindowTransition('The archive test has several possible result dialogs')
        return self._binding(results[0]) if results else None

    def context(self, host, check):
        def check_owner():
            check()
            host.check_owner()

        check_owner()
        binding = self.result_binding()
        if binding is None:
            return host.context(check)

        def check_scope():
            check_owner()
            if self.result_binding() != binding:
                raise OwnedWindowTransition('The owned archive test dialog changed')

        native = NativeWindow(binding, check=check_scope)
        scope = 'owned-window-' + json_digest((binding.desktop, binding.pid, binding.created, binding.hwnd))[:16]
        return NativeContext(binding, native, check_scope, scope, close=host.close, check_owner=check_owner)

    def _normal_close_binding(self, root):
        return self.result_binding() or super()._normal_close_binding(root)
