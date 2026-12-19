"""Compare intervention points using real checkpoints and a scripted, identical user choice."""

import json
from collections import Counter
from pathlib import Path
from uuid import uuid4

from flowcraft.paths import PROJECT_ROOT
from flowcraft.workflows import runner
from flowcraft.workflows.paused_edit import edit_paused_workflow, preview_paused_edit

from .cases import DOMAINS, PLAN_ISSUES, example, perturb
from .policy import resolve, table_paths
from .replay import _read_source, document, prepare, score, step_starts

TIMINGS = ('before_step', 'after_join', 'before_write', 'restart_before_write')


def changed_step(proposed, approved):
    """Only use the proposed and approved arguments. The experiment changes a single decision."""
    changes = []
    if (proposed.field, proposed.value) != (approved.field, approved.value):
        changes.append('filter')
    if proposed.path != approved.path:
        changes.append('select')
    if proposed.measure != approved.measure:
        changes.append('summary')
    if len(changes) != 1:
        raise ValueError('The timing study requires exactly one plan change')
    return changes[0]


def review_case(root: Path, domain, case, timing):
    if timing not in TIMINGS or case not in PLAN_ISSUES:
        raise ValueError('Unexpected intervention')
    fixture = example(domain, case)
    work = root / domain / case / timing / 'project'
    inputs = prepare(work, fixture)
    c = fixture.contract
    approved = resolve(c, fixture.records[0], table_paths(fixture.catalog))
    if approved is None:
        raise ValueError('No declared rule to confirm')
    proposed = perturb(approved, fixture)
    target = changed_step(proposed, approved)
    stop = {'before_step': target, 'after_join': 'matched'}.get(timing, 'publish')
    before, folder = runner.run_workflow(
        document(c, inputs, proposed), work, work.parent / 'runs', pause_before=(stop,)
    )
    if (
        before['status'] != 'PAUSED'
        or before.get('paused_before') != stop
        or (work / 'result.csv').exists()
        or before['runtime']['model_calls']
    ):
        raise RuntimeError('The designated checkpoint was not reached cleanly')
    for ref in inputs:
        _read_source(work, ref)
    initial = step_starts(folder)
    if initial != list(dict.fromkeys(initial)) or set(initial) != set(before['outputs']):
        raise RuntimeError('Unexpected work before the review')
    # Both alternatives receive the same scripted confirmation. Neither uses task answers.
    replacement = document(c, inputs, approved)
    if timing == 'restart_before_write':
        stopped = runner.cancel_workflow(folder)
        if stopped['status'] != 'CANCELLED' or (work / 'result.csv').exists():
            raise RuntimeError('The old workflow has not stopped safely')
        # Only generated, local computations. No published, external or unconfirmed action.
        done, fresh = runner.run_workflow(replacement, work, work.parent / 'runs')
        if done['run_id'] == before['run_id']:
            raise RuntimeError('Expected a fresh comparison run')
        after = step_starts(fresh)
        kept, invalidated = [], initial
    else:
        args = dict(
            expected_version=before['version'],
            expected_checkpoint=before['checkpoint_id'],
            workflow=replacement,
            layout={'positions': {}},
        )
        preview = preview_paused_edit(folder, **args)
        kept = preview['retained_steps']
        invalidated = preview['invalidated_steps']
        receipt = edit_paused_workflow(
            folder, **args, preview_digest=preview['preview_digest'], request_id=str(uuid4())
        )
        done, same = runner.resume_workflow(
            folder, expected_checkpoint=receipt['checkpoint_id'], expected_version=receipt['version']
        )
        events = step_starts(same)
        if (
            done['run_id'] != before['run_id']
            or events[: len(initial)] != initial
            or [rev['method'] for rev in done['plan_revisions']] != ['manual_edit']
        ):
            raise RuntimeError('The execution did not follow the reviewed checkpoint')
        after = events[len(initial) :]
        if Counter(preview['pending_steps']) != Counter(after):
            raise RuntimeError('Preview and actual dispatch disagree')
    if any(before['outputs'][key] != done['outputs'][key] for key in kept):
        raise RuntimeError('A retained output changed')
    if (
        Counter(initial) != Counter(kept + invalidated)
        or set(kept) & set(after)
        or set(initial) & set(after) != set(invalidated)
        or Counter(kept + after) != Counter(done['outputs'].keys())
    ):
        raise RuntimeError('A preserved step was replayed or an affected step was missed')
    if done['runtime']['model_calls'] or score(fixture, work, done) != 'correct':
        raise RuntimeError('Invalid local result after the review')
    return {
        'domain': domain,
        'case': case,
        'timing': timing,
        'target': target,
        'stop': stop,
        'before': initial,
        'retained': kept,
        'repeated': invalidated,
        'after': after,
        'starts': len(initial) + len(after),
        'outcome': 'correct',
        'model_calls': 0,
        'same_run': before['run_id'] == done['run_id'],
        'output_sha256': done['outputs']['publish']['sha256'],
    }


def summarize_reviews(rows):
    totals = {}
    for domain in DOMAINS:
        for case in PLAN_ISSUES:
            group = [r for r in rows if (r['domain'], r['case']) == (domain, case)]
            if (
                Counter(r['timing'] for r in group) != Counter(TIMINGS)
                or len({r['output_sha256'] for r in group}) != 1
            ):
                raise ValueError('Missing comparison or different outputs')
    for timing in TIMINGS:
        subset = [r for r in rows if r['timing'] == timing]
        totals[timing] = {
            'trials': len(subset),
            'correct': sum(r['outcome'] == 'correct' for r in subset),
            'steps': sum(r['starts'] for r in subset),
            'repeated': sum(len(r['repeated']) for r in subset),
            'retained': sum(len(r['retained']) for r in subset),
            'in_place': sum(r['same_run'] for r in subset),
            'model_calls': sum(r['model_calls'] for r in subset),
        }
    return totals


def main():
    base = PROJECT_ROOT / '.runtime/orchestration-study' / str(uuid4())
    base.mkdir(parents=True)
    print(base, flush=True)
    rows = []
    for domain in DOMAINS:
        for case in PLAN_ISSUES:
            for timing in TIMINGS:
                item = review_case(base, domain, case, timing)
                rows.append(item)
                print(domain, case, timing, item['starts'], flush=True)
    summary = summarize_reviews(rows)
    result = {'mode': 'offline', 'reviewer': 'scripted', 'results': summary, 'trials': rows}
    (base / 'review.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
    print(summary)
    print(base / 'review.json')


if __name__ == '__main__':
    main()
