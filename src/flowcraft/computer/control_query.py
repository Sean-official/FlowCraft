"""Read-only selection against controls actually observed on the owned window."""
import re
import unicodedata


ITEM_CONTAINERS = {'listitem': ('list',), 'treeitem': ('tree',),
                   'dataitem': ('datagrid', 'table'), 'tabitem': ('tab',)}


def in_viewport(control, container):
    x, y, width, height = control.bounds
    left, top, viewport_width, viewport_height = container.bounds
    return (x < left + viewport_width and x + width > left
            and y < top + viewport_height and y + height > top)


def scope_complete(capture):
    """A partial tree cannot establish uniqueness or absence."""
    private = getattr(capture, 'private', None)
    private = private if isinstance(private, dict) else {}
    return (not private.get('controls_truncated')
            and private.get('scope_complete') is not False
            and not private.get('root_info', {}).get('controls_truncated')
            and (private.get('uia_readback') or {}).get('status') != 'incomplete')


def normalized(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').casefold().split())


def same_display_name(label, requested):
    """Allow menu mnemonics and a trailing display qualifier; keep ambiguous controls as candidates."""
    wanted = normalized(requested).removesuffix('...').strip()
    raw = normalized(label).removesuffix('...').strip()
    display = re.sub(r'&&|&(?=\w)', lambda marker: '&' if marker[0] == '&&' else '', raw)
    return bool(wanted) and any(wanted in (name, re.sub(r'\s*\([^()]+\)$', '', name).strip())
                                for name in (raw, display))


def match_controls(controls, query):
    query = normalized(query)
    if not query:
        return []
    by_id = {item.id: item for item in controls if not item.sensitive}
    exact, matches = [], []
    for item in by_id.values():
        parent = by_id.get(item.container_id)
        names = [normalized(item.label), normalized(item.id), normalized(item.role)]
        if query in names:
            exact.append(item)
        else:
            fields = ' '.join([*names, normalized(parent.label if parent else None)])
            if all(word in fields for word in query.split()):
                matches.append(item)
    return exact or matches


def satisfies(control, condition):
    return {'visible': True, 'enabled': control.enabled, 'selected': control.selected is True,
            'checked': control.toggle_state == 'on', 'expanded': control.expand_state == 'expanded',
            'collapsed': control.expand_state == 'collapsed'}[condition]
