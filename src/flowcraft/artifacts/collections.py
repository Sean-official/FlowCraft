"""Find reviewed project files and pack a fingerprinted collection."""
from hashlib import sha256
from heapq import nsmallest
from io import BytesIO
from typing import Annotated, Literal
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from pydantic import Field, StrictInt, StrictStr, ValidationError

from flowcraft.artifacts.store import describe_file
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.execution.failures import tagged
from flowcraft.models.schema import FrozenModel
from flowcraft.workspace.listing import matching_workspace_files
from flowcraft.workspace.paths import workspace_file_path, workspace_path_parts


class CollectionFile(FrozenModel):
    path: Annotated[StrictStr, Field(min_length=1, max_length=4096)]
    sha256: Annotated[StrictStr, Field(pattern=r'^[0-9a-f]{64}$')]
    size: Annotated[StrictInt, Field(ge=0)]


class FileCollection(FrozenModel):
    kind: Literal['workspace_files'] = 'workspace_files'
    root: Annotated[StrictStr, Field(max_length=4096)]
    matched: Annotated[StrictInt, Field(ge=0)]
    files: tuple[CollectionFile, ...] = Field(max_length=128)
    unavailable: tuple[StrictStr, ...] = Field(max_length=128)


def collect_files(policy, directory, pattern, limit, *, check):
    root = '/'.join(workspace_path_parts(directory))
    count = 0

    def matches():
        nonlocal count
        for parts in matching_workspace_files(policy, root, pattern, check=check):
            count += 1
            yield '/'.join(parts)

    selected = nsmallest(int(limit), matches(), key=lambda path: (path.casefold(), path))
    collected, unavailable = [], []
    for path in selected:
        check()
        try:
            verified = describe_file(policy, workspace_file_path(policy, workspace_path_parts(path)), bound=True)
        except (OSError, Denied, Conflict):
            unavailable.append(path)
            continue
        collected.append(CollectionFile(path=path, sha256=verified['sha256'], size=verified['size']))
    return FileCollection(root=root, matched=count, files=tuple(collected), unavailable=tuple(unavailable))


def collection_members(policy, raw, *, allow_partial, check):
    try:
        group = FileCollection.model_validate_json(raw)
    except ValidationError as error:
        raise tagged(Denied('This input is not a file collection'), 'FILE_COLLECTION_INVALID', field='source') from error
    if group.matched < len(group.files) + len(group.unavailable):
        raise tagged(Denied('File collection counts are inconsistent'), 'FILE_COLLECTION_INVALID', field='source')
    if group.matched != len(group.files) and not allow_partial:
        raise tagged(Denied('Some files are missing or were not collected'), 'FILE_COLLECTION_PARTIAL', field='source')
    root = workspace_path_parts(group.root)
    if sum(item.size for item in group.files) > policy.max_bytes:
        raise tagged(Denied('The archive exceeds the input limit'), 'INPUT_TOO_LARGE', field='source')
    seen = set()
    for item in group.files:
        check()
        parts = workspace_path_parts(item.path)
        name = '/'.join(parts[len(root):])
        if parts[:len(root)] != root or not name or name.casefold() in seen:
            raise tagged(Denied('Archive member is outside the collection or duplicated'), 'FILE_COLLECTION_INVALID', field='source')
        seen.add(name.casefold())
        path = workspace_file_path(policy, parts)
        with path.open('rb') as stream:
            content = stream.read(item.size + 1)
        if len(content) != item.size or sha256(content).hexdigest() != item.sha256:
            raise tagged(Conflict('A collected source changed'), 'RESOURCE_CHANGED', field='source')
        yield name, content, item.sha256


def pack_files(policy, raw, *, allow_partial, check):
    encoded = BytesIO()
    members = {}
    with ZipFile(encoded, 'w', compression=ZIP_DEFLATED) as archive:
        for name, content, digest in collection_members(policy, raw, allow_partial=allow_partial, check=check):
            archive.writestr(ZipInfo(name), content, compress_type=ZIP_DEFLATED)
            members[name] = digest
    with ZipFile(encoded) as archive:
        if archive.namelist() != list(members):
            raise Conflict('Archive members differ from the admitted collection')
        for name, digest in members.items():
            check()
            if sha256(archive.read(name)).hexdigest() != digest:
                raise Conflict('Archive member did not pass readback')
    return encoded.getvalue()
