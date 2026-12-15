"""List or find visible entries below a fixed workspace root.

The root is never supplied by the browser. This helper does not open document
bodies, follow aliases, change FilePolicy, or expose run-control/credential
entries. Returned paths are canonical, workspace-relative POSIX strings.
"""
from __future__ import annotations

import heapq
from fnmatch import fnmatchcase
from pathlib import Path
import stat

from flowcraft.execution.file_policy import Conflict, Denied, FilePolicy
from flowcraft.execution.failures import tagged
from flowcraft.workspace.paths import WORKFLOW_SUFFIXES, _private_name, workspace_metadata_path, workspace_path_parts


LIMIT = 200


def _visible_entries(policy, directory, parts, *, check=None):
    for index, child in enumerate(directory.iterdir()):
        if check is not None and index % 64 == 0:
            check()
        if _private_name(child.name):
            continue
        child_parts = (*parts, child.name)
        try:
            _, info = workspace_metadata_path(policy, child_parts)
        except (Denied, OSError):
            # A missing/inaccessible/unsafe child is omitted. Failures opening
            # the requested directory itself are still surfaced to the caller.
            continue
        if stat.S_ISDIR(info.st_mode):
            kind, size = "directory", None
        elif stat.S_ISREG(info.st_mode):
            kind, size = "file", int(info.st_size)
        else:
            continue
        yield {"name": child.name, "path": "/".join(child_parts), "kind": kind, "size": size}


def _entry_key(row):
    return row["kind"] != "directory", row["name"].casefold(), row["name"]


def list_workspace(policy: FilePolicy, relative: str = "", *, name="", suffix="", kind="all", after="",
                   workflows_only: bool = False, check=None, limit=LIMIT, include=None) -> dict:
    """Page one directory in a stable order using only visible entry metadata."""
    parts = workspace_path_parts(relative)
    directory, info = workspace_metadata_path(policy, parts)
    if not stat.S_ISDIR(info.st_mode):
        raise NotADirectoryError("Workspace path is not a directory")
    cursor = None
    if after:
        cursor_kind, _, cursor_name = after.partition(":")
        if cursor_kind not in {"directory", "file"} or _private_name(cursor_name):
            raise tagged(ValueError("Invalid workspace page cursor"), "INVALID_REQUEST")
        cursor = _entry_key({"kind": cursor_kind, "name": cursor_name})
    name, suffix = name.casefold(), suffix.casefold().lstrip(".")
    entries = heapq.nsmallest(limit + 1, (
        row for row in _visible_entries(policy, directory, parts, check=check)
        if (kind == "all" or row["kind"] == kind) and name in row["name"].casefold()
        and (not workflows_only or row["kind"] == "directory" or row["name"].casefold().endswith(WORKFLOW_SUFFIXES))
        and (not suffix or (row["kind"] == "file" and row["name"].casefold().endswith("." + suffix)))
        and (include is None or include(row["path"]))
        and (cursor is None or _entry_key(row) > cursor)
    ), key=_entry_key)
    result = {"path": "/".join(parts), "parent": "/".join(parts[:-1]) if parts else None,
              "entries": entries[:limit], "truncated": len(entries) > limit, "limit": limit}
    if result["truncated"]:
        last = result["entries"][-1]
        result["next_cursor"] = last["kind"] + ":" + last["name"]
    return result


def file_query_parts(directory: str, pattern: str) -> tuple[str, ...]:
    if (not 1 <= len(pattern) <= 255 or not pattern.strip() or pattern in {".", ".."}
            or any(char in pattern for char in ":/\\") or not pattern.isprintable()):
        raise tagged(ValueError("File pattern must be a single filename or glob"), "INVALID_REQUEST")
    return workspace_path_parts(directory)


def matching_workspace_files(policy: FilePolicy, directory: str, pattern: str, *, check):
    """Yield canonical workspace-relative paths below a selected directory."""
    pending = [file_query_parts(directory, pattern)]
    pattern = pattern.casefold()
    while pending:
        check()
        parts = pending.pop()
        folder, info = workspace_metadata_path(policy, parts)
        if not stat.S_ISDIR(info.st_mode):
            raise NotADirectoryError("File search requires a directory")
        for row in _visible_entries(policy, folder, parts, check=check):
            if row["kind"] == "directory":
                pending.append((*parts, row["name"]))
            elif fnmatchcase(row["name"].casefold(), pattern):
                yield (*parts, row["name"])


def find_workspace_file(policy: FilePolicy, directory: str, pattern: str, *, check) -> Path:
    """Resolve one visible file under an authorized directory, never guess between matches."""
    matches = matching_workspace_files(policy, directory, pattern, check=check)
    found = next(matches, None)
    if next(matches, None) is not None:
        raise tagged(Conflict("Multiple files match; narrow the query"), "FILE_MATCH_AMBIGUOUS")
    if found is None:
        raise tagged(FileNotFoundError("No work directory file matches the query"), "FILE_MATCH_MISSING")
    check()
    path, info = workspace_metadata_path(policy, found)
    if not stat.S_ISREG(info.st_mode):
        raise Conflict("The matched file changed")
    return path
