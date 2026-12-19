"""Business-facing descriptions of changes to the authored graph.

Diff the draft against the latest accepted document, not the lowered graph.
Execution impact and cache invalidation are computed separately by paused_edit.
"""

import json

from flowcraft.workflows.definition import TOOLS
from flowcraft.workflows.purpose.goal_contracts import describe_goal


_FIELDS = {
    "name": "名称",
    "goal": "目标",
    "goal_checks": "核对要求",
    "purpose": "目的",
    "task": "任务",
    "instruction": "处理要求",
    "completion": "完成条件",
    "outputs": "输出",
    "path": "文件",
    "target": "保存位置",
    "source": "来源",
    "second_source": "第二份来源",
    "body": "正文",
    "title": "图表标题",
    "label_column": "分类列",
    "value_column": "数值列",
    "chart_type": "图表类型",
    "format": "格式",
    "width": "宽度",
    "height": "高度",
    "sheet": "工作表",
    "range": "单元格范围",
    "where": "筛选条件",
    "group": "分组汇总",
    "sort": "排序",
    "limit": "保留行数",
    "types": "列类型",
    "ratios": "比率",
    "distinct_by": "去重依据",
    "select": "保留列",
    "date_order": "日期顺序",
    "rules": "处理规则",
    "pattern": "文件名匹配",
    "directory": "查找目录",
    "find": "查找文字",
    "replacement": "替换文字",
    "pages": "页面",
    "member": "压缩包内文件",
    "left_key": "左表匹配列",
    "right_key": "右表匹配列",
    "selection": "提取字段",
    "left": "左侧位置",
    "top": "顶部位置",
    "query": "查询",
    "record_mapping": "记录来源",
}
_COMPARE = {
    "eq": "等于",
    "ne": "不等于",
    "lt": "小于",
    "gt": "大于",
    "lte": "不超过",
    "gte": "至少",
    "is_null": "为空",
    "is_not_null": "非空",
}


def _name(node):
    if node.get("name"):
        return node["name"]
    definition = TOOLS.get(node.get("tool"))
    return (definition.title if definition else None) or {
        "purpose": "步骤组",
        "content": "处理内容",
        "computer": "操作应用",
    }.get(node.get("kind"), "处理步骤")


def _format(key, value):
    if key == "goal_checks":
        return "、".join(describe_goal(g) for g in value or []) or "未设置"
    if key == "selection" and isinstance(value, str):
        path = json.loads(value)
        return " › ".join(f"第 {part + 1} 项" if type(part) is int else f"「{part}」" for part in path) or "整个对象"
    if value is None:
        return "不限" if key in {"where", "limit"} else "未设置"
    if key == "where" and isinstance(value, list):
        return "，且".join(f"{f['column']}{_COMPARE[f['op']]}{f.get('value', '')}" for f in value) or "不限"
    if key == "sort" and isinstance(value, list):
        return (
            "、".join(f"{s['column']}{'降序' if s.get('direction') == 'desc' else '升序'}" for s in value)
            or "不排序"
        )
    if key == "group" and isinstance(value, dict) and "measures" in value:
        by = "、".join(value.get("by", [])) or "全部记录"
        return (
            by
            + "，"
            + "、".join(
                ("计数" if m["operation"] == "count" else m["column"] + "求和") + " → " + m["name"]
                for m in value["measures"]
            )
        )
    if key == "chart_type":
        return {"bar": "柱状图", "pie": "饼图"}.get(str(value), "图表")
    if isinstance(value, dict):
        if "path" in value:
            return str(value["path"])
        if "value" in value:
            return _format("", value["value"])
        if key == "types":
            types = {"number": "数值", "text": "文字", "date": "日期", "boolean": "是或否"}
            return "、".join(f"{name}（{types.get(kind, kind)}）" for name, kind in value.items())
        return f"{len(value)} 项配置"
    if isinstance(value, list):
        return "、".join(_format("", item) for item in value) or "无"
    return str(value) or "空值"


def _describe(key, value):
    try:
        text = _format(key, value)
    except (KeyError, TypeError, ValueError):
        text = "已设置"
    return text if len(text) <= 120 else text[:117] + "…"


def _inputs(node):
    values = dict(node.get("inputs", {}))
    if node.get("tool") == "data.transform" and isinstance(values.get("rules"), str):
        rules = json.loads(values.pop("rules"))
        values.update(rules)
    return values


def describe_changes(previous, candidate):
    changes = []

    def add(owner, field, before, after, kind="modified"):
        if before == after:
            after = "内容已变更，请展开核对"
        changes.append(dict(node_id=owner, kind=kind, field=field, before=before, after=after))

    def compare(old, new, owner=None):
        left = {n["id"]: n for n in old.get("nodes", [])}
        right = {n["id"]: n for n in new.get("nodes", [])}
        for key in dict.fromkeys([*left, *right]):
            a, b = left.get(key), right.get(key)
            scope = owner or key
            if not a or not b:
                add(
                    scope,
                    "内部步骤" if owner else "节点",
                    _name(a) if a else "无",
                    _name(b) if b else "无",
                    "removed" if a else "added",
                )
                continue
            prefix = _name(b) + " · " if owner else ""
            if (a.get("tool"), a.get("kind")) != (b.get("tool"), b.get("kind")):
                add(scope, prefix + "操作", _name(a), _name(b))
            metadata = ("name", "goal", "goal_checks", "purpose", "completion", "outputs")
            for prior, updated in (
                ({k: a[k] for k in metadata if k in a}, {k: b[k] for k in metadata if k in b}),
                (_inputs(a), _inputs(b)),
            ):
                for field in sorted(prior.keys() | updated.keys()):
                    if prior.get(field) != updated.get(field):
                        label = _FIELDS.get(field, "参数")
                        add(
                            scope,
                            prefix + label,
                            _describe(field, prior.get(field)),
                            _describe(field, updated.get(field)),
                        )
            if a.get("subflow") != b.get("subflow"):
                compare(a.get("subflow") or {}, b.get("subflow") or {}, scope)

        def connections(graph, by_id):
            incoming = {}
            for edge in graph.get("bindings", []):
                source, target = edge["source"], edge["target"]
                incoming[target["node"], target["input"]] = (source, _name(by_id[source["node"]]))
            for edge in graph.get("order", []):
                incoming[edge["target"], None, edge["source"]] = (edge["source"], _name(by_id[edge["source"]]))
            return incoming

        prev, curr = connections(old, left), connections(new, right)
        for key in dict.fromkeys([*prev, *curr]):
            if prev.get(key) != curr.get(key):
                add(
                    owner or key[0],
                    "数据来源" if key[1] else "前置步骤",
                    prev.get(key, (None, "无"))[1],
                    curr.get(key, (None, "无"))[1],
                )
        for attr, title in [("input_map", "内部输入"), ("output_map", "内部输出"), ("evidence", "完成依据")]:
            if old.get(attr) != new.get(attr):
                add(owner or "", title, _describe(attr, old.get(attr)), _describe(attr, new.get(attr)))

    if previous.get("name") != candidate.get("name"):
        add("", "工作流名称", previous["name"], candidate["name"])
    compare(previous, candidate)
    if previous.get("deliverables") != candidate.get("deliverables"):

        def labels(graph):
            return "、".join(item["name"] for item in graph.get("deliverables", ())) or "无"

        add("", "交付清单", labels(previous), labels(candidate))
    return changes
