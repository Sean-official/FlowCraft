"""The cached enumeration may speed up reads, but it cannot replace live validation."""

from types import SimpleNamespace

import pytest

from flowcraft.computer.native_driver import _SnapshotAncestry, _UIAProvider
from flowcraft.computer.uia_subtree import control_ancestors, read_subtree
from flowcraft.execution.file_policy import Conflict, Unsupported


class Cache:
    def __init__(self):
        self.properties = []
        self.patterns = []

    def AddProperty(self, name):
        self.properties.append(name)

    def AddPattern(self, name):
        self.patterns.append(name)


class Element:
    def __init__(self, number, children=(), control=True):
        self.number = number
        self.children = children
        self.CachedIsControlElement = control
        self.CachedNativeWindowHandle = 10
        self.CachedProcessId = 17
        self.requests = []

    def GetRuntimeId(self):
        return [self.number]

    def BuildUpdatedCache(self, request):
        self.requests.append(request)
        return self

    def GetCachedChildren(self):
        return SimpleNamespace(Length=len(self.children), GetElement=self.children.__getitem__)


def provider():
    reader = _UIAProvider.__new__(_UIAProvider)
    reader._begin_read()
    reader.context = SimpleNamespace(check=lambda: None, native=SimpleNamespace(check=lambda: None),
                                     binding=SimpleNamespace(hwnd=10, pid=17))
    reader.module = SimpleNamespace(TreeScope_Element=1, TreeScope_Subtree=7, AutomationElementMode_Full=1)
    for name in ('IsControlElement', 'GridItemRow', 'GridItemColumn', 'GridItemContainingGrid',
                 *reader._FRAME_PROPERTIES, *('Is'+p+'PatternAvailable' for p in reader._FRAME_PATTERNS)):
        setattr(reader.module, 'UIA_'+name+'PropertyId', name)
    for name in reader._FRAME_PATTERNS:
        setattr(reader.module, 'UIA_'+name+'PatternId', name)
    reader.client = SimpleNamespace(CreateCacheRequest=Cache, RawViewCondition=object(),
                                    CompareElements=lambda a, b: a.number == b.number)
    return reader


def test_raw_tree_retains_hidden_nodes_but_only_exposes_control_ancestors():
    reader = provider()
    root = Element(1, [Element(2, [Element(3, [Element(4)], control=False)]), Element(5)])
    nodes = reader._subtree(root)
    assert [n.element.number for n in nodes] == [1, 2, 3, 4, 5]
    assert nodes[3].parents == (2, 1, 0) and nodes[4].parents == (0,)
    infos = [dict(name=str(n.element.number), sensitive=n.element.number == 3,
                  runtime_id=(n.element.number,)) for n in nodes]
    parents, masked = control_ancestors(nodes, infos, 3, infos[3])
    assert [p['name'] for p in parents] == ['2', '1'] and masked
    assert not control_ancestors(nodes, infos, 4, infos[4])[1]
    with pytest.raises(Conflict, match='cycle'):
        control_ancestors(nodes, infos, 3, infos[0])
    infos[2] = None
    with pytest.raises(ValueError, match='ancestor'):
        control_ancestors(nodes, infos, 3, infos[3])
    request, = root.requests
    assert request.TreeScope == 7 and request.TreeFilter is reader.client.RawViewCondition
    assert request.AutomationElementMode == 1 and 'GridItem' in request.patterns
    assert 'GridItemColumn' in request.properties
    assert not {'IsPassword', 'ValueValue', 'SelectionItemIsSelected'} & set(request.properties)


def test_missing_tree_support_uses_compatibility_path_but_mismatch_is_rejected():
    reader = provider()
    assert reader._subtree(SimpleNamespace()) is None
    assert reader._subtree(Element(1)) is None
    assert reader._subtree(Element(1, [None])) is None
    assert 'cached_subtree' not in reader.readback
    root = Element(1)
    root.BuildUpdatedCache = lambda _: Element(2)
    with pytest.raises(Conflict, match='root changed'):
        reader._subtree(root)
    other = Element(1, [Element(2)])
    other.CachedProcessId = 18
    with pytest.raises(Conflict, match='another window'):
        reader._subtree(other)


