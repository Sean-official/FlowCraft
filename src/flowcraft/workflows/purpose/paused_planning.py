"""Plan a change to one selected operation without dispatching it.

The model never receives the run, bindings, execution observations, file
contents, or authored literal values of fixed steps. It can only propose a
small set of field replacements. The regular paused-edit admission still
checks the entire resulting graph, its effects and its dependency closure.
"""

import json
import re

from flowcraft.artifacts.tabular_records import parse_json
from flowcraft.models.metering import call_json
from flowcraft.workflows.definition import TOOLS
from flowcraft.workflows.purpose.definition import (
    AUTHORED_WORKFLOW_VERSION,
    FixedNodeSpec,
    PurposeNodeSpec,
    PurposeWorkflowSpec,
)
from flowcraft.workflows.purpose.planning import _named_in, suggest_purpose_steps

# Whitelist authoring fields, never compiled inputs, references or capabilities.
_FIELDS = {
    "file.copy": ("target",),
    "file.find": ("pattern",),
    "text.write": ("body", "target"),
    "text.search": ("query", "limit", "target"),
    "archive.extract": ("member", "target"),
    "document.extract_text": ("target",),
    "document.extract_structure": ("target",),
    "image.resize": ("width", "height", "format", "target"),
    "image.crop": ("left", "top", "width", "height", "format", "target"),
    "image.convert": ("format", "target"),
    "pdf.assemble": ("pages", "second_pages", "target"),
    "docx.update_text": ("find", "replacement", "target"),
    "xlsx.read_range": ("sheet", "range", "target"),
    "data.chart": ("title", "chart_type", "label_column", "value_column", "target"),
    "data.join": ("left_key", "right_key", "target"),
    "data.export_csv": ("target",),
    "data.export_xlsx": ("target",),
    "data.transform": (
        "where",
        "add_filter",
        "group",
        "select",
        "sort",
        "limit",
        "types",
        "distinct_by",
        "ratios",
        "date_order",
        "target",
    ),
}
_SYSTEM = """你在修改已暂停计划中的单个操作。instruction 是用户的修改要求。
只返回明确需要调整的字段。用 changes 数组列出 field 和 value，每个字段一次。
value 始终为字符串。普通参数填原文，整数填十进制文本。不得返回工具、路径来源、脚本、凭据或其他节点。
只有用户明确写出新的保存文件名，才允许改 target，逐字采用用户提供的相对路径。
表格处理的规则字段（除 target）使用序列化 JSON 作为 value。只改指定的规则，其余由程序原样保留。
添加一个筛选条件用 add_filter，值为单个条件对象。替换整组筛选用 where，值为条件数组。
例如新增筛选时，add_filter 对应的对象形如 {"column":"地区","op":"eq","value":"华东"}。
删除一项规则用 JSON null。图表 chart_type 可为 bar 或 pie。无法准确表达或需要其他操作时返回空数组。"""


class SuggestionUnavailable(ValueError):
    """Fixed UI guidance; never pass model text or request data as the message."""


def _editable_fields(workflow, node):
    connected = {edge.target.input for edge in workflow.bindings if edge.target.node == node.id}
    return [
        key
        for key in _FIELDS.get(node.tool, ())
        if key not in connected
        and not (node.tool == "data.transform" and "rules" in connected and key != "target")
    ]


def selected_operation(workflow, node_id):
    node = next((n for n in workflow.nodes if n.id == node_id), None)
    if workflow.schema_version != AUTHORED_WORKFLOW_VERSION or node is None:
        raise SuggestionUnavailable("请先在暂停的工作流中选择一个节点。")
    if isinstance(node, PurposeNodeSpec) and node.purpose.strip():
        return node
    if isinstance(node, FixedNodeSpec) and _editable_fields(workflow, node):
        return node
    raise SuggestionUnavailable("此节点暂不支持 AI 局部调整，请选用手动编辑。")


def _edit_schema(fields):
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["changes"],
        "properties": {
            "changes": {
                "type": "array",
                "maxItems": len(fields),
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["field", "value"],
                    "properties": {"field": {"type": "string", "enum": fields}, "value": {"type": "string"}},
                },
            }
        },
    }


