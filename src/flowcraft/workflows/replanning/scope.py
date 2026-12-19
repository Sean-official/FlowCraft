"""Bound local plan changes using the admitted execution graph."""
from flowcraft.workflows.definition import REUSE_ARTIFACT, TOOLS


def downstream(spec, changed):
    """Include order dependencies as well as consumers of the changed outputs."""
    children = {node.id: [] for node in spec.nodes}
    for edge in spec.edges:
        children[edge.source].append(edge.target)
    affected = set(changed)
    todo = list(affected)
    while todo:
        for item in children.get(todo.pop(), ()):
            if item not in affected:
                affected.add(item)
                todo.append(item)
    return affected


def local_change_allowed(node):
    tool = getattr(node, 'tool', None)
    definition = TOOLS.get(tool)
    return (definition is not None and definition.effect in {'read', 'write'}
            and tool not in {REUSE_ARTIFACT, 'file.move'})


def repair_scope(spec, completed, step):
    affected = downstream(spec, [step])
    return {'retained': len(completed),
            'dependents': [node.id for node in spec.nodes if node.id in affected and node.id != step],
            'independent': sum(node.id not in affected and node.id not in completed for node in spec.nodes)}
