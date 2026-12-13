"""Native evidence, registered metadata inspection, and verified workspace moves."""
import json

from flowcraft.artifacts.store import describe_file, read_verified_artifact
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.execution.inspection_commands import INSPECTION_COMMANDS, inspect_bytes
from flowcraft.workflows.definition import goal_file_path
from flowcraft.workflows.file_evidence import file_evidence


def run_native_file_node(tools, node, tool, arguments):
    target = goal_file_path(tools.policy, arguments['target']) if arguments.get('target') is not None else None
    if target is not None and target.suffix.casefold() != '.json':
        raise Denied('Select a JSON output for this operation')
    if tool == 'file.move':
        from flowcraft.workflows.file_moves import move_files
        result = move_files(tools, node, arguments)
    else:
        source = tools.source(arguments)
        if source == target:
            raise Conflict('The evidence output must be separate from its source')
        reference = describe_file(tools.policy, source, bound=True)
        reference['sha256'] = arguments['expected_sha256']
        raw = read_verified_artifact(tools.policy, reference)
        if command := INSPECTION_COMMANDS.get(tool):
            if source.suffix.casefold() not in command.suffixes:
                raise Denied('Unsupported source format for this command')
            result = inspect_bytes(command, raw, tools.control.directory, tools.control.check)
            result['source_sha256'] = reference['sha256']
            if tools.event:
                tools.event('checked_file_command', command=tool, version=command.version)
        else:
            result = file_evidence(tools, tool, source, reference, raw, arguments)
    tools.control.check()
    generated = tools.prepared_bytes(node, json.dumps(result, ensure_ascii=False, allow_nan=False).encode('utf-8'), '.json')
    if target is None:
        return generated
    return tools.publish(node, tool, generated['path'], target, arguments, generated_hash=generated['sha256'])
