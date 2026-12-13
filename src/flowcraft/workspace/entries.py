"""Operator-initiated rename and recoverable deletion in a fixed workspace."""
from __future__ import annotations

import os
from pathlib import Path, PureWindowsPath
import secrets
import stat
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import Field

from flowcraft.execution.file_policy import WORKSPACE_TRASH, Conflict, Denied, FilePolicy
from flowcraft.execution.failures import tagged
from flowcraft.models.schema import FrozenModel
from flowcraft.workspace.paths import path_metadata, workspace_metadata_path, workspace_path_parts
from flowcraft.workspace.atomic_rename import rename_without_replacing as _rename_without_replacing


class WorkspaceEntry(FrozenModel):
    path: str = Field(max_length=4096)


class WorkspaceRename(WorkspaceEntry):
    name: str = Field(min_length=1, max_length=255)


def _windows_name(name: str) -> bool:
    return (bool(name.strip()) and len(name.encode('utf-16-le', errors='surrogatepass')) <= 510
            and not any(char in name for char in '<>:"/\\|?*') and not PureWindowsPath(name).is_reserved())


def _is_mount(path: Path) -> bool:
    # Windows volume mount points are already rejected by path_metadata().
    return os.name != 'nt' and path.is_mount()


def _entry(policy: FilePolicy, relative: str):
    parts = workspace_path_parts(relative)
    if not parts or not all(_windows_name(part) for part in parts):
        raise Denied('Expected a visible Windows file or directory below the workspace root')
    try:
        path, info = workspace_metadata_path(policy, parts, reject_reparse=True)
    except FileNotFoundError as error:
        if not policy.root.is_dir():
            raise tagged(error, 'WORKSPACE_UNAVAILABLE') from None
        raise tagged(error, 'WORKSPACE_ENTRY_MISSING', field='path') from None
    if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode)) or _is_mount(path):
        raise Denied('Only ordinary workspace files and folders can be moved')
    return path, info


def _check_tree(path: Path, info, guard) -> None:
    if not stat.S_ISDIR(info.st_mode):
        guard(path, info)
        return
    pending = [path]
    while pending:
        for child in pending.pop().iterdir():
            child_info = path_metadata(child, reject_reparse=True)
            if child_info.st_dev != info.st_dev or not _windows_name(child.name):
                raise Denied('Folder contains entries outside the move policy')
            if stat.S_ISDIR(child_info.st_mode) and not _is_mount(child):
                pending.append(child)
            elif not stat.S_ISREG(child_info.st_mode):
                raise Denied('Folder contains entries outside the move policy')
            else:
                guard(child, child_info)


def _rename(policy: FilePolicy, relative: str, name: str, *, guard) -> dict:
    if not _windows_name(name):
        raise tagged(ValueError('Expected a single valid Windows filename'), 'INVALID_REQUEST', field='name')
    workspace_path_parts(name)
    source, info = _entry(policy, relative)
    # Get the actual spelling even when a Windows client used different casing.
    source = source.resolve(strict=True)
    destination = source.with_name(name)
    original = source.relative_to(policy.root).as_posix()
    if source.name == name:
        return {'path': original, 'new_path': original}
    _check_tree(source, info, guard)
    try:
        destination_info = destination.lstat()
    except FileNotFoundError:
        pass
    else:
        case_only = (os.name == 'nt' and os.path.samestat(info, destination_info)
                     and source.name.casefold() == name.casefold()
                     and destination.resolve(strict=True).name == source.name)
        if not case_only:
            raise tagged(Conflict('A workspace entry already exists'), 'WORKSPACE_ENTRY_EXISTS', field='name')

    current, current_info = _entry(policy, original)
    if not os.path.samestat(info, current_info):
        raise Conflict('Workspace entry changed before rename')
    try:
        _rename_without_replacing(current, destination)
    except FileExistsError as error:
        raise tagged(error, 'WORKSPACE_ENTRY_EXISTS', field='name') from None
    return {'path': original, 'new_path': destination.relative_to(policy.root).as_posix()}


def _trash_directory(path: Path, volume: int):
    info = path_metadata(path, visible=False, reject_reparse=True)
    if (not stat.S_ISDIR(info.st_mode) or info.st_dev != volume or _is_mount(path)
            or path.resolve(strict=True) != path):
        raise Denied('Workspace recovery directory was redirected or is not a plain directory')
    return info


def _delete(policy: FilePolicy, relative: str, *, guard) -> dict:
    source, info = _entry(policy, relative)
    source = source.resolve(strict=True)
    _check_tree(source, info, guard)
    original = source.relative_to(policy.root).as_posix()
    trash = policy.root / WORKSPACE_TRASH
    try:
        trash.mkdir(exist_ok=True)
        trash_info = _trash_directory(trash, info.st_dev)
        slot = trash / uuid.uuid4().hex
        slot.mkdir()
        slot_info = _trash_directory(slot, info.st_dev)
    except (OSError, Denied) as error:
        raise tagged(Conflict('Workspace recovery directory is unavailable'), 'WORKSPACE_TRASH_UNAVAILABLE') from error

    destination = slot / source.name
    try:
        current, current_info = _entry(policy, original)
        if not os.path.samestat(info, current_info):
            raise Conflict('Workspace entry changed before deletion')
        if (not os.path.samestat(trash_info, _trash_directory(trash, info.st_dev))
                or not os.path.samestat(slot_info, _trash_directory(slot, info.st_dev))):
            raise tagged(Conflict('Workspace recovery directory changed'), 'WORKSPACE_TRASH_UNAVAILABLE')
        try:
            _rename_without_replacing(current, destination)
        except FileExistsError as error:
            raise tagged(Conflict('Workspace recovery destination already exists'), 'WORKSPACE_TRASH_UNAVAILABLE') from error
    except (Conflict, Denied, OSError):
        try:
            if (os.path.samestat(trash_info, _trash_directory(trash, info.st_dev))
                    and os.path.samestat(slot_info, _trash_directory(slot, info.st_dev))):
                slot.rmdir()
        except (OSError, Denied):
            pass  # A slot with unexpected contents or identity must be preserved.
        raise
    return {'path': original, 'new_path': None, 'recovery_path': destination.relative_to(policy.root).as_posix()}


def workspace_entry_router(policy: FilePolicy, session_token: str, problem, write_lock,
                           *, guard=lambda path, info: None) -> APIRouter:
    def require_session(request: Request):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '更改工作空间条目需要当前本地操作者会话')

    router = APIRouter(prefix='/api/workspace/entries', dependencies=[Depends(require_session)])

    def mutate(operation, *args):
        try:
            with write_lock():
                return operation(policy, *args, guard=guard)
        except Denied as error:
            raise problem(403, tagged(error, 'ACCESS_DENIED')) from None
        except Conflict as error:
            raise problem(409, error) from None
        except ValueError as error:
            raise problem(422, error) from None

    @router.post('/rename')
    def rename_entry(body: WorkspaceRename):
        return mutate(_rename, body.path, body.name)

    @router.post('/delete')
    def delete_entry(body: WorkspaceEntry):
        return mutate(_delete, body.path)

    return router
