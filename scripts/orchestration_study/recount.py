"""Optional audit of the paired, already scored trials used in the course report.

Read four small CSV tables and the 20 initial ToolMaze plan receipts in memory.
No archive member is extracted or executed.
"""

import argparse
import csv
import io
import json
from collections import Counter
from pathlib import Path
from zipfile import ZipFile

ARMS = ('react', 'static', 'adaptive')


def _read(archive, member):
    files = [entry for entry in archive.infolist() if entry.filename == member]
    if len(files) != 1 or files[0].file_size > 2_000_000:
        raise ValueError('Expected exactly one bounded report member')
    return archive.read(files[0]).decode('utf-8-sig')


def read_table(archive, member):
    return list(csv.DictReader(io.StringIO(_read(archive, member))))


def initial_plans(archive, trials):
    """Test a proposed fallback against the recorded paired trials, without logging model text."""
    prefix = 'toolmaze-repair/live/'
    roots = {
        name.split('/')[2] for name in archive.namelist() if name.startswith(prefix) and name.count('/') == 4
    }
    if len(roots) != 1:
        raise ValueError('Missing or mixed ToolMaze runs')
    root = prefix + roots.pop()
    empty = set()
    for trial in trials:
        if trial['arm'] != 'adaptive':
            continue
        key = trial['instance']
        value = json.loads(_read(archive, f'{root}/{key}_plan/response1.json'))['value']
        if not isinstance(value['actions'], list) or not isinstance(value['required'], list):
            raise ValueError('Malformed initial plan')
        if not value['actions']:
            if not value['required'] or value['done'] is not True:
                raise ValueError('Unexpected empty-plan signature')
            empty.add(key)
    for arm in ('static', 'adaptive'):
        stopped = {r['instance'] for r in trials if r['arm'] == arm and int(r['steps']) == 0}
        if stopped != empty:
            raise ValueError('Empty proposals and no-action trials differ')
    fallback = [r for r in trials if r['arm'] == 'react' and r['instance'] in empty]
    return {
        'nonempty_goals_no_actions': len(empty),
        'react_passes_on_these': sum(r['passed'] == 'True' for r in fallback),
    }


def audit(trials, requests, key, expected_tasks):
    shared_field, revision_field = (
        ('plan_calls', 'revisions') if key == 'instance' else ('shared_calls', 'repairs')
    )
    buckets = {a: [] for a in ARMS}
    observed = set()
    used = set()
    if len({r['cell'] for r in trials}) != len(trials) or {r['cell'] for r in trials} & {r[key] for r in trials}:
        raise ValueError('Non-unique trial identifiers')
    for trial in trials:
        arm, task = trial['arm'], trial[key]
        if (
            (arm, task) in observed
            or trial['passed'] not in {'True', 'False'}
            or trial.get('grader_error')
            or arm not in buckets
        ):
            raise ValueError('Unexpected duplicate, score or grader error')
        observed.add((arm, task))
        # One shared plan is attributed to each plan arm, but charged only once in total.
        own = [i for i, r in enumerate(requests) if r['key'] == trial['cell']]
        shared = [i for i, r in enumerate(requests) if arm != 'react' and r['key'] == task]
        if len(own) != int(trial['own_calls']) or len(shared) != int(trial[shared_field]):
            raise ValueError('Unexpected shared-plan attribution')
        indices = own + shared
        if len(indices) != int(trial['calls']) or sum(int(requests[i]['total_tokens']) for i in indices) != int(
            trial['tokens']
        ):
            raise ValueError('Request and trial accounting differ')
        used.update(indices)
        buckets[arm].append(trial)
    keys = [{row[key] for row in group} for group in buckets.values()]
    if len(used) != len(requests) or any(k != keys[0] or len(k) != expected_tasks for k in keys):
        raise ValueError('Unpaired tasks or unaccounted requests')
    labels = ('task', 'mode', 'public_hash') if key == 'instance' else ('apps',)
    if len({(r[key], *(r[label] for label in labels)) for r in trials}) != expected_tasks:
        raise ValueError('Paired conditions differ between strategies')
    if any(
        r.get('state', r.get('status')) != 'VERIFIED'
        or min(int(r['input_tokens']), int(r['output_tokens'])) < 0
        or int(r['total_tokens']) != int(r['input_tokens']) + int(r['output_tokens'])
        for r in requests
    ):
        raise ValueError('Metric receipt is not verified')
    wins = {arm: {r[key] for r in group if r['passed'] == 'True'} for arm, group in buckets.items()}
    patterns = Counter('+'.join(a for a in ARMS if k in wins[a]) or 'none' for k in keys[0])
    arms = {}
    for arm, group in buckets.items():
        failed = [r for r in group if r['passed'] == 'False']
        finished = sum(r['status'] == 'FINISHED' for r in group)
        finished_bad = sum(r['status'] == 'FINISHED' for r in failed)
        no_step = sum(int(r['steps']) == 0 and r['status'] != 'FINISHED' for r in failed)
        calls = sum(int(r['calls']) for r in group)
        tokens = sum(int(r['tokens']) for r in group)
        success = len(wins[arm])
        entry = {
            'passed': success,
            'finished': finished,
            'finished_but_failed': finished_bad,
            'not_finished_but_passed': success - (finished - finished_bad),
            'failed_before_step': no_step,
            'failed_midrun': len(failed) - no_step - finished_bad,
            'revisions': sum(int(r[revision_field]) for r in group),
            'calls': calls,
            'tokens': tokens,
            'tokens_per_success': round(tokens / success, 1) if success else None,
        }
        stratifier = 'mode' if key == 'instance' else 'apps'
        strata = {}
        for value in sorted({t[stratifier] for t in group}):
            chunk = [t for t in group if t[stratifier] == value]
            strata[value] = {'total': len(chunk), 'passed': sum(t['passed'] == 'True' for t in chunk)}
        entry['by_' + stratifier] = strata
        if key == 'instance':
            if any(r['mode'] not in {'P0', 'P2'} or r['hit'] not in {'True', 'False'} for r in group):
                raise ValueError('Unrecognized perturbation')
            faults = [r for r in group if r['mode'] == 'P2']
            hit = [r for r in faults if r['hit'] == 'True']
            entry['faults'] = {
                'total': len(faults),
                'hit': len(hit),
                'recovered': sum(r['passed'] == 'True' for r in hit),
            }
        arms[arm] = entry
    return {
        'scenarios': len(keys[0]),
        'passing_patterns': dict(sorted(patterns.items())),
        'best_observed': max(map(len, wins.values())),
        'union': len(set().union(*wins.values())),
        'receipts': len(requests),
        'distinct_request_tokens': sum(int(r['total_tokens']) for r in requests),
        'arms': arms,
    }


def recount(path):
    with ZipFile(path) as archive:
        result = {}
        for prefix, key, total in (('officebench-retest', 'key', 30), ('toolmaze-repair', 'instance', 20)):
            trials, requests = (
                read_table(archive, f'{prefix}/report/{name}.csv') for name in ('trials', 'requests')
            )
            result[prefix] = audit(trials, requests, key, total)
            if key == 'instance':
                result[prefix]['initial_plans'] = initial_plans(archive, trials)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    args = parser.parse_args()
    print(json.dumps(recount(args.archive), ensure_ascii=False, indent=2))
