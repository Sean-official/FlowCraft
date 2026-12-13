"""Operation intent and verified observations for one workflow run."""
from contextlib import closing, contextmanager
import json
import sqlite3

from flowcraft.execution.file_policy import ReplayBlocked


JOURNAL = 'goal-steps.sqlite3'


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


class GoalJournal:
    def __init__(self, directory):
        self.path = directory / JOURNAL
        with self.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS steps (
                  node TEXT, step INTEGER, operation TEXT, environment TEXT, state TEXT,
                  observation TEXT, PRIMARY KEY(node, step));
                CREATE TABLE IF NOT EXISTS deliveries (
                  node TEXT PRIMARY KEY, evidence TEXT, pending_action TEXT);
            ''')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path, timeout=10)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            yield db

    def observation(self, node, step, operation):
        with self.db() as db:
            row = db.execute('SELECT * FROM steps WHERE node=? AND step=?', (node, step)).fetchone()
        if row is None:
            return None
        if row['operation'] != operation or row['state'] in {'IN_FLIGHT', 'UNKNOWN'}:
            raise ReplayBlocked('A goal operation needs reconciliation before continuing')
        return json.loads(row['observation'])

    def begin(self, node, step, operation, environment):
        with self.db() as db:
            db.execute('INSERT INTO steps VALUES(?,?,?,?,?,NULL)',
                       (node, step, operation, environment, 'IN_FLIGHT'))

    def finish(self, node, step, observation):
        with self.db() as db:
            db.execute('UPDATE steps SET state=?,observation=? WHERE node=? AND step=?',
                       (observation['status'], encode(observation), node, step))

    def unknown(self, node, step):
        with self.db() as db:
            db.execute("UPDATE steps SET state='UNKNOWN' WHERE node=? AND step=?", (node, step))

    def delivery(self, node, evidence, input_sources):
        value = {'outputs': evidence, 'input_sources': input_sources}
        with self.db() as db:
            db.execute('INSERT INTO deliveries VALUES(?,?,NULL) ON CONFLICT(node) DO UPDATE SET evidence=excluded.evidence',
                       (node, encode(value)))

    def waiting(self, node, action):
        with self.db() as db:
            db.execute('UPDATE deliveries SET pending_action=? WHERE node=?', (action, node))


def pending_goal_action(run_dir, node):
    path = run_dir / JOURNAL
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
            row = db.execute('SELECT pending_action FROM deliveries WHERE node=?', (node,)).fetchone()
            return row[0] if row else None
    return None


def goal_evidence(run_dir):
    path = run_dir / JOURNAL
    if not path.is_file():
        return {}
    evidence = {}

    def node_evidence(node):
        return evidence.setdefault(node, {'observations': [], 'sources': {}, 'outputs': {}})

    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
        for node, step, operation, environment, status, raw in db.execute(
                'SELECT * FROM steps ORDER BY node, step'):
            data = json.loads(raw) if raw else {}
            sources = data.get('sources', {})
            observation = {'id': step, 'operation': operation, 'environment': environment,
                           'status': status, 'backend': data.get('backend'), 'sources': list(sources)}
            if 'route_reason' in data:
                observation['route_reason'] = data['route_reason']
            if 'failure' in data:
                observation['failure'] = data['failure']
            entry = node_evidence(node)
            entry['observations'].append(observation)
            entry['sources'].update(sources)
        for node, raw in db.execute('SELECT node, evidence FROM deliveries'):
            delivery = json.loads(raw)
            entry = node_evidence(node)
            entry['outputs'] = delivery['outputs']
            entry['sources'].update(delivery['input_sources'])
    return evidence


def goal_run_unconfirmed(run_dir):
    queries = {
        JOURNAL: "SELECT 1 FROM steps WHERE state IN ('IN_FLIGHT', 'UNKNOWN') LIMIT 1",
        'runtime.sqlite3': "SELECT 1 FROM models WHERE id GLOB '*-goal-model-*' AND state='IN_FLIGHT' LIMIT 1",
        'actions.sqlite3': "SELECT 1 FROM actions WHERE state IN ('IN_FLIGHT', 'UNKNOWN') LIMIT 1",
    }
    for name, query in queries.items():
        path = run_dir / name
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                if db.execute(query).fetchone() is not None:
                    return True
    return False
