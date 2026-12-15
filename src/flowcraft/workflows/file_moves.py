"""Preview and execute fingerprint-bound, no-overwrite renames in the workspace."""
from collections import Counter
import os
from typing import Annotated

from pydantic import Field, RootModel, StrictStr, ValidationError

from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked, fingerprint
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.definition import goal_file_path
from flowcraft.workspace.atomic_rename import rename_without_replacing
from flowcraft.workspace.paths import WORKFLOW_SUFFIXES, path_metadata, workspace_path_parts


class Transfer(FrozenModel):
    source: StrictStr
    destination: StrictStr
    sha256: Annotated[StrictStr, Field(pattern=r'^[a-f0-9]{64}$')]


class Transfers(RootModel):
    root: Annotated[list[Transfer], Field(min_length=1, max_length=64)]


def _rel(value):
    parts = workspace_path_parts(value)
    if not parts or '/'.join(parts) != value or any(any(c in part for c in '<>"|?*') for part in parts):
        raise Denied('A move requires canonical visible project-relative filenames')
    if value.casefold().endswith(WORKFLOW_SUFFIXES):
        raise Denied('Use the workspace workflow editor to rename a workflow definition')
    return value


def move_files(tools, node, arguments):
    try:
        batch = Transfers.model_validate_json(arguments['transfers']).root
    except ValidationError as error:
        raise Denied('Expected a list of source, destination and sha256 entries') from error
    sources = Counter(_rel(item.source).casefold() for item in batch)
    destinations = Counter(_rel(item.destination).casefold() for item in batch)
    if arguments.get('target') and arguments['target'].casefold() in sources.keys() | destinations.keys():
        raise Conflict('The move receipt must be separate from the batch resources')
    entries, validated = [], []
    for index, item in enumerate(batch):
        tools.control.check()
        key = f'{node}/move/{index}'
        source = goal_file_path(tools.policy, item.source)
        dest = goal_file_path(tools.policy, item.destination)
        saved = tools.ledger.get_proposal(tools.run_id, key)
        row = {**item.model_dump(), 'state': 'ready'}
        if saved is not None:
            if saved.source != str(source) or saved.target != str(dest) or saved.source_hash != item.sha256:
                raise Conflict('Saved move differs from the frozen batch')
            state = tools.ledger.state(saved)['state']
            if state in {'IN_FLIGHT','UNKNOWN'}:
                raise ReplayBlocked('A previous rename must be reconciled')
            if state == 'VERIFIED':
                if source.exists() or fingerprint(dest) != item.sha256:
                    raise Conflict('A verified move no longer matches its result')
                row['state'] = 'moved'
        if row['state'] == 'ready':
            if sources[item.source.casefold()] > 1 or destinations[item.destination.casefold()] > 1:
                row['state'] = 'duplicate'
            elif item.destination.casefold() in sources or item.source.casefold() in destinations:
                row['state'] = 'overlapping_paths'
            elif not source.is_file() or source.stat().st_size > tools.policy.max_bytes or fingerprint(source) != item.sha256:
                row['state'] = 'source_changed'
            elif dest.exists():
                row['state'] = 'destination_exists'
            elif source.stat().st_dev != dest.parent.stat().st_dev:
                row['state'] = 'different_volume'
        entries.append(row)
        validated.append((key, source, dest, item))
    if arguments['mode'] == 'apply':
        if any(row['state'] not in ('ready', 'moved') for row in entries):
            raise Conflict('Move batch has a collision or a changed source; inspect the preview before applying')
        for row, (key, source, dest, item) in zip(entries, validated):
            if row['state'] == 'moved':
                continue
            tools.control.action(key)
            proposal = tools.policy.prepare(tools.run_id, key, source, dest, capability='file.move')
            if proposal.target_hash != 'missing' or proposal.source_hash != item.sha256:
                raise Conflict('Move inputs changed after preparation')
            tools.ledger.prepare(proposal)
            tools.control.register_publication(proposal)
            decision = tools.ledger.latest_decision(proposal)
            if decision and not decision['allowed']:
                raise Denied('Operator rejected this move')
            tools.control.check()
            if goal_file_path(tools.policy, item.source) != source or goal_file_path(tools.policy, item.destination) != dest:
                raise Conflict('A move endpoint changed before dispatch')
            tools.policy.validate(proposal)
            before = path_metadata(source, reject_reparse=True)
            tools.ledger.claim(proposal, 'workspace_rename', decision['id'] if decision else None)
            try:
                rename_without_replacing(source, dest)
                if (source.exists() or not os.path.samestat(before, path_metadata(dest, reject_reparse=True))
                        or fingerprint(dest) != item.sha256):
                    raise Conflict('The renamed file could not be verified')
                tools.ledger.finish(proposal, 'VERIFIED', {'backend':'workspace_rename','sha256':item.sha256})
            except Exception as error:
                tools.ledger.finish(proposal, 'UNKNOWN', {'backend':'workspace_rename'})
                raise ReplayBlocked('Move effect needs reconciliation') from error
            row['state'] = 'moved'
            if tools.event:
                tools.event('workspace_file_moved', item=key,
                            source=item.source, destination=item.destination)
    return {'kind':'workspace_moves', 'mode':arguments['mode'], 'entries':entries}
