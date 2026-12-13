"""Read a project table schema for the workflow editor."""
from hashlib import sha256
from lzma import LZMAError
import os
import stat
from zlib import error as ZlibError

from pydantic import Field, StrictStr

from flowcraft.artifacts.data_transform import DATA_SOURCE_SUFFIXES, read_data_table
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy
from flowcraft.models.schema import FrozenModel
from flowcraft.workspace.paths import workspace_metadata_path, workspace_path_parts
from flowcraft.artifacts.json_tables import verified_record_group_columns


class WorkspaceTableRequest(FrozenModel):
    path: StrictStr = Field(min_length=1, max_length=4096)
    sha256: StrictStr | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class WorkspaceTableColumns(FrozenModel):
    columns: tuple[str, ...]


def _file_version(info: os.stat_result):
    return info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode), info.st_size, info.st_mtime_ns


def read_workspace_table_columns(policy: FilePolicy, selection: WorkspaceTableRequest) -> WorkspaceTableColumns:
    parts = workspace_path_parts(selection.path)
    path, info = workspace_metadata_path(policy, parts, reject_reparse=True)
    suffix = path.suffix.casefold()
    if not stat.S_ISREG(info.st_mode) or suffix not in DATA_SOURCE_SUFFIXES:
        raise tagged(Denied('Select one supported table file'), 'DATA_INPUT_INVALID', field='path')
    if info.st_size > policy.max_bytes:
        raise tagged(Denied('Workspace table exceeds the byte limit'), 'INPUT_TOO_LARGE', field='path')

    version = _file_version(info)
    with path.open('rb') as stream:
        if _file_version(os.fstat(stream.fileno())) != version:
            raise Conflict('Workspace table changed before reading')
        raw = stream.read(info.st_size + 1)
    _, current = workspace_metadata_path(policy, parts, reject_reparse=True)
    if (_file_version(current) != version or len(raw) != info.st_size
            or (selection.sha256 is not None and sha256(raw).hexdigest() != selection.sha256)):
        raise Conflict('Workspace table changed before inspection finished')

    try:
        columns = read_data_table(suffix, raw, mapping=None).columns
    except (Denied, LZMAError, ZlibError):
        columns = verified_record_group_columns(raw, max_bytes=policy.max_bytes) if suffix == '.json' else None
        if columns is None:
            raise tagged(Denied('The input is not a readable table'), 'DATA_INPUT_INVALID', field='path') from None
    return WorkspaceTableColumns(columns=columns)
