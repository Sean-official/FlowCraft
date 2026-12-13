"""Bounded, read-only observation of a private application's staged output."""
import hashlib
import os
import stat
import time
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from flowcraft.artifacts.formats import format_from_path, verify_format
from flowcraft.computer.session import safe, write_new
from flowcraft.execution.file_policy import Conflict, Denied


def file_info(path, limit):
    info = safe(path).lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise Denied('Staged artifact must be a private regular file')
    if info.st_size > limit:
        raise Denied('Staged artifact exceeds the workspace file bound')
    return info


def _open_output(path):
    if os.name != 'nt':
        return path.open('rb')
    import msvcrt
    import pywintypes
    import win32con
    import win32file

    # Readers may coexist. An application still holding write access makes this
    # open fail even if that writer shares read access or has flushed a prefix.
    try:
        handle = win32file.CreateFile(str(path), win32con.GENERIC_READ, win32con.FILE_SHARE_READ, None,
                                      win32con.OPEN_EXISTING, win32file.FILE_FLAG_OPEN_REPARSE_POINT, None)
    except pywintypes.error as error:
        if error.winerror in (2, 3):
            raise FileNotFoundError from None
        if error.winerror in (5, 32, 33):
            raise PermissionError from None
        raise
    try:
        fd = msvcrt.open_osfhandle(int(handle), os.O_RDONLY | os.O_BINARY)
    except BaseException:
        handle.Close()
        raise
    handle.Detach()  # The Python stream now owns the handle via its CRT descriptor.
    return os.fdopen(fd, 'rb')


class _ChangedDuringRead(Conflict):
    pass


def _stamp(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def read_private_file(path, limit, *, completed_output=False):
    initial = file_info(path, limit)
    with (_open_output(path) if completed_output else path.open('rb')) as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(initial, opened):
            raise _ChangedDuringRead('Staged artifact changed before it was opened')
        raw = stream.read(limit + 1)
        final = file_info(path, limit)
        if (not os.path.samestat(opened, final) or len(raw) != initial.st_size
                or initial.st_size != final.st_size or initial.st_mtime_ns != final.st_mtime_ns):
            raise _ChangedDuringRead('Staged artifact changed during readback')
    return raw


class WorkingCopyBaseline:
    """Distinguish a user's edit from the seed and autonomous startup rewrites."""
    def __init__(self, path, limit, seed_digest, receipt):
        self.path, self.limit, self.seed_digest, self.receipt = path, limit, seed_digest, receipt
        self.pre_input_digest = None
        self.cached_stamp = self.cached_digest = None

    def before_input(self, action_id, observation):
        if self.pre_input_digest is not None:
            return
        original = read_private_file(self.path, self.limit)
        digest = hashlib.sha256(original).hexdigest()
        write_new(self.receipt, {'action_id': action_id, 'session_id': observation.session_id,
            'before_frame_id': observation.frame_id, 'opened_document': self.path.name,
            'seed_sha256': self.seed_digest, 'before_input_sha256': digest})
        self.pre_input_digest = digest

    def metadata(self):
        current = None
        try:
            if self.pre_input_digest is not None:
                stamp = _stamp(file_info(self.path, self.limit))
                if stamp != self.cached_stamp:
                    raw = read_private_file(self.path, self.limit, completed_output=True)
                    self.cached_digest = hashlib.sha256(raw).hexdigest()
                    self.cached_stamp = stamp
                current = self.cached_digest
        except (FileNotFoundError, PermissionError, _ChangedDuringRead):
            pass
        return {'working_copy_digest': current, 'working_copy_input_started': self.pre_input_digest is not None,
                'working_copy_changed': current is not None and current not in (self.seed_digest, self.pre_input_digest)}


QUIET_SECONDS = .25
IDLE_SECONDS = 4
MAX_READBACK_SECONDS = 30


class OutputReadback:
    def __init__(self, path, limit):
        self.path = path
        self.limit = limit
        self.format = format_from_path(path)
        self.samples = 0
        self.status = 'not_observed'

    def wait(self, check, *, wait_for_creation=False, unchanged_digests=()):
        previous = since = None
        last_progress = time.monotonic()
        deadline = last_progress + MAX_READBACK_SECONDS
        while True:
            check()
            now = time.monotonic()
            self.samples += 1
            try:
                info = file_info(self.path, self.limit)
                identity = _stamp(info)
                if not info.st_size and not wait_for_creation:
                    self.status = 'not_observed'
                    return None
                if identity != previous:
                    previous, since, last_progress = identity, now, now
                    self.status = 'writing'
                elif info.st_size and now - since >= QUIET_SECONDS:
                    raw = read_private_file(self.path, self.limit, completed_output=True)
                    if not raw or _stamp(file_info(self.path, self.limit)) != identity:
                        raise _ChangedDuringRead('A new version appeared during the output quiet interval')
                    if unchanged_digests and hashlib.sha256(raw).hexdigest() in unchanged_digests:
                        self.status = 'working_copy_unchanged'
                        if not wait_for_creation:
                            return None
                    elif self.format:
                        try:
                            verify_format(raw, self.format)
                        except (ValueError, KeyError, OSError, BadZipFile, ParseError, RecursionError):
                            self.status = 'invalid_format'
                        except Denied:
                            self.status = 'invalid_format'
                            raise
                        else:
                            return raw
                    else:
                        return raw  # The original host business verifier still gates publication.
            except FileNotFoundError:
                previous = None
                self.status = 'not_observed'
                if not wait_for_creation:
                    return None
            except PermissionError:
                # A writer remaining open is not evidence of additional business progress.
                self.status = 'writing'
            except _ChangedDuringRead:
                previous = None
                self.status = 'writing'
            remaining = min(deadline, last_progress + IDLE_SECONDS) - time.monotonic()
            if remaining <= 0:
                return None
            time.sleep(min(.08, remaining))
