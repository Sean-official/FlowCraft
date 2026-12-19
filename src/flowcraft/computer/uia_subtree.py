"""Frame-local UI Automation tree. No retained handles, values or actions between captures."""
from dataclasses import dataclass

from flowcraft.execution.file_policy import Conflict, Unsupported


ANCESTOR_FIELDS = ('runtime_id', 'role', 'name', 'automation_id', 'class_name', 'framework',
                   'hwnd', 'pid', 'screen_rect', 'offscreen')


@dataclass(frozen=True, slots=True)
class CachedNode:
    element: object
    parents: tuple[int, ...]
    in_control_view: bool


def request_for(client, module, properties, patterns=(), *, subtree=False):
    """Only non-content metadata. Text, sensitivity and selection remain live reads."""
    request = client.CreateCacheRequest()
    request.TreeScope = module.TreeScope_Subtree if subtree else module.TreeScope_Element
    if subtree:
        request.TreeFilter = client.RawViewCondition
        request.AddProperty(module.UIA_IsControlElementPropertyId)
    request.AutomationElementMode = module.AutomationElementMode_Full
    for name in properties:
        request.AddProperty(getattr(module, 'UIA_' + name + 'PropertyId'))
    if 'GridItem' in patterns:
        for name in ('GridItemRow', 'GridItemColumn', 'GridItemContainingGrid'):
            request.AddProperty(getattr(module, 'UIA_' + name + 'PropertyId'))
    for name in patterns:
        request.AddProperty(getattr(module, 'UIA_Is' + name + 'PatternAvailablePropertyId'))
        request.AddPattern(getattr(module, 'UIA_' + name + 'PatternId'))
    return request


def read_subtree(client, module, root, properties, patterns, check):
    """Read the raw view in preorder and remember the exact topology returned by UIA.

    Raw descendants include off-screen and non-control nodes. The caller needs them
    to detect duplicates/sensitive ancestors, even when not shown in the control view.
    """
    request = request_for(client, module, properties, patterns, subtree=True)

    check()
    tree = root.BuildUpdatedCache(request)
    check()
    if not tree or not client.CompareElements(tree, root):
        raise Conflict('Accessibility snapshot root changed')
    nodes = []
    pending = [(tree, ())]
    while pending:
        current, parents = pending.pop()
        if len(nodes) % 64 == 0:
            check()
        if len(parents) > 31:
            raise Unsupported('Owned accessibility tree exceeds the depth bound')
        control = current.CachedIsControlElement
        if control is None:
            raise NotImplementedError('Control view membership is unavailable')
        index = len(nodes)
        nodes.append(CachedNode(current, parents, bool(control)))
        children = current.GetCachedChildren()
        count = children.Length if children else 0
        if count < 0 or len(nodes) + len(pending) + count > 2201:
            raise Unsupported('Owned accessibility tree exceeds the observation bound')
        for offset in reversed(range(count)):
            child = children.GetElement(offset)
            if not child:
                raise NotImplementedError('Missing child in UIA cache')
            pending.append((child, (index, *parents)))
    check()
    return nodes


def control_ancestors(nodes, infos, index, current):
    """Match ControlViewWalker while retaining raw ancestors' sensitivity."""
    ancestors = []
    sensitive = False
    seen = {current['runtime_id']} if current['runtime_id'] else set()
    for parent in nodes[index].parents:
        info = infos[parent]
        if info is None:
            # An unreadable ancestor cannot certify its children.
            raise ValueError('Incomplete cached ancestor')
        sensitive |= bool(info['sensitive'])
        if parent == 0 or nodes[parent].in_control_view:
            ident = info['runtime_id']
            if ident and ident in seen:
                raise Conflict('Accessibility ancestry has a cycle')
            if ident:
                seen.add(ident)
            ancestors.append({key: info.get(key) for key in ANCESTOR_FIELDS})
    return ancestors, sensitive