def _apply_changes(node, fields, answer, instruction):
    if not isinstance(answer, dict) or set(answer) != {"changes"}:
        raise ValueError
    changes = answer["changes"]
    if not isinstance(changes, list) or not 0 < len(changes) <= len(fields):
        raise ValueError
    data = node.model_dump(mode="json")
    inputs = data["inputs"]
    rules = parse_json(inputs.get("rules", "{}")) if node.tool == "data.transform" else None
    seen = set()
    for item in changes:
        if not isinstance(item, dict) or set(item) != {"field", "value"}:
            raise ValueError
        key, value = item["field"], item["value"]
        if key not in fields or key in seen or not isinstance(value, str):
            raise ValueError
        seen.add(key)
        if key in ("target", "pattern") and (not value.strip() or not _named_in(value, instruction)):
            raise SuggestionUnavailable("修改文件名或匹配模式时，请在要求中明确写出完整的新名称。")
        if rules is not None and key != "target":
            parsed = parse_json(value)
            if key == "add_filter":
                if not isinstance(parsed, dict) or "where" in seen:
                    raise ValueError
                if parsed in rules.get("where", []):
                    raise SuggestionUnavailable("已有相同的筛选条件，无需重复添加。")
                rules.setdefault("where", []).append(parsed)
            elif key == "where" and "add_filter" in seen:
                raise ValueError
            elif parsed is None:
                rules.pop(key, None)
            else:
                rules[key] = parsed
        else:
            inputs[key] = value
    if rules is not None and seen - {"target"}:
        if rules == parse_json(node.inputs.get("rules", "{}")) and "target" not in seen:
            raise ValueError
        inputs["rules"] = json.dumps(rules, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return FixedNodeSpec.model_validate(data)


def offline_change(workflow, node, instruction):
    """Opt-in literal commands only. Unrecognised input never falls through to the gateway."""
    text = instruction.strip().rstrip("。")
    tool = getattr(node, "tool", None)
    if tool == "data.transform":
        if match := re.fullmatch(r"只(?:取|保留)前\s*([0-9]{1,4})\s*行", text):
            key, value = "limit", str(int(match[1]))
        elif match := re.fullmatch(r"按\s*([^，。；,;\n]+?)\s*(升序|降序)(?:排列|排序)?", text):
            column = match[1].strip()
            direction = "desc" if match[2] == "降序" else "asc"
            key, value = "sort", json.dumps([{"column": column, "direction": direction}])
        elif match := re.fullmatch(r"只保留\s*([^，。；,;\n]+?)\s*等于\s*([^，。；,;\n]+?)(?:的记录)?", text):
            column, literal = match[1].strip(), match[2].strip()
            rule = {"column": column, "op": "eq", "value": literal}
            key, value = "add_filter", json.dumps(rule, ensure_ascii=False)
        else:
            raise SuggestionUnavailable("本地模式支持按列排序、截取前几行或按文本筛选。请按示例输入单项修改。")
    elif tool == "data.chart":
        if match := re.fullmatch(r"(?:把)?(?:图表)?标题改为\s*(.+)", text):
            key, value = "title", match[1].strip()
        elif text in {"改为饼图", "改为柱状图", "改为条形图"}:
            key, value = "chart_type", "pie" if text == "改为饼图" else "bar"
        else:
            raise SuggestionUnavailable("本地模式支持修改标题或切换条形图、饼图。请按示例输入单项修改。")
    else:
        raise SuggestionUnavailable("本地文字修改只支持表格处理和绘图节点。")
    fields = _editable_fields(workflow, node)
    if key not in fields:
        raise SuggestionUnavailable("该参数已经由上游提供，请在来源处修改。")
    try:
        candidate = _apply_changes(node, fields, {"changes": [{"field": key, "value": value}]}, instruction)
    except SuggestionUnavailable:
        raise
    except ValueError:
        raise SuggestionUnavailable("请确认新参数与原设置不同且符合当前步骤要求。") from None
    if candidate == node:
        raise SuggestionUnavailable("该节点已采用相同的设置。")
    return workflow.model_copy(
        update={"nodes": tuple(candidate if n.id == node.id else n for n in workflow.nodes)}
    )


def suggest_local_change(gateway, workflow, node, *, instruction, available, capabilities, catalog, record):
    if isinstance(node, PurposeNodeSpec):
        candidate, issue = suggest_purpose_steps(
            gateway,
            workflow,
            node,
            instruction=instruction,
            available=available,
            computer_capabilities=capabilities,
            record_model_call=record,
            catalog=catalog,
        )
        if issue or candidate is None:
            raise SuggestionUnavailable("无法在当前分组内完成修改。请补充输入、预期结果或改用手动编辑。")
    else:
        fields = _editable_fields(workflow, node)
        payload = dict(
            operation=node.tool,
            instruction=instruction,
            editable_fields=fields,
            configured_fields=[key for key in fields if key in node.inputs],
        )
        if node.tool == "data.transform":
            payload["configured_rules"] = list(parse_json(node.inputs.get("rules", "{}")))
            payload["rule_format"] = TOOLS[node.tool].inputs.model_fields["rules"].description
        response, _ = call_json(
            gateway,
            json.dumps(payload, ensure_ascii=False),
            system_prompt=_SYSTEM,
            schema=_edit_schema(fields),
            max_output_tokens=2048,
            record=record,
            role="planner",
            template="paused_node_change",
            schema_version=AUTHORED_WORKFLOW_VERSION,
        )
        try:
            candidate = _apply_changes(node, fields, response, instruction)
        except SuggestionUnavailable:
            raise
        except (ValueError, TypeError, KeyError, RecursionError):
            raise SuggestionUnavailable("没有得到可用的局部修改。请明确列名、条件或要替换的参数。") from None
    if candidate.id != node.id or candidate == node:
        raise SuggestionUnavailable("建议没有改变所选节点。请换一种具体的修改要求。")
    updated = workflow.model_copy(
        update={"nodes": tuple(candidate if n.id == node.id else n for n in workflow.nodes)}
    )
    return PurposeWorkflowSpec.model_validate_json(updated.canonical_json)
