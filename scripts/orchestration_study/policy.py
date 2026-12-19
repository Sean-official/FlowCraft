"""Metadata-only selection and independent, user-declared checks for a single lookup task."""

from collections import Counter
from dataclasses import dataclass


@dataclass(frozen=True)
class Contract:
    row_id: str
    key: str
    reference: str
    group: str
    status: str
    alias: str
    required: str
    metric: str
    alternative: str
    period: str
    other_period: str


@dataclass(frozen=True)
class Layout:
    field: str
    path: tuple[str, ...]
    value: str
    measure: str


def table_paths(tree, prefix=()):
    if not isinstance(tree, dict):
        return
    if isinstance(tree.get('columns'), list) and isinstance(tree.get('records'), list):
        yield prefix
        return
    for name, child in tree.items():
        yield from table_paths(child, (*prefix, name))


def literal(c):
    return Layout(c.status, (c.period,), c.required, c.metric)


def resolve(c, headers, paths) -> Layout | None:
    """Only declared aliases and a unique table path are eligible. No model or sample answers."""
    fields = [key for key in headers if key in (c.status, c.alias)]
    matches = [path for path in paths if path and path[-1] == c.period]
    if len(fields) != 1 or len(matches) != 1:
        return None
    return Layout(fields[0], matches[0], c.required, c.metric)


def inspect_handoff(c, plan, source, catalog, combined):
    """The declared requirement is one match for every eligible item, not global right uniqueness."""
    audit = combined['audit']
    joined = combined['joined']['records']
    missing = len(combined['unmatched_left']['records'])
    book = catalog
    expected = resolve(c, source[0].keys(), table_paths(catalog))
    if expected is None:
        return {'reasons': ['ambiguous_materials']}
    for key in expected.path:
        book = book[key]
    eligible = [r for r in source if r[expected.field] == c.required]
    identifiers = Counter(r[c.row_id] for r in eligible)
    actual = Counter(r[c.row_id] for r in joined)
    reasons = []
    if missing:
        reasons.append('unmatched_rows')
    if len(joined) > audit['left_rows'] - missing:
        reasons.append('multiplied_rows')
    if any(not key or count != 1 for key, count in identifiers.items()):
        reasons.append('nonunique_source_id')
    if identifiers != actual:
        reasons.append('selected_ids_changed')
    if plan.path != expected.path:
        reasons.append('different_scope')
    if plan.measure != c.metric:
        reasons.append('different_measure')

    # Check values against the bound sources independently of the operation's success flag.
    by_id = {row[c.row_id]: row for row in eligible}
    labels = {(r[c.reference], r[c.group]) for r in book['records']}
    for row in joined:
        original = by_id.get(row[c.row_id])
        if not original:
            continue
        if (
            original[c.key] != row[c.reference]
            or original[c.metric] != row[c.metric]
            or (row[c.reference], row[c.group]) not in labels
        ):
            reasons.append('lineage_mismatch')
            break
    return {
        'left': audit['left_rows'],
        'matched': len(joined),
        'missing': missing,
        'duplicate_keys': len(audit['right_duplicates']),
        'reasons': reasons,
    }
