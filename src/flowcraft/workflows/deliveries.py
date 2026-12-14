"""Run-scoped, verified delivery snapshots and their project retention index."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import sqlite3
import stat
from tempfile import NamedTemporaryFile
from urllib.parse import quote
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import Field, JsonValue, StrictBool

from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy
from flowcraft.execution.failures import tagged
from flowcraft.artifacts.content import OutputFormatError
from flowcraft.artifacts.formats import image_format
from flowcraft.artifacts.store import managed_output_path
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.definition import ResolvedDeliverable, load_spec
from flowcraft.workspace.paths import path_metadata
from flowcraft.workspace.entries import _rename_without_replacing


_SCHEMA = """
CREATE TABLE IF NOT EXISTS delivery_runs (
    run_id TEXT PRIMARY KEY, project TEXT NOT NULL, workflow_id TEXT, version TEXT NOT NULL,
    declarations TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'pending',
    success_order INTEGER, finished_utc TEXT, pinned INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS delivery_history ON delivery_runs(project, workflow_id, success_order);
CREATE TABLE IF NOT EXISTS delivery_outputs (
    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, node TEXT NOT NULL, output TEXT NOT NULL,
    kind TEXT NOT NULL, file_backed INTEGER NOT NULL, value TEXT NOT NULL,
    ready INTEGER NOT NULL, selected INTEGER NOT NULL DEFAULT 0,
    UNIQUE(run_id, node, output, value)
);
CREATE TABLE IF NOT EXISTS delivery_files (
    project TEXT NOT NULL, run_id TEXT NOT NULL, path TEXT NOT NULL, output_id INTEGER UNIQUE,
    size INTEGER NOT NULL, sha256 TEXT NOT NULL, storage_key TEXT, state TEXT NOT NULL DEFAULT 'live',
    PRIMARY KEY (run_id, path)
);
CREATE TABLE IF NOT EXISTS latest_deliveries (
    project TEXT NOT NULL, workflow_id TEXT NOT NULL, run_id TEXT NOT NULL,
    PRIMARY KEY (project, workflow_id)
);
CREATE TABLE IF NOT EXISTS delivery_inputs (
    project TEXT NOT NULL, consumer_run TEXT NOT NULL, source_run TEXT NOT NULL,
    node TEXT NOT NULL, output TEXT NOT NULL,
    PRIMARY KEY (consumer_run, source_run, node, output)
);
CREATE INDEX IF NOT EXISTS delivery_references ON delivery_inputs(project, source_run);
CREATE TABLE IF NOT EXISTS reusable_results (
    id INTEGER PRIMARY KEY, project TEXT NOT NULL, workflow_id TEXT NOT NULL,
    result_key TEXT NOT NULL, run_id TEXT NOT NULL, node TEXT NOT NULL, path TEXT NOT NULL,
    UNIQUE(run_id, node)
);
CREATE INDEX IF NOT EXISTS reusable_result_lookup ON reusable_results(project, workflow_id, result_key, id);
"""
_TERMINAL = frozenset({'SUCCEEDED', 'CANCELLED', 'REJECTED', 'BUDGET_EXCEEDED'})
_REUSABLE_REPORT_STATES = _TERMINAL | {'FAILED'}
_FILE_ERRORS = (OSError, Denied, Conflict)
_IMAGE_TYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
                'gif': 'image/gif', 'webp': 'image/webp', 'bmp': 'image/bmp'}
_TOOL_CACHE_PATH = re.compile(
    r'[A-Za-z][A-Za-z0-9_]{0,47}(?:(?:-text|-cu)?(?:-r[1-9][0-9]*)?\.[a-z0-9]{1,12}|/output\.(?:xlsx|csv|docx|pdf))'
)
_REUSABLE_CACHE_PATH = re.compile(r'([A-Za-z][A-Za-z0-9_]{0,47})(?:-r[1-9][0-9]*)?\.[a-z0-9]{1,12}')
_REUSE_LIMIT = 20
_HISTORY_LIMIT = 20
_CLEANUP_LIMIT = 100


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)


def _uuid(value) -> str:
    return str(uuid.UUID(str(value)))


def _declarations(declarations, manifest) -> list[dict]:
    authored = manifest.get('purpose_workflow', {}).get('deliverable_sources', {})
    return [
        {'name': item.name, 'kind': item.kind, 'source': item.source.model_dump(mode='json'),
         **({'author_source': authored[item.name]} if item.name in authored else {})}
        for item in declarations
    ]


def _storage_key(info):
    # On Windows 3.11 path stat still reports creation time in st_ctime_ns.
    creation = getattr(info, 'st_birthtime_ns', info.st_ctime_ns)
    return f'{info.st_dev}:{info.st_ino}:{creation}:{info.st_mtime_ns}'


@dataclass(frozen=True)
class ArchivedValue:
    kind: str
    file_backed: bool
    value: JsonValue


class DeliveryStore:
    def __init__(self, runs_root: Path, workspace: Path):
        self.runs_root = Path(runs_root).resolve()
        self.policy = FilePolicy(Path(workspace))
        self.project = os.path.normcase(str(self.policy.root))
        self.index = self.runs_root.parent / 'workflows-control' / 'deliveries.sqlite3'

    @contextmanager
    def _db(self, *, write=False):
        self.index.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.index, timeout=10)) as db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            db.executescript(_SCHEMA)
            with db:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield db

    def _binding(self, manifest):
        if os.path.normcase(manifest['workspace']) != self.project:
            raise FileNotFoundError('Run does not belong to this project')
        workflow_id = manifest.get('workflow_id')
        return _uuid(manifest['run_id']), _uuid(workflow_id) if workflow_id else None, manifest['version']

    def _run_file(self, run_id, name):
        folder = self.runs_root / _uuid(run_id)
        if folder.resolve() != folder:
            raise Denied('Run directory was redirected')
        path = folder / name
        if not stat.S_ISREG(path_metadata(path, visible=False, reject_reparse=True).st_mode):
            raise Denied('Run record must be a regular file')
        return path

    def _manifest(self, run_id):
        manifest = json.loads(self._run_file(run_id, 'manifest.json').read_bytes())
        if self._binding(manifest)[0] != run_id:
            raise Conflict('Saved run identity differs from its directory')
        return manifest

    def _report(self, manifest):
        run_id, workflow_id, version = self._binding(manifest)
        report = json.loads(self._run_file(run_id, 'report.json').read_bytes())
        if self._binding(report) != (run_id, workflow_id, version):
            raise Conflict('Saved outcome differs from its frozen run')
        return report

    def _registered_run(self, db, run_id):
        return db.execute('SELECT * FROM delivery_runs WHERE project=? AND run_id=?',
                          (self.project, run_id)).fetchone()

    def _start(self, db, manifest, declarations):
        run_id, workflow_id, version = self._binding(manifest)
        saved = _json(_declarations(declarations, manifest))
        db.execute('''INSERT OR IGNORE INTO delivery_runs(run_id,project,workflow_id,version,declarations)
                      VALUES (?,?,?,?,?)''', (run_id, self.project, workflow_id, version, saved))
        row = self._registered_run(db, run_id)
        if row is None or (row['workflow_id'], row['version'], row['declarations']) != (workflow_id, version, saved):
            raise Conflict('Delivery manifest differs from the frozen run')
        return row

    def _artifact_root(self, run_id):
        return self.policy.root / '.flowcraft-artifacts' / run_id

    def _owned_path(self, run_id, relative, *, create_parent=False):
        root = self._artifact_root(run_id)
        parts = PurePosixPath(relative).parts
        if not parts or any(part in {'.', '..', '/'} or '\\' in part or ':' in part for part in parts):
            raise Denied('Invalid registered artifact location')
        path = root.joinpath(*parts)
        if self.policy.bound(path) != path:
            raise Denied('Registered artifact path was redirected')
        current = self.policy.root
        for part in path.relative_to(self.policy.root).parts[:-1]:
            current = current / part
            if create_parent:
                current.mkdir(exist_ok=True)
            if not stat.S_ISDIR(path_metadata(current, visible=False, reject_reparse=True).st_mode):
                raise Denied('Registered artifact requires an ordinary directory')
        return path

    def _identity(self, value):
        if not isinstance(value, dict) or not isinstance(value.get('path'), str):
            raise Conflict('Verified output lacks file evidence')
        size = value.get('size')
        digest = value.get('sha256')
        if (type(size) is not int or not 0 <= size <= self.policy.max_bytes
                or not isinstance(digest, str) or not re.fullmatch('[0-9a-f]{64}', digest)):
            raise Conflict('Verified output lacks file evidence')
        return size, digest

    def _file_info(self, path, size, *, owned):
        info = path_metadata(path, visible=False, reject_reparse=True)
        if not stat.S_ISREG(info.st_mode) or info.st_size != size or (owned and info.st_nlink != 1):
            raise Conflict('Verified artifact is missing or has changed')
        return info

    def _verified_bytes(self, path, size, digest, *, owned=True):
        info = self._file_info(path, size, owned=owned)
        with path.open('rb') as source:
            if not os.path.samestat(info, os.fstat(source.fileno())):
                raise Conflict('Verified artifact was replaced')
            data = source.read(size + 1)
            recent = self._file_info(path, size, owned=owned)
        if (not os.path.samestat(info, recent) or info.st_mtime_ns != recent.st_mtime_ns
                or len(data) != size or sha256(data).hexdigest() != digest):
            raise Conflict('Verified artifact no longer matches its saved evidence')
        return data, recent

    def _publish_candidate(self, path, data):
        staged, opened = None, None
        try:
            with NamedTemporaryFile(prefix='.delivery-', suffix='.tmp', dir=path.parent, delete=False) as stream:
                staged = Path(stream.name)
                opened = os.fstat(stream.fileno())
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if self.policy.bound(path) != path or not os.path.samestat(opened, staged.lstat()):
                raise Conflict('Staged snapshot was redirected or replaced')
            _rename_without_replacing(staged, path)
            info = self._file_info(path, len(data), owned=True)
            if not os.path.samestat(opened, info):
                raise Conflict('Snapshot was replaced during archive publication')
            return info
        finally:
            if staged is not None and opened is not None and staged.parent.resolve() == staged.parent:
                try:
                    if os.path.samestat(opened, staged.lstat()):
                        staged.unlink(missing_ok=True)
                except FileNotFoundError:
                    pass

    def _copy(self, file, value):
        path = self._owned_path(file['run_id'], file['path'], create_parent=True)
        size, digest = file['size'], file['sha256']
        if path.exists():
            # An interrupted transaction may already have published these bytes.
            _, info = self._verified_bytes(path, size, digest)
            return info
        source = self.policy.bound(value['path'])
        data, _ = self._verified_bytes(source, size, digest, owned=False)
        return self._publish_candidate(path, data)

    def _register_file(self, db, run_id, relative, value, *, output_id=None, storage_key=None):
        size, digest = self._identity(value)
        db.execute('''INSERT OR IGNORE INTO delivery_files(project,run_id,path,output_id,size,sha256,storage_key)
                      VALUES (?,?,?,?,?,?,?)''', (self.project, run_id, relative, output_id, size, digest, storage_key))
        row = db.execute('''SELECT * FROM delivery_files WHERE project=? AND run_id=? AND path=?''',
                         (self.project, run_id, relative)).fetchone()
        if row is None or (row['size'], row['sha256'], row['output_id'], row['storage_key'], row['state']) != (
                size, digest, output_id, storage_key, 'live'):
            raise Conflict('Registered artifact identity has changed')

    def register_temporary(self, manifest, node, output, value):
        """Register a verified run-owned result. Public paths remain user files."""
        run_id, _, _ = self._binding(manifest)
        path = self.policy.bound(value['path'])
        root = self._artifact_root(run_id)
        if not path.is_relative_to(root):
            return False
        path = managed_output_path(self.policy, run_id, node, output, value)
        relative = path.relative_to(root).as_posix()
        size, _ = self._identity(value)
        info = self._file_info(path, size, owned=True)
        with self._db(write=True) as db:
            self._register_file(db, run_id, relative, value, storage_key=_storage_key(info))
        return True

    def register_tool_cache(self, manifest, value) -> None:
        """Admit an exact cache returned by a trusted fixed-tool producer."""
        run_id, _, _ = self._binding(manifest)
        size, digest = self._identity(value)
        root, path = self._artifact_root(run_id), Path(value['path'])
        if not path.is_relative_to(root):
            raise Denied('Fixed-tool cache is outside its own run')
        relative = path.relative_to(root)
        name = relative.as_posix()
        if (not relative.parts or relative.parts[0].casefold() in {'outputs', 'deliverables'}
                or _TOOL_CACHE_PATH.fullmatch(name) is None):
            raise Denied('Expected a registered fixed-tool cache location')
        with self._db(write=True) as db:
            _, info = self._verified_bytes(self._owned_path(run_id, name), size, digest)
            self._register_file(db, run_id, name, value, storage_key=_storage_key(info))

    def _reusable_path(self, run_id, node, relative):
        match = _REUSABLE_CACHE_PATH.fullmatch(relative)
        if match is None or match[1] != node:
            raise Denied('Reusable output must be the exact node cache')
        return self._owned_path(run_id, relative)

    def register_reusable_result(self, manifest, node: str, key: str, value: dict) -> None:
        """Index a registered node cache. Its report establishes eligibility for reuse."""
        run_id, workflow_id, _ = self._binding(manifest)
        if workflow_id is None:
            return
        if not re.fullmatch('[0-9a-f]{64}', key):
            raise Conflict('Reusable result key must be a SHA-256 digest')
        size, digest = self._identity(value)
        root, path = self._artifact_root(run_id), Path(value['path'])
        if not path.is_relative_to(root):
            raise Denied('Reusable output is outside its own run')
        relative = path.relative_to(root).as_posix()
        with self._db(write=True) as db:
            path = self._reusable_path(run_id, node, relative)
            file = db.execute('''SELECT * FROM delivery_files WHERE project=? AND run_id=? AND path=?
                                 AND state='live' AND output_id IS NULL''',
                              (self.project, run_id, relative)).fetchone()
            if file is None or (file['size'], file['sha256']) != (size, digest):
                raise Conflict('Reusable output lacks matching fixed-tool cache evidence')
            self._registered_info(file, path)
            db.execute('''INSERT OR IGNORE INTO reusable_results(project,workflow_id,result_key,run_id,node,path)
                          VALUES (?,?,?,?,?,?)''', (self.project, workflow_id, key, run_id, node, relative))
            row = db.execute('SELECT * FROM reusable_results WHERE run_id=? AND node=?', (run_id, node)).fetchone()
            if row is None or (row['project'], row['workflow_id'], row['result_key'], row['path']) != (
                    self.project, workflow_id, key, relative):
                raise Conflict('Reusable output identity changed in the current run')

    def reusable_result(self, manifest, key: str) -> tuple[bytes, str, str, str] | None:
        """Copy verified bytes while holding the same write lock as cleanup."""
        run_id, workflow_id, _ = self._binding(manifest)
        if workflow_id is None or not re.fullmatch('[0-9a-f]{64}', key):
            return None
        try:
            with self._db(write=True) as db:
                files = db.execute('''SELECT f.*, r.node FROM reusable_results AS r
                    JOIN delivery_files AS f ON f.project=r.project AND f.run_id=r.run_id AND f.path=r.path
                    WHERE r.project=? AND r.workflow_id=? AND r.result_key=? AND r.run_id!=?
                    AND f.state='live' AND f.output_id IS NULL AND f.storage_key IS NOT NULL
                    ORDER BY r.id DESC LIMIT ?''', (self.project, workflow_id, key, run_id, _REUSE_LIMIT))
                for file in files:
                    source_run, node = file['run_id'], file['node']
                    try:
                        source = self._manifest(source_run)
                        if self._binding(source)[1] != workflow_id:
                            continue
                        report = self._report(source)
                        if report['status'] not in _REUSABLE_REPORT_STATES or report['nodes'][node] != 'SUCCEEDED':
                            continue
                        value = report['outputs'][node]
                        path = self._reusable_path(source_run, node, file['path'])
                        if (self._identity(value) != (file['size'], file['sha256'])
                                or value['path'] != str(path)):
                            continue
                        data, _ = self._read_registered(file, path)
                    except (*_FILE_ERRORS, KeyError, ValueError, TypeError, RecursionError):
                        continue
                    return data, path.suffix, source_run, node
        except (*_FILE_ERRORS, sqlite3.Error):
            # Cache lookup is optional. The caller can execute the original tool.
            pass
        return None

    def _candidate(self, db, run_id, item, value):
        node, output = item.source.node, item.source.output
        data = _json(value)
        db.execute('''INSERT OR IGNORE INTO delivery_outputs(run_id,node,output,kind,file_backed,value,ready)
                      VALUES (?,?,?,?,?,?,?)''', (run_id, node, output, item.kind, item.file_backed,
                                                    data, not item.file_backed))
        row = db.execute('SELECT * FROM delivery_outputs WHERE run_id=? AND node=? AND output=? AND value=?',
                         (run_id, node, output, data)).fetchone()
        if item.file_backed and not row['ready']:
            suffix = Path(value['path']).suffix.casefold()
            if not re.fullmatch(r'\.[a-z0-9]{1,12}', suffix):
                suffix = '.bin'
            self._register_file(db, run_id, f'deliverables/{row["id"]}{suffix}', value, output_id=row['id'])
        return row

    def capture(self, manifest, declarations: tuple[ResolvedDeliverable, ...], node, output):
        """Capture a verified output before any later node can overwrite it."""
        selected = {(item.source.node, item.source.output): item for item in declarations if item.source.node == node}
        if not selected:
            return
        pending = {}
        with self._db(write=True) as db:
            run = self._start(db, manifest, declarations)
            if run['state'] not in {'pending', 'failed'}:
                return
            for item in selected.values():
                value = item.read_value({node: output})
                row = self._candidate(db, run['run_id'], item, value)
                if not row['ready']:
                    pending[row['id']] = value
        # The exact expected evidence and destination are durable before filesystem writes.
        if pending:
            with self._db(write=True) as db:
                for output_id, value in pending.items():
                    file = db.execute('SELECT * FROM delivery_files WHERE output_id=? AND state=\'live\'',
                                      (output_id,)).fetchone()
                    if file is None:
                        continue
                    try:
                        info = self._copy(file, value)
                    except _FILE_ERRORS:
                        continue
                    db.execute('UPDATE delivery_files SET storage_key=? WHERE output_id=?', (_storage_key(info), output_id))
                    db.execute('UPDATE delivery_outputs SET ready=1 WHERE id=?', (output_id,))

    def record_success(self, manifest, declarations):
        """Assign a durable success ordinal while the executor still owns the run."""
        if declarations:
            with self._db(write=True) as db:
                row = self._start(db, manifest, declarations)
                db.execute('''UPDATE delivery_runs SET success_order=(
                                    SELECT COALESCE(MAX(success_order),0)+1 FROM delivery_runs)
                              WHERE run_id=? AND success_order IS NULL''', (row['run_id'],))

    def _file_for(self, db, entry):
        row = db.execute('SELECT * FROM delivery_files WHERE output_id=? AND state=\'live\'',
                         (entry['id'],)).fetchone()
        if row is None:
            raise Conflict('Archived file is unavailable')
        return row, self._owned_path(row['run_id'], row['path'])

    def _registered_info(self, row, path):
        info = self._file_info(path, row['size'], owned=True)
        if row['storage_key'] != _storage_key(info):
            raise Conflict('Registered artifact has a different native file identity')
        return info

    def _matching_entries(self, db, run_id, declarations, outputs):
        entries = {}
        for item in declarations:
            key = (item.source.node, item.source.output)
            if key in entries:
                continue
            value = _json(item.read_value(outputs))
            row = db.execute('''SELECT * FROM delivery_outputs
                                WHERE run_id=? AND node=? AND output=? AND value=? AND ready=1''',
                             (run_id, *key, value)).fetchone()
            if row is None:
                raise Conflict('Some declared results have no verified snapshot')
            if row['file_backed']:
                file, path = self._file_for(db, row)
                self._registered_info(file, path)
            entries[key] = row
        return entries

    def _latest(self, db, workflow_id):
        return db.execute('''SELECT r.* FROM latest_deliveries AS l
            JOIN delivery_runs AS r ON r.run_id=l.run_id
            WHERE l.project=? AND l.workflow_id=?''', (self.project, workflow_id)).fetchone()

    def finalize(self, manifest, declarations):
        """Select the complete snapshot only after the business success is durable."""
        if not declarations:
            return None
        report = self._report(manifest)
        if report['status'] != 'SUCCEEDED':
            raise Conflict('Only a successful run can commit a delivery snapshot')
        finished = datetime.fromisoformat(report['finished_utc'])
        if finished.tzinfo is None:
            raise Conflict('Successful run has no durable finish time')
        finished = finished.astimezone(timezone.utc).isoformat(timespec='microseconds')
        with self._db(write=True) as db:
            run = self._start(db, manifest, declarations)
            if run['state'] in {'available', 'cleaned'}:
                return self._view(db, run)
            run_id, workflow_id = run['run_id'], run['workflow_id']
            db.execute('UPDATE delivery_runs SET finished_utc=COALESCE(finished_utc,?) WHERE run_id=?',
                       (finished, run_id))
            try:
                entries = self._matching_entries(db, run_id, declarations, report['outputs'])
            except (*_FILE_ERRORS, KeyError, ValueError, TypeError):
                db.execute("UPDATE delivery_runs SET state='failed' WHERE run_id=?", (run_id,))
            else:
                db.executemany('UPDATE delivery_outputs SET selected=1 WHERE id=?',
                               [(entry['id'],) for entry in entries.values()])
                db.execute("UPDATE delivery_runs SET state='available' WHERE run_id=?", (run_id,))
                current = self._latest(db, workflow_id) if workflow_id else None
                if workflow_id and (current is None or self._more_recent(run, finished, current)):
                    db.execute('''INSERT INTO latest_deliveries VALUES (?,?,?)
                                  ON CONFLICT(project,workflow_id) DO UPDATE SET run_id=excluded.run_id''',
                               (self.project, workflow_id, run_id))
            return self._view(db, self._registered_run(db, run_id))

    @staticmethod
    def _more_recent(candidate, finished, current):
        if candidate['success_order'] is not None and current['success_order'] is not None:
            return candidate['success_order'] > current['success_order']
        # A failed archive index write must not give a late retry a new ordinal.
        # The original report is the ordering evidence when its ordinal is missing.
        return (candidate['finished_utc'] or finished) > current['finished_utc']

    def _delivery_plan(self, manifest, report):
        """Resolve the same declarations used to capture this run, including paused edits."""
        run_id = manifest['run_id']
        spec = load_spec(self._run_file(run_id, 'workflow.json'))
        if spec.digest != manifest['version']:
            raise Conflict('Frozen workflow changed before archive retry')
        if report.get('edit_revision'):
            from flowcraft.execution.control import RuntimeControl
            from flowcraft.workflows.paused_edit import effective_manifest
            from flowcraft.workflows.replanning import revisions
            control = RuntimeControl(self.runs_root / run_id, create=False)
            history = revisions.load_history(control, manifest)
            spec = revisions.rebuild_execution_graph(spec, history)
            manifest = effective_manifest(manifest, history)
            if (manifest.get('edit_revision') != report['edit_revision']
                    or revisions.summarize_history(history) != report.get('plan_revisions')):
                raise Conflict('Archived run and revision history disagree')
        return manifest, spec

    def retry(self, run_id):
        """Retry capture of the original report's verified outputs without executing it."""
        run_id = _uuid(run_id)
        manifest = self._manifest(run_id)
        report = self._report(manifest)
        manifest, spec = self._delivery_plan(manifest, report)
        if not manifest.get('delivery_archive'):
            raise tagged(Conflict('Run predates delivery archiving'), 'DELIVERY_UNAVAILABLE')
        if report['status'] != 'SUCCEEDED':
            raise Conflict('Only a successful run can retry archiving')
        from flowcraft.workflows.purpose.execution_plan import run_deliverables
        declarations = run_deliverables(spec, manifest)
        if not declarations:
            raise Conflict('Run has no declared delivery items')
        with self._db() as db:
            row = self._registered_run(db, run_id)
            if row is not None and row['state'] == 'cleaned':
                raise tagged(Conflict('Delivery snapshot was cleaned'), 'DELIVERY_CLEANED')
        for node in dict.fromkeys(item.source.node for item in declarations):
            if node in report['outputs']:
                self.capture(manifest, declarations, node, report['outputs'][node])
        return self.finalize(manifest, declarations)

    def _entries(self, db, run_id):
        return {(row['node'], row['output']): row for row in db.execute(
            'SELECT * FROM delivery_outputs WHERE run_id=? AND selected=1', (run_id,))}

    def _check_files(self, db, entries):
        for entry in entries.values():
            if entry['file_backed']:
                file, path = self._file_for(db, entry)
                self._registered_info(file, path)

    @staticmethod
    def _public_file(value):
        return {'name': Path(value['path']).name,
                **{key: value[key] for key in ('size', 'sha256', 'format', 'preview') if key in value}}

    def _view(self, db, run):
        run_id, workflow_id, state = run['run_id'], run['workflow_id'], run['state']
        current = self._latest(db, workflow_id) if workflow_id else None
        items = json.loads(run['declarations'])
        entries = self._entries(db, run_id)
        if state == 'pending':
            try:
                report = self._report(self._manifest(run_id))
            except (*_FILE_ERRORS, KeyError, ValueError, TypeError):
                pass
            else:
                if report.get('status') == 'SUCCEEDED':
                    state = 'failed'  # Success persisted before archive commit or restart.
        elif state == 'available':
            try:
                self._check_files(db, entries)
            except _FILE_ERRORS:
                state = 'unavailable'
        for item in items:
            ref = item['source']
            entry = entries.get((ref['node'], ref['output']))
            if entry is not None:
                value = json.loads(entry['value'])
                if entry['file_backed']:
                    item['file'] = self._public_file(value)
                elif state == 'available':
                    item['value'] = value
        return {'run_id': run_id, 'workflow_id': workflow_id, 'state': state, 'pinned': bool(run['pinned']),
                'is_latest': current is not None and current['run_id'] == run_id,
                'can_retry': state == 'failed', 'items': items}

    def snapshot(self, run_id):
        run_id = _uuid(run_id)
        manifest = self._manifest(run_id)
        with self._db() as db:
            run = self._registered_run(db, run_id)
            if run is not None:
                return self._view(db, run)
        state = 'none'
        report = self._report(manifest)
        manifest, spec = self._delivery_plan(manifest, report)
        definitions = spec.deliverables
        if definitions:
            state = 'unavailable'
            if manifest.get('delivery_archive'):
                state = 'failed' if report['status'] == 'SUCCEEDED' else 'pending'
        return {'run_id': run_id, 'workflow_id': manifest.get('workflow_id'), 'state': state,
                'pinned': False, 'is_latest': False, 'can_retry': state == 'failed', 'items': []}

    def history(self, workflow_id):
        workflow_id = _uuid(workflow_id)
        with self._db() as db:
            latest = self._latest(db, workflow_id)
            rows = db.execute('''WITH recent AS (
                                    SELECT run_id FROM delivery_runs WHERE project=? AND workflow_id=?
                                    ORDER BY finished_utc DESC, success_order DESC LIMIT ?
                                 )
                                 SELECT * FROM delivery_runs WHERE project=? AND workflow_id=?
                                     AND (pinned=1 OR run_id IN (SELECT run_id FROM recent))
                                 ORDER BY finished_utc DESC, success_order DESC''',
                              (self.project, workflow_id, _HISTORY_LIMIT, self.project, workflow_id)).fetchall()
            return {'workflow_id': workflow_id, 'latest': self._view(db, latest) if latest else None,
                    'history': [self._view(db, row) for row in rows]}

    def pin(self, run_id, pinned):
        run_id = _uuid(run_id)
        self._manifest(run_id)
        with self._db(write=True) as db:
            run = self._registered_run(db, run_id)
            if run is None:
                raise tagged(Conflict('Run has no delivery snapshot'), 'DELIVERY_UNAVAILABLE')
            if run['state'] == 'cleaned':
                raise tagged(Conflict('Delivery snapshot was cleaned'), 'DELIVERY_CLEANED')
            if pinned and self._view(db, run)['state'] != 'available':
                raise tagged(Conflict('Delivery snapshot is unavailable'), 'DELIVERY_UNAVAILABLE')
            db.execute('UPDATE delivery_runs SET pinned=? WHERE run_id=?', (pinned, run_id))
            return self._view(db, self._registered_run(db, run_id))

    def _selected_entry(self, db, run_id, node, output, expected_kind=None):
        run = self._registered_run(db, run_id)
        if run is None:
            raise FileNotFoundError('Run has no delivery snapshot in this project')
        if run['state'] == 'cleaned':
            raise tagged(Conflict('Delivery snapshot was cleaned'), 'DELIVERY_CLEANED')
        if run['state'] != 'available':
            raise tagged(Conflict('Delivery snapshot is unavailable'), 'DELIVERY_UNAVAILABLE')
        entries = self._entries(db, run_id)
        entry = entries.get((node, output))
        if entry is None:
            raise FileNotFoundError('Named result is absent from this snapshot')
        if expected_kind is not None and entry['kind'] != expected_kind:
            raise Conflict('Archived output must match the declared input type')
        try:
            self._check_files(db, entries)
        except _FILE_ERRORS:
            raise tagged(Conflict('Delivery snapshot is unavailable'), 'DELIVERY_UNAVAILABLE') from None
        return entry

    def _archive_bytes(self, db, entry):
        try:
            file, path = self._file_for(db, entry)
            data, _ = self._read_registered(file, path)
        except _FILE_ERRORS:
            raise tagged(Conflict('Delivery snapshot bytes have changed'), 'DELIVERY_UNAVAILABLE') from None
        return path, data

    def _read_registered(self, file, path):
        data, info = self._verified_bytes(path, file['size'], file['sha256'])
        if _storage_key(info) != file['storage_key']:
            raise Conflict('Registered artifact has a different native file identity')
        return data, info

    def read_output(self, run_id, node, output, *, optional=False):
        run_id = _uuid(run_id)
        self._manifest(run_id)
        # The write transaction excludes cleanup while the verified bytes are
        # copied into the response. Network transfer then owns immutable bytes.
        with self._db(write=True) as db:
            if optional and (node, output) not in self._entries(db, run_id):
                return None
            entry = self._selected_entry(db, run_id, node, output)
            if not entry['file_backed']:
                raise FileNotFoundError('Named result has no downloadable file')
            _, data = self._archive_bytes(db, entry)
            file = self._public_file(json.loads(entry['value']))
            if entry['kind'] == 'image' and 'format' not in file:
                # Fixed image operations originally registered byte evidence without a media type.
                try:
                    file['format'] = image_format(data)
                except OutputFormatError:
                    pass
            return data, entry['kind'], file

    def read_temporary(self, run_id, value):
        """Verify a legacy download of an explicitly registered managed result."""
        run_id = _uuid(run_id)
        path = Path(value['path'])
        root = self._artifact_root(run_id)
        if not path.is_relative_to(root):
            return None
        relative = path.relative_to(root).as_posix()
        with self._db(write=True) as db:
            file = db.execute('''SELECT * FROM delivery_files WHERE project=? AND run_id=?
                                  AND path=? AND output_id IS NULL''', (self.project, run_id, relative)).fetchone()
            if file is None:
                return None
            if file['state'] != 'live':
                raise tagged(Conflict('Run-owned output was cleaned'), 'DELIVERY_CLEANED')
            if self._identity(value) != (file['size'], file['sha256']):
                raise tagged(Conflict('Run-owned output evidence changed'), 'DELIVERY_UNAVAILABLE')
            try:
                data, _ = self._read_registered(file, self._owned_path(run_id, relative))
            except _FILE_ERRORS:
                raise tagged(Conflict('Run-owned output is unavailable'), 'DELIVERY_UNAVAILABLE') from None
            return data

    def bind_inputs(self, manifest, refs, *, expected_kinds=None, file_required=()):
        """Reserve the exact committed entries for a newly admitted consumer run."""
        consumer_run, _, _ = self._binding(manifest)
        requested = {(_uuid(source), node, output) for source, node, output in refs}
        if not requested:
            return
        expected_kinds = expected_kinds or {}
        with self._db(write=True) as db:
            previous = {tuple(row) for row in db.execute(
                'SELECT source_run,node,output FROM delivery_inputs WHERE project=? AND consumer_run=?',
                (self.project, consumer_run))}
            if previous and previous != requested:
                raise Conflict('Archived input reservation differs from the admitted run')
            for source_run, node, output in sorted(requested):
                if source_run == consumer_run:
                    raise Conflict('A run cannot consume its own archived result')
                self._manifest(source_run)
                entry = self._selected_entry(db, source_run, node, output,
                                             expected_kinds.get((source_run, node, output)))
                if (source_run, node, output) in file_required and not entry['file_backed']:
                    raise tagged(Conflict('A file snapshot is required'), 'DELIVERY_UNAVAILABLE')
                if entry['file_backed']:
                    self._archive_bytes(db, entry)
            db.executemany('INSERT OR IGNORE INTO delivery_inputs VALUES (?,?,?,?,?)',
                           [(self.project, consumer_run, *ref) for ref in sorted(requested)])

    def referenced_output(self, consumer_run, source_run, node, output, *, expected_kind=None):
        consumer_run, source_run = _uuid(consumer_run), _uuid(source_run)
        with self._db(write=True) as db:
            reserved = db.execute('''SELECT 1 FROM delivery_inputs
                                     WHERE project=? AND consumer_run=? AND source_run=? AND node=? AND output=?''',
                                  (self.project, consumer_run, source_run, node, output)).fetchone()
            if reserved is None:
                raise Denied('Archived input was not reserved for this run')
            entry = self._selected_entry(db, source_run, node, output, expected_kind)
            value = json.loads(entry['value'])
            if entry['file_backed']:
                path, _ = self._archive_bytes(db, entry)
                value['path'] = str(path)
            return ArchivedValue(entry['kind'], bool(entry['file_backed']), value)

    def _terminal(self, db, run_id):
        try:
            manifest = self._manifest(run_id)
            report = self._report(manifest)
            status = report['status']
        except (*_FILE_ERRORS, KeyError, ValueError, TypeError):
            return False
        if status not in _TERMINAL:
            return False
        if status == 'SUCCEEDED' and report.get('delivery_archive', manifest.get('delivery_archive')):
            run = self._registered_run(db, run_id)
            # Original verified outputs may still be needed by archive retry.
            if run is None or run['state'] in {'pending', 'failed'}:
                return False
        return True

    def _obsolete(self, db, run_id):
        run = self._registered_run(db, run_id)
        if run is None or run['pinned'] or not run['workflow_id']:
            return False
        latest = self._latest(db, run['workflow_id'])
        if latest is None or latest['run_id'] == run_id or latest['state'] != 'available':
            return False
        try:
            self._check_files(db, self._entries(db, latest['run_id']))
        except _FILE_ERRORS:
            return False
        consumers = db.execute('''SELECT DISTINCT consumer_run FROM delivery_inputs
                                  WHERE project=? AND source_run=?''', (self.project, run_id))
        return all(self._terminal(db, row['consumer_run']) for row in consumers)

    def _cleanup_candidates(self, db, selected=None):
        terminal, obsolete = {}, {}
        files = db.execute('''SELECT f.*, o.selected FROM delivery_files AS f
                              LEFT JOIN delivery_outputs AS o ON o.id=f.output_id
                              WHERE f.project=? AND f.state!='removed' AND f.storage_key IS NOT NULL
                              ORDER BY f.run_id,f.path''', (self.project,))
        for file in files:
            run_id = file['run_id']
            if selected is not None and run_id not in selected:
                continue
            if run_id not in terminal:
                terminal[run_id] = self._terminal(db, run_id)
            if not terminal[run_id]:
                continue
            if file['selected'] and file['state'] != 'deleting':
                if run_id not in obsolete:
                    obsolete[run_id] = self._obsolete(db, run_id)
                if not obsolete[run_id]:
                    continue
            try:
                path = self._owned_path(run_id, file['path'])
                info = self._registered_info(file, path)
            except FileNotFoundError:
                if file['state'] != 'deleting':
                    continue
                info = None
            except _FILE_ERRORS:
                continue
            yield file, info

    @staticmethod
    def _cleanup_view(rows):
        by_run = defaultdict(lambda: {'files': 0, 'bytes': 0})
        for run_id, size in rows:
            by_run[run_id]['files'] += 1
            by_run[run_id]['bytes'] += size
        candidates = [{'run_id': run_id, **counts} for run_id, counts in by_run.items()]
        return {'files': sum(item['files'] for item in candidates),
                'bytes': sum(item['bytes'] for item in candidates), 'candidates': candidates}

    def cleanup_preview(self):
        with self._db(write=True) as db:
            rows, seen = [], set()
            for file, info in self._cleanup_candidates(db):
                seen.add(file['run_id'])
                if len(seen) > _CLEANUP_LIMIT:
                    break
                rows.append((file['run_id'], info.st_size if info else 0))
            return self._cleanup_view(rows)

    def cleanup(self, run_ids):
        """Reclaim only registered obsolete files from the confirmed run set."""
        selected = {_uuid(run_id) for run_id in run_ids}
        for run_id in selected:
            self._manifest(run_id)
        claimed = []
        with self._db(write=True) as db:
            for file, info in self._cleanup_candidates(db, selected):
                run_id, relative = file['run_id'], file['path']
                if info is not None:
                    try:
                        _, info = self._read_registered(file, self._owned_path(run_id, relative))
                    except _FILE_ERRORS:
                        continue
                db.execute("UPDATE delivery_files SET state='deleting' WHERE run_id=? AND path=?", (run_id, relative))
                if file['selected']:
                    # Withdraw the entire suite before its first file is removed.
                    db.execute("UPDATE delivery_runs SET state='cleaned' WHERE run_id=?", (run_id,))
                claimed.append((file, info))

        removed = []
        for file, info in claimed:
            run_id, relative = file['run_id'], file['path']
            with self._db(write=True) as db:
                current = db.execute("SELECT state FROM delivery_files WHERE run_id=? AND path=?", (run_id, relative)).fetchone()
                if current is None or current['state'] != 'deleting':
                    continue
                size = 0
                try:
                    path = self._owned_path(run_id, relative)
                    recent = self._registered_info(file, path)
                    if (info is None or not os.path.samestat(info, recent)
                            or info.st_mtime_ns != recent.st_mtime_ns):
                        continue
                    path.unlink()
                    size = recent.st_size
                except FileNotFoundError:
                    # The deletion intent was durable even if the last process
                    # exited after unlink and before marking the file removed.
                    pass
                except _FILE_ERRORS:
                    continue
                db.execute("UPDATE delivery_files SET state='removed' WHERE run_id=? AND path=?", (run_id, relative))
                removed.append((run_id, size))
        return self._cleanup_view(removed)


class _Pin(FrozenModel):
    pinned: StrictBool


class _Cleanup(FrozenModel):
    run_ids: tuple[uuid.UUID, ...] = Field(max_length=_CLEANUP_LIMIT)


def deliveries_router(store, session_token, problem):
    def require_session(request: Request):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '查看或管理交付快照需要当前本地操作者会话')

    router = APIRouter(prefix='/api/deliveries', dependencies=[Depends(require_session)])

    def call(operation, *args):
        try:
            return operation(*args)
        except FileNotFoundError as error:
            raise problem(404, tagged(error, 'DELIVERY_UNAVAILABLE')) from None
        except Denied as error:
            raise problem(403, error) from None
        except Conflict as error:
            status = 410 if getattr(error, 'user_failure_code', None) == 'DELIVERY_CLEANED' else 409
            raise problem(status, error) from None
        except (OSError, sqlite3.Error, TypeError, ValueError, KeyError):
            raise problem(409, tagged(Conflict('Delivery record is unreadable'), 'DELIVERY_UNAVAILABLE')) from None

    @router.get('/runs/{run_id}')
    def read_run(run_id: uuid.UUID):
        return call(store.snapshot, run_id)

    @router.get('/workflows/{workflow_id}')
    def workflow_history(workflow_id: uuid.UUID):
        return call(store.history, workflow_id)

    @router.get('/runs/{run_id}/outputs/{node}/{output}')
    def download(run_id: uuid.UUID, node: str, output: str, inline: bool = False):
        raw, kind, meta = call(store.read_output, run_id, node, output)
        media_type = _IMAGE_TYPES.get(meta.get('format')) if inline and kind == 'image' else None
        if media_type:
            return Response(raw, media_type=media_type, headers={'X-Content-Type-Options': 'nosniff'})
        filename = quote(meta['name'], safe='')
        return Response(raw, media_type='application/octet-stream', headers={
            'Content-Disposition': f"attachment; filename*=UTF-8''{filename}", 'X-Content-Type-Options': 'nosniff',
        })

    @router.post('/runs/{run_id}/pin')
    def pin(run_id: uuid.UUID, body: _Pin):
        return call(store.pin, run_id, body.pinned)

    @router.post('/runs/{run_id}/retry')
    def retry(run_id: uuid.UUID):
        return call(store.retry, run_id)

    @router.get('/cleanup')
    def preview_cleanup():
        return call(store.cleanup_preview)

    @router.post('/cleanup')
    def execute_cleanup(body: _Cleanup):
        return call(store.cleanup, body.run_ids)

    return router
