"""Bulk reads apply to a single observation. Input still needs current target facts."""
from types import SimpleNamespace

import pytest

from flowcraft.computer.native_driver import _SnapshotAncestry, _UIAProvider
from flowcraft.execution.file_policy import Conflict


class TreeNode:
    def __init__(self, number, parent=None):
        self.id = (number,) if number else ()
        self.parent = parent
        self.info = dict(runtime_id=self.id, pid=17, sensitive=False, name=str(number))

    def GetRuntimeId(self):
        return self.id


def tree_reader():
    walker = SimpleNamespace(GetParentElement=lambda node: node.parent)
    client = SimpleNamespace(ControlViewWalker=walker, CompareElements=lambda lhs, rhs: lhs is rhs)
    return SimpleNamespace(client=client, context=SimpleNamespace(binding=SimpleNamespace(pid=17)),
                           _attrs=lambda node: node.info)


def test_shared_ancestry_preserves_order_and_sensitivity_and_never_crosses_snapshots():
    root = TreeNode(1)
    panel = TreeNode(2, root)
    container = TreeNode(3, panel)
    rows = [TreeNode(i, container) for i in range(4, 7)]
    panel.info['sensitive'] = True
    reader = tree_reader()
    tree = _SnapshotAncestry(reader, root, full=True)
    for element in [root, panel, container, *rows]:
        chain, sensitive = tree.resolve(element, element.info)
        if element in rows:
            assert sensitive and [item['name'] for item in chain] == ['3', '2', '1']
            chain[0]['name'] = 'must not leak to another row'
    assert (tree.queries, tree.reused) == (5, 7)
    container.parent = root
    for full in (False, True):
        fresh = _SnapshotAncestry(reader, root, full=full)
        chain, sensitive = fresh.resolve(rows[0], rows[0].info)
        assert [item['name'] for item in chain] == ['3', '1'] and not sensitive
        assert (fresh.queries, fresh.reused) == (2, 0)


@pytest.mark.parametrize('missing_id', [True, False])
def test_unknown_or_foreign_parent_is_walked_instead_of_reused(missing_id):
    root = TreeNode(1)
    parent = TreeNode(None if missing_id else 2, root)
    if not missing_id:
        parent.info['pid'] = 21
    row = TreeNode(3, parent)
    tree = _SnapshotAncestry(tree_reader(), root, full=True)
    tree.resolve(parent, parent.info)
    parent.parent = None
    with pytest.raises(Conflict, match='escaped'):
        tree.resolve(row, row.info)


def test_reused_runtime_id_does_not_authorize_different_parent():
    root = TreeNode(1)
    parent = TreeNode(2, root)
    tree = _SnapshotAncestry(tree_reader(), root, full=True)
    tree.resolve(parent, parent.info)
    row = TreeNode(3, TreeNode(2, None))
    with pytest.raises(Conflict, match='identity changed'):
        tree.resolve(row, row.info)


def test_cached_path_still_enforces_cycle_and_depth_bounds():
    root = TreeNode(1)
    tree = _SnapshotAncestry(tree_reader(), root, full=True)
    parent = root
    for i in range(2, 33):
        parent = TreeNode(i, parent)
        tree.resolve(parent, parent.info)
    with pytest.raises(Conflict, match='exceeds'):
        tree.resolve(TreeNode(33, parent), TreeNode(33).info)
    with pytest.raises(Conflict, match='cycle'):
        tree.resolve(TreeNode(3, parent.parent), TreeNode(3).info)


def provider():
    reader = _UIAProvider.__new__(_UIAProvider)
    reader._begin_read()
    names = [*reader._FRAME_PROPERTIES, *('Is' + name + 'PatternAvailable' for name in reader._FRAME_PATTERNS)]
    reader.module = SimpleNamespace(TreeScope_Element=1, UIA_InvokePatternId=20, IUIAutomationInvokePattern=object,
                                    **{'UIA_' + name + 'PropertyId': name for name in names})
    return reader


@pytest.mark.parametrize('unsupported', [False, True])
def test_batch_only_reads_metadata_and_falls_back_on_checked_root(unsupported):
    reader = provider()
    calls, properties = [], []
    request = SimpleNamespace(AddProperty=properties.append)
    reader.client = SimpleNamespace(CreateTrueCondition=lambda: 'all', CreateCacheRequest=lambda: request)
    reader.context = SimpleNamespace(check=lambda: calls.append('scope'),
                                     native=SimpleNamespace(check=lambda: calls.append('window')))

    def batch(scope, condition, cache):
        assert (scope, condition, cache.TreeScope) == (4, 'all', 1)
        assert cache is request
        calls.append('batch')
        if unsupported:
            raise NotImplementedError
        return ['bulk']

    def live(scope, condition):
        assert (scope, condition) == (4, 'all')
        assert calls == ['batch', 'scope', 'window']
        return ['current']

    result = reader._descendants(SimpleNamespace(FindAllBuildCache=batch, FindAll=live))
    assert result == (['current'] if unsupported else ['bulk'])
    assert reader.readback['batched_properties'] is not unsupported
    assert 'ValueValue' not in properties and 'IsPassword' not in properties
    assert {'Name', 'ClassName', 'IsSelectionItemPatternAvailable'} <= set(properties)


def test_observation_metadata_never_replaces_live_password_or_dispatch_identity():
    element = SimpleNamespace(GetRuntimeId=lambda: [3, 2], CurrentIsPassword=True, CachedIsPassword=False)
    values = dict(ControlType=50007, BoundingRectangle=SimpleNamespace(left=1, top=2, right=5, bottom=8),
                  NativeWindowHandle=6, ProcessId=10, IsEnabled=True, IsOffscreen=False, IsKeyboardFocusable=True,
                  HasKeyboardFocus=False, FrameworkId='Win32', ClassName='ListView', AutomationId='a', Name='new')
    for name, value in values.items():
        setattr(element, 'Current' + name, value)
        if name != 'FrameworkId':  # One missing cached field can still be read live.
            setattr(element, 'Cached' + name, value)
    element.CachedName = 'old'
    cached = _UIAProvider._attrs(element, cached=True)
    current = _UIAProvider._attrs(element)
    assert cached['sensitive'] and cached['framework'] == 'Win32'
    assert cached['name'] == 'old' and current['name'] == 'new'
    element.CurrentIsPassword = None
    with pytest.raises(ValueError):
        _UIAProvider._attrs(element, cached=True)


def test_pattern_negative_hint_only_applies_to_the_observation():
    reader = provider()
    invoked = []
    element = SimpleNamespace(GetCachedPropertyValue=lambda _: False,
                              GetCurrentPattern=lambda n: invoked.append(n) or SimpleNamespace(QueryInterface=lambda _: 1))
    assert reader._pattern(element, 'Invoke', cached=True) is None and not invoked
    assert reader._pattern(element, 'Invoke') == 1 and invoked == [20]
    element.GetCachedPropertyValue = lambda _: None
    assert reader._pattern(element, 'Invoke', cached=True) == 1 and invoked == [20, 20]