def test_cached_tree_stays_bounded_and_interruptible():
    reader = provider()
    with pytest.raises(Unsupported, match='observation bound'):
        reader._subtree(Element(1, [Element(2)] * 2201))
    root = Element(1)
    root.children = [root]
    with pytest.raises(Unsupported, match='depth bound'):
        reader._subtree(root)

    def stop():
        raise Conflict('cancelled')

    with pytest.raises(Conflict, match='cancelled'):
        read_subtree(reader.client, reader.module, root, (), (), stop)


def test_rebinding_rebuilds_only_a_single_live_element_and_reads_its_new_parent():
    reader = provider()
    root, old, target = Element(1), Element(2), Element(3)
    reader._attrs = lambda item, cached=False: dict(runtime_id=(item.number,), sensitive=False)
    reader.client.ControlViewWalker = SimpleNamespace(
        GetParentElementBuildCache=lambda item, request: item.parent)
    target.parent, old.parent = old, root
    for parent in (old, root):
        target.parent = parent
        fresh, request = reader._refresh_element(target)
        assert request.TreeScope == target.requests[-1].TreeScope == 1
        assert not request.patterns
        ancestry = _SnapshotAncestry(reader, root, full=False, parent_request=request)
        path, _ = ancestry.resolve(fresh, reader._attrs(fresh))
        assert path[0]['runtime_id'] == (parent.number,) and not ancestry.paths
    assert len(target.requests) == 2 and target.requests[0] is not target.requests[1]
    target.BuildUpdatedCache = lambda _: Element(99)
    with pytest.raises(Conflict, match='target changed'):
        reader._refresh_element(target)


def test_grid_metadata_uses_cached_pair_or_reads_both_live():
    grid = SimpleNamespace(CachedRow=1, CachedColumn=2, CachedContainingGrid=Element(3),
                           CurrentRow=4, CurrentColumn=5, CurrentContainingGrid=Element(6))
    assert _UIAProvider._grid_state(grid, True) == ((1, 2), (3,))
    assert _UIAProvider._grid_state(grid, False) == ((4, 5), (6,))
    grid.CachedContainingGrid = None
    assert _UIAProvider._grid_state(grid, True) == ((4, 5), (6,))
    assert _UIAProvider._grid_state(None, True) == (None, None)


def test_live_parent_without_cache_support_uses_checked_walker():
    reader = provider()
    root, target = Element(1), Element(2)
    calls = []
    reader.context.check = lambda: calls.append('scope')
    reader.context.native.check = lambda: calls.append('window')
    reader.client.ControlViewWalker = SimpleNamespace(
        GetParentElement=lambda item: calls.append('walk') or root)
    reader._attrs = lambda item: dict(runtime_id=(item.number,), sensitive=False)
    ancestry = _SnapshotAncestry(reader, root, full=False, parent_request=Cache())
    path, _ = ancestry.resolve(target, reader._attrs(target))
    assert calls == ['scope', 'window', 'walk']
    assert path[0]['runtime_id'] == (1,)


def test_flat_fallback_does_not_report_a_previous_cached_tree():
    reader = provider()
    assert reader._subtree(Element(1, [Element(2)]))
    reader.readback['cached_tree_nodes'] = 2
    assert reader._subtree(Element(1)) is None
    assert 'cached_subtree' not in reader.readback and 'cached_tree_nodes' not in reader.readback


def test_cached_pattern_fallback_is_local_and_preserves_current_lookup():
    reader = provider()
    reader.readback['cached_subtree'] = True
    reader.module.IUIAutomationInvokePattern = object
    element = Element(1)
    element.GetCachedPropertyValue = lambda _: True
    element.GetCachedPattern = lambda _: SimpleNamespace(QueryInterface=lambda _: 'batch')
    element.GetCurrentPattern = lambda _: SimpleNamespace(QueryInterface=lambda _: 'live')
    assert reader._pattern(element, 'Invoke', cached=True) == 'batch'
    assert reader._pattern(element, 'Invoke', cached=False) == 'live'
    element.GetCachedPattern = lambda _: None
    assert reader._pattern(element, 'Invoke', cached=True) == 'live'
