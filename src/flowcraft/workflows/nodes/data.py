"""Run bounded tabular operations using the workflow file and publication rules."""
from hashlib import sha256

from flowcraft.artifacts.data_transform import DATA_EXPORT_CSV, DATA_EXPORT_XLSX, DATA_TOOLS, export_csv, read_data_table, transform_table
from flowcraft.artifacts.value_workbook import value_workbook
from flowcraft.execution.failures import tagged
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows.definition import goal_file_path


def run_data_node(tools, node, tool, arguments, *, verified_source=None):
    source = verified_source if verified_source is not None else tools.source(arguments)
    output_suffix = DATA_TOOLS[tool]
    target = arguments['target']
    if target is not None:
        target = goal_file_path(tools.policy, target) if tool == DATA_EXPORT_XLSX else tools.policy.scoped(target)
        if target == source or target.suffix.casefold() != output_suffix:
            raise tagged(Denied('Data transformation needs a separate output of the declared format'),
                         'INPUT_FORMAT', field='target')
    with source.open('rb') as stream:
        raw = stream.read(tools.policy.max_bytes + 1)
    if len(raw) > tools.policy.max_bytes:
        raise tagged(Denied('Table exceeds the workspace file bound'), 'INPUT_TOO_LARGE', field='source')
    if sha256(raw).hexdigest() != arguments['expected_sha256']:
        raise tagged(Conflict('Table changed while it was read'), 'RESOURCE_CHANGED', field='source')
    options = {'mapping': arguments.get('record_mapping'), 'max_bytes': tools.policy.max_bytes,
               'check': tools.control.check}
    suffix = source.suffix.casefold()
    if tool == DATA_EXPORT_XLSX:
        table = read_data_table(suffix, raw, options['mapping'], require_cached_values=True,
                                record_group_max_bytes=tools.policy.max_bytes)
        content = value_workbook(table, max_bytes=tools.policy.max_bytes, check=tools.control.check)
    elif tool == DATA_EXPORT_CSV:
        content = export_csv(suffix, raw, allow_record_groups=True, **options)
    else:
        content = transform_table(suffix, raw, rules=arguments.get('rules', '{}'), allow_record_groups=True, **options)
    tools.control.check()
    generated = tools.prepared_bytes(node, content, output_suffix)
    if target is None:
        return generated
    def verify_target():
        if tool == DATA_EXPORT_XLSX and goal_file_path(tools.policy, arguments['target']) != target:
            raise Conflict('Workbook destination changed before publication')

    return tools.publish(node, tool, generated['path'], target, arguments,
                         generated_hash=generated['sha256'], verify=verify_target)
