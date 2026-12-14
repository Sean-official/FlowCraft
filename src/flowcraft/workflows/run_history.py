"""Project-scoped candidates for frozen runs. Manifest bodies remain authoritative."""
from collections import defaultdict
from functools import lru_cache
import json
import os
from pathlib import Path
import stat
from threading import RLock
import uuid

from flowcraft.execution.file_policy import Conflict


def _reparse(info):
    return bool(getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0))


def _signature(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _valid_folder(name):
    try:
        return str(uuid.UUID(name)) == name.lower()
    except (ValueError, AttributeError):
        return False


def _record_stat(directory, filename):
    parent = directory.lstat()
    if not stat.S_ISDIR(parent.st_mode) or _reparse(parent):
        raise ValueError('Run directory is redirected')
    info = (directory / filename).lstat()
    if not stat.S_ISREG(info.st_mode) or _reparse(info):
        raise ValueError('Run manifest is redirected')
    return info


def _read_record(directory, filename, before=None):
    path = directory / filename
    before = before or _record_stat(directory, filename)
    with path.open('rb') as stream:
        opened = os.fstat(stream.fileno())
        if not os.path.samestat(before, opened):
            raise OSError('Run manifest changed before read')
        manifest = json.loads(stream.read().decode('utf-8'))
        current = _record_stat(directory, filename)
        # Windows lstat may expose birth time as ctime while fstat exposes the
        # change time. Compare path to path and handle to handle.
        if _signature(before) != _signature(current) or _signature(opened) != _signature(os.fstat(stream.fileno())):
            raise OSError('Run manifest changed during read')
    if (not isinstance(manifest, dict) or manifest.get('run_id') != directory.name.lower()
            or not isinstance(manifest.get('workspace'), str)):
        raise ValueError('Invalid run manifest')
    return manifest, _signature(current)


def _read_manifest(directory, before=None):
    return _read_record(directory, 'manifest.json', before)


def report_matches_manifest(report, manifest):
    if not isinstance(report, dict):
        return False
    workspace = report.get('workspace')
    return (isinstance(workspace, str) and os.path.normcase(workspace) == os.path.normcase(manifest['workspace'])
            and report.get('run_id') == manifest['run_id'] and report.get('version') == manifest.get('version'))


def _watch(root):
    if os.name == 'nt':
        try:
            import pywintypes
            from ._history_changes import WindowsHistoryChanges
            try:
                return WindowsHistoryChanges(root)
            except pywintypes.error:
                return None
        except ImportError:
            return None
    return None


class RunHistoryIndex:
    """An in-process index shared by projects using the same execution root."""

    def __init__(self, root):
        self.root = root
        self._lock = RLock()
        self._root_key = None
        self._watch = None
        self._signatures = {}
        self._owners = {}
        self._by_owner = defaultdict(set)
        self._retry = set()

    def _forget(self, name):
        self._retry.discard(name)
        self._signatures.pop(name, None)
        for key in self._owners.pop(name, ()):
            names = self._by_owner[key]
            names.discard(name)
            if not names:
                del self._by_owner[key]

    def _assign_owner(self, name, manifest):
        owner = os.path.normcase(manifest['workspace'])
        workflow = manifest.get('workflow_id')
        keys = [(owner, None)]
        if isinstance(workflow, str):
            keys.append((owner, workflow))
        known = self._owners.setdefault(name, set())
        known.update(keys)
        for key in keys:
            self._by_owner[key].add(name)

    def _unverified(self, directory):
        # A crash or external restore may leave the report before the manifest.
        # A pending report can block an edit; it cannot supply a history row.
        name = directory.name
        try:
            report, _ = _read_record(directory, 'report.json')
        except FileNotFoundError:
            if name in self._owners and directory.exists():
                self._retry.add(name)
            else:
                self._forget(name)
            return
        except OSError:
            self._retry.add(name)
            return
        except (ValueError, RecursionError):
            if name in self._owners:
                self._retry.add(name)
            else:
                self._retry.discard(name)
            return
        if report.get('status') in {'QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'CANCELLING',
                                    'WAITING_APPROVAL', 'INTERRUPTED', 'NEEDS_REVIEW'}:
            self._assign_owner(name, report)
        if name in self._owners:
            self._retry.add(name)
        else:
            self._retry.discard(name)

    def _update(self, name, *, force):
        directory = self.root / name
        try:
            before = _record_stat(directory, 'manifest.json')
            stamp = _signature(before)
            if not force and name not in self._retry and self._signatures.get(name) == stamp:
                return
            manifest, stamp = _read_manifest(directory, before)
        except (FileNotFoundError, ValueError, RecursionError):
            self._unverified(directory)
            return
        except OSError:
            self._retry.add(name)
            return
        self._forget(name)
        self._signatures[name] = stamp
        self._assign_owner(name, manifest)

    def _reconcile(self, *, force):
        with os.scandir(self.root) as entries:
            names = {os.path.normcase(e.name) for e in entries if _valid_folder(e.name) and e.is_dir(follow_symlinks=False)}
        for name in self._owners.keys() - names:
            self._forget(name)
        self._retry.intersection_update(names)
        for name in names:
            self._update(name, force=force)

    def _sync(self):
        try:
            info = self.root.stat()
        except FileNotFoundError:
            return False
        identity = (info.st_dev, info.st_ino, getattr(info, 'st_birthtime_ns', None))
        if identity != self._root_key:
            if self._watch:
                self._watch.close()
            self._watch = _watch(self.root)
            self._signatures.clear()
            self._owners.clear()
            self._by_owner.clear()
            self._retry.clear()
            # Arm notifications before backfilling. Edits during backfill will
            # still be queued when changes() runs below.
            self._reconcile(force=True)
            self._root_key = identity
        elif self._watch is None:
            self._reconcile(force=os.name == 'nt')
        if self._watch is not None:
            try:
                changes = self._watch.changes(self._signatures)
            except OSError:
                self._watch.close()
                self._watch = _watch(self.root)
                changes = None
            if changes is None:
                self._reconcile(force=True)
            else:
                for name in changes | self._retry:
                    if _valid_folder(name):
                        self._update(name, force=True)
        return True

    def manifests(self, workspace, workflow_id=None, *, for_lock=False):
        project = os.path.normcase(str(workspace))
        with self._lock:
            if not self._sync():
                return
            key = (project, workflow_id)
            if for_lock and any(name not in self._owners or key in self._owners[name] for name in self._retry):
                raise Conflict('Cannot verify the current run manifests for this workflow')
            candidates = tuple(self._by_owner.get(key, ()))
        for name in candidates:
            directory = self.root / name
            try:
                manifest, _ = _read_manifest(directory)
            except FileNotFoundError:
                self.published(name)
                if for_lock and (directory / 'report.json').is_file():
                    raise Conflict('Cannot verify the current run manifest for this workflow') from None
                continue
            except (OSError, ValueError, RecursionError):
                self.published(name)
                if for_lock:
                    raise Conflict('Cannot verify the current run manifest for this workflow') from None
                continue
            if (os.path.normcase(manifest['workspace']) == project
                    and (workflow_id is None or manifest.get('workflow_id') == workflow_id)):
                yield directory, manifest
            else:
                self.published(name)

    def published(self, name):
        with self._lock:
            self._retry.add(os.path.normcase(name))


@lru_cache(maxsize=16)
def _index(root):
    return RunHistoryIndex(root)


def workspace_manifests(runs_root, workspace, *, workflow_id=None, for_lock=False):
    return _index(Path(runs_root).absolute()).manifests(workspace, workflow_id, for_lock=for_lock)


def manifest_published(run_dir):
    _index(run_dir.parent.absolute()).published(run_dir.name)
