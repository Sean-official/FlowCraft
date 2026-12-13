"""Project existing validation failures onto positions in the saved purpose graph."""

from flowcraft.workflows.definition import BACKGROUND_ARTIFACT
from flowcraft.workflows.purpose.definition import (
    ComputerNodeSpec, ContentNodeSpec, PurposeNodeSpec, PurposeWorkflowInvalid, authored_input_types,
)
from flowcraft.workflows.purpose.execution_plan import authored_step_location


_MESSAGES = {
    'PURPOSE_UNEXPANDED': '这张目的卡还没有可执行步骤。',
    'PURPOSE_REVIEW_REQUIRED': '目的或端口已改变，请确认现有步骤或重新规划。',
    'PURPOSE_INCOMPLETE': '请补齐目的卡的预期结果和完成条件。',
    'COMPUTER_UNAVAILABLE': '此步骤的后台应用尚未登记或当前不可用。',
    'INPUT_MISSING': '此处还缺少必填配置。',
    'INPUT': '此处的输入值不符合要求，请检查来源或填写内容。',
    'OUTPUT_MISSING': '请为此输出选择一个内部步骤的结果。',
    'EVIDENCE_MISSING': '请为此完成条件选择一个可核对的步骤结果。',
}


def _has_input(node, name):
    if isinstance(node, (PurposeNodeSpec, ContentNodeSpec)):
        return name in node.inputs
    tool = BACKGROUND_ARTIFACT if isinstance(node, ComputerNodeSpec) else node.tool
    return name in authored_input_types(tool)


def _row(sequence, index):
    return sequence[index] if type(index) is int and 0 <= index < len(sequence) else None


def project_purpose_failure(failure, error, workflow=None, compiled=None):
    if isinstance(error, PurposeWorkflowInvalid):
        failure['purpose_code'] = error.code
        failure['message'] = (str(error) if error.code == 'PARAMETER_COMBINATION'
                              else _MESSAGES.get(error.code, failure['message']))
        location = error.location
    else:
        location = getattr(error, 'authored_location', ())
        execution_node = failure.get('node_id')
        if compiled and (origin := compiled.trace['steps'].get(execution_node)):
            failure['execution_node_id'] = execution_node
            location = authored_step_location(workflow, origin, getattr(error, 'user_failure_field', None))
    if not location:
        return
    failure['location'] = list(location)
    if location[0] == 'deliverables':
        failure.pop('node_id', None)
        if len(location) >= 3 and location[2] == 'source':
            failure['message'] = '所选的节点输出已不可用，请重新选择交付来源。'
        elif len(location) >= 3 and location[2] == 'name':
            failure['message'] = '请为这项交付物使用不同的名称。'
        return
    if workflow is None:
        return

    graph = workflow
    owner = node = None
    tail = location
    if len(tail) >= 2 and tail[0] == 'nodes':
        node = _row(workflow.nodes, tail[1])
        tail = tail[2:]
        if isinstance(node, PurposeNodeSpec) and node.subflow and tail[:1] == ('subflow',):
            graph, owner = node.subflow, node
            tail = tail[1:]
            node = None
            if len(tail) >= 2 and tail[0] == 'nodes':
                node = _row(graph.nodes, tail[1])
                tail = tail[2:]

    input_id = None
    if len(tail) >= 2 and tail[0] == 'inputs':
        input_id = tail[1]
    elif len(tail) >= 2 and tail[0] == 'bindings':
        binding = _row(graph.bindings, tail[1])
        if binding is not None:
            node = next((candidate for candidate in graph.nodes if candidate.id == binding.target.node), None)
            input_id = binding.target.input

    if target := owner or node:
        failure['node_id'] = target.id
    if owner and node:
        failure['step_id'] = node.id
    if input_id and node and _has_input(node, input_id):
        failure['input_id'] = input_id
    if isinstance(node, ContentNodeSpec) and failure.get('purpose_code') == 'INPUT_MISSING':
        if tail[:1] == ('instruction',):
            failure['message'] = '请填写处理要求。'
        elif tail == ('inputs',):
            failure['message'] = '请添加至少一份材料。'
        elif input_id:
            failure['message'] = '请为这份材料选择工作区文件或连接上游结果。'
