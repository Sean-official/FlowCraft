"""Bound archive inspection and single-member extraction to the usual publication ledger."""
from hashlib import sha256
import json
from pathlib import Path
import re

from flowcraft.artifacts.zip_members import bounded_archive, extract_member, member_manifest
from flowcraft.execution.file_policy import Conflict
from flowcraft.execution.file_tools import inspect_archive
from flowcraft.workflows.definition import goal_file_path


def run_archive_node(tools, node, tool, arguments):
    source = tools.source(arguments)
    declared = arguments['target']
    target = None if declared is None else (
        tools.policy.scoped(declared) if tool == 'archive.inspect' else goal_file_path(tools.policy, declared))
    if target == source:
        raise Conflict('An archive output must be separate from its source')
    with source.open('rb') as stream:
        raw = stream.read(tools.policy.max_bytes + 1)
    if len(raw) > tools.policy.max_bytes or sha256(raw).hexdigest() != arguments['expected_sha256']:
        raise Conflict('The archive changed before reading')
    options = {'limit': tools.policy.max_bytes, 'check': tools.control.check}
    suffix = '.json'
    if tool == 'archive.inspect':
        result = inspect_archive(raw, tools.control.directory, **options)
        if tools.event:
            tools.event('checked_file_command', command='python_zipfile_test', members=len(result['members']))
        content = json.dumps(result, ensure_ascii=False).encode('utf-8')
    else:
        with bounded_archive(raw, tools.policy.max_bytes) as archive:
            if tool == 'archive.extract':
                content = extract_member(archive, arguments['member'], tools.control.check)
                extension = Path(arguments['member']).suffix.casefold()
                suffix = extension if re.fullmatch(r'\.[a-z0-9]{1,12}', extension) else '.bin'
            else:
                result = member_manifest(archive, tools.control.check)
                content = json.dumps(result, ensure_ascii=False).encode('utf-8')
    tools.control.check()
    generated = tools.prepared_bytes(node, content, suffix)
    if generated['sha256'] != sha256(content).hexdigest():
        raise Conflict('Staged bytes differ from the verified archive result')
    if target is None:
        return generated

    def verify_target():
        if tool != 'archive.inspect' and goal_file_path(tools.policy, declared) != target:
            raise Conflict('Archive output destination changed before publication')

    return tools.publish(node, tool, generated['path'], target, arguments,
                         generated_hash=generated['sha256'], verify=verify_target)
