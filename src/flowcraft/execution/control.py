"""Durable run limits, cancellation, request identities and owned-executor lifecycle."""
from contextlib import contextmanager,closing
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from flowcraft.execution.file_policy import Conflict, Denied, ReplayBlocked
from flowcraft.execution.failures import tagged
from flowcraft.models.metering import insert_model_call, read_model_calls


def control_directory(runs_root):
    root=Path(runs_root)
    return root.parent/(root.name+'-control')


class RunCancelled(RuntimeError):
    pass


class BudgetExceeded(RuntimeError):
    pass


def _unsent_connection_failure(info):
    return (info['kind'] == 'not_sent' and info['stage'] == 'connect'
            and info['code'] in {'MODEL_CONNECTION', 'MODEL_TIMEOUT'})


def _stopped_unsent_model(db, node):
    row = db.execute("SELECT value FROM settings WHERE key=? AND EXISTS("
                     "SELECT 1 FROM models WHERE id=? AND state='FAILED' AND actual=0)",
                     (f'content_model_failure:{node}', node)).fetchone()
    return row is not None and _unsent_connection_failure(json.loads(row['value']))


_ARCHIVED_MODEL_REQUEST = 'content-retry-original:'
_MODEL_RETRY_APPROVAL = 'content_model_retry:'


def _model_budget_usage(db):
    # Each separately approved attempt uses the step's reservation. Archived attempts
    # remain counted in the usage report.
    return db.execute('SELECT COUNT(*),COALESCE(SUM(COALESCE(actual,reserved)),0) FROM models WHERE id NOT GLOB ?',
                      (_ARCHIVED_MODEL_REQUEST + '*',)).fetchone()


def _unknown_model_for_retry(db, node):
    return db.execute("SELECT reserved FROM models WHERE id=? AND state IN ('IN_FLIGHT','UNKNOWN') AND result IS NULL",
                      (node,)).fetchone()


class Budget(BaseModel):
    model_config = ConfigDict(frozen=True,extra='forbid')
    max_seconds: int = Field(default=600,ge=1,le=3600,strict=True)
    max_actions: int = Field(default=64,ge=1,le=128,strict=True)
    max_model_calls: int = Field(default=4,ge=0,le=64,strict=True)
    max_tokens: int = Field(default=16384,ge=0,le=131072,strict=True)


DEFAULT_GOAL_BUDGET = Budget(max_model_calls=8, max_tokens=48000)
DEFAULT_BROWSER_CU_BUDGET = Budget(max_model_calls=48, max_tokens=131072)
DEFAULT_DESKTOP_CU_BUDGET = Budget(max_model_calls=24, max_tokens=110000)


class RunOptions(BaseModel):
    model_config = ConfigDict(frozen=True,extra='forbid')
    execution: Literal['background'] = 'background'
    budget: Budget = Field(default_factory=Budget)
    force_owned_office_cleanup: bool = Field(default=True,strict=True)


def _retired_execution():
    return tagged(Denied('Historical execution settings are retired; create a new background run'),
                  'FOREGROUND_RETIRED')


class RuntimeControl:
    def __init__(self, run_dir, options=None, *, create=True):
        self.directory = Path(run_dir)
        self.path = self.directory/'runtime.sqlite3'
        if create:
            with self.db() as db:
                db.executescript('''
                  CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY,value TEXT NOT NULL);
                  CREATE TABLE IF NOT EXISTS actions (id TEXT PRIMARY KEY);
                  CREATE TABLE IF NOT EXISTS models (id TEXT PRIMARY KEY,state TEXT,reserved INTEGER,actual INTEGER,result TEXT);
                ''')
                db.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',('options',(options or RunOptions()).model_dump_json()))
                db.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',('started',str(time.time())))
        elif not self.path.is_file():
            raise FileNotFoundError(self.path)
        raw = self.setting('options')
        saved = json.loads(raw) if raw is not None else {}
        if not isinstance(saved, dict):
            raise ValueError('Saved execution settings must be an object')
        if saved.get('execution') != 'background':
            # Old settings can still display their budget and record cancellation.
            self.execution = 'legacy'
            self.options = RunOptions(budget=saved.get('budget', {}),force_owned_office_cleanup=False)
        else:
            # New defaults are not retroactive grants to persisted runs.
            saved.setdefault('force_owned_office_cleanup',False)
            self.options = RunOptions.model_validate(saved)
            self.execution = self.options.execution

    @classmethod
    def for_execution(cls, run_dir):
        try:
            control = cls(run_dir, create=False)
        except FileNotFoundError:
            raise _retired_execution() from None
        except (sqlite3.Error, ValueError):
            raise Conflict('Saved execution settings are unreadable') from None
        control.require_background()
        return control

    def require_background(self):
        if self.execution != 'background':
            raise _retired_execution()

    @contextmanager
    def db(self, *, read_only=False):
        location = self.path.resolve().as_uri() + '?mode=ro' if read_only else self.path
        db = sqlite3.connect(location, timeout=10, uri=read_only)
        db.row_factory = sqlite3.Row
        if not read_only:
            db.execute('PRAGMA synchronous=FULL')
        try:
            with db:
                yield db
        finally:
            db.close()

    def setting(self, key):
        with self.db(read_only=True) as db:
            row = db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
        return row['value'] if row else None

    def cancel(self):
        with self.db() as db:
            db.execute('INSERT OR IGNORE INTO settings VALUES(?,?)',('cancelled',str(time.time())))
        desktop=self.setting('desktop')
        if desktop:
            from flowcraft.paths import PROJECT_ROOT
            directory=Path(desktop).resolve()
            if directory.parent==(PROJECT_ROOT/'.runtime/desktop').resolve() and directory.is_dir():
                (directory/'stop.flag').write_text('stop',encoding='utf-8')

    def manual_pause_checkpoint(self):
        saved = self.setting('manual_pause')
        return json.loads(saved)['checkpoint_id'] if saved else None

    def configure_breakpoints(self, steps):
        if steps:
            with self.db() as db:
                db.execute("INSERT INTO settings VALUES('pause_before',?)", (json.dumps(steps),))

    def breakpoint_report(self):
        with self.db(read_only=True) as db:
            settings = dict(db.execute("SELECT key,value FROM settings "
                                       "WHERE key IN ('pause_before','manual_pause','invalidated_breakpoints')"))
        pause = json.loads(settings.get('manual_pause', '{}'))
        return {'pause_before': json.loads(settings.get('pause_before', '[]')),
                **({'goal_review': pause['goal_review']} if 'goal_review' in pause else {}),
                'paused_before': pause.get('paused_before'),
                'invalidated_breakpoints': json.loads(settings.get('invalidated_breakpoints', '[]'))}

    def open_manual_pause_window(self, *, checkpoint_id=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            elapsed = self._check_elapsed(db)
            row = db.execute("SELECT value FROM settings WHERE key='manual_pause'").fetchone()
            saved_checkpoint = json.loads(row['value'])['checkpoint_id'] if row else None
            if saved_checkpoint != checkpoint_id:
                raise Conflict('The paused checkpoint changed; refresh before continuing')
            if row:
                db.execute("UPDATE settings SET value=? WHERE key='started'", (str(time.time() - elapsed),))
                db.execute("DELETE FROM settings WHERE key='manual_pause'")
            db.execute("DELETE FROM settings WHERE key='pause_requested'")
            db.execute("INSERT OR IGNORE INTO settings VALUES('manual_pause_window','1')")

    def close_manual_pause_window(self):
        with self.db() as db:
            db.execute("DELETE FROM settings WHERE key IN ('manual_pause_window','pause_requested')")

    def request_manual_pause(self, request_id, *, live):
        receipt = f'manual_pause_request:{request_id}' if request_id else None
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if receipt and db.execute('SELECT 1 FROM settings WHERE key=?', (receipt,)).fetchone():
                return
            settings = dict(db.execute("SELECT key,value FROM settings "
                                       "WHERE key IN ('cancelled','manual_pause','manual_pause_window')"))
            if 'cancelled' in settings or ('manual_pause' not in settings
                                           and (not live or 'manual_pause_window' not in settings)):
                raise Conflict('The workflow is not running at a pausable stage')
            if 'manual_pause' not in settings:
                db.execute("INSERT OR IGNORE INTO settings VALUES('pause_requested','1')")
            if receipt:
                db.execute('INSERT INTO settings VALUES(?,?)', (receipt, '1'))

    def record_manual_pause(self, checkpoint_id, *, paused_before=None, goal_review=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            paused_at = time.time()
            self._check_elapsed(db, stopped_at=paused_at)
            value = {'checkpoint_id': checkpoint_id, 'paused_at': paused_at}
            if goal_review:
                value['goal_review'] = goal_review
            if paused_before is not None:
                row = db.execute("SELECT value FROM settings WHERE key='pause_before'").fetchone()
                remaining = json.loads(row['value']) if row else []
                if paused_before not in remaining:
                    raise Conflict('The execution breakpoint changed before it was reached')
                remaining.remove(paused_before)
                db.execute("UPDATE settings SET value=? WHERE key='pause_before'", (json.dumps(remaining),))
                value['paused_before'] = paused_before
            db.execute("INSERT INTO settings VALUES('manual_pause',?)", (json.dumps(value),))
            db.execute("DELETE FROM settings WHERE key IN ('manual_pause_window','pause_requested')")

    def rebind_manual_pause(self, old_checkpoint_id, new_checkpoint_id, *, invalidated_breakpoints=()):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            settings = dict(db.execute("SELECT key,value FROM settings WHERE key IN "
                                       "('manual_pause','cancelled','pause_before','invalidated_breakpoints')"))
            value = json.loads(settings.get('manual_pause', '{}'))
            if (not value or not new_checkpoint_id or value.get('checkpoint_id') != old_checkpoint_id
                    or 'cancelled' in settings):
                raise Conflict('The paused checkpoint changed or the run was cancelled')
            if invalidated_breakpoints:
                remaining = json.loads(settings.get('pause_before', '[]'))
                paused_before = value.get('paused_before')
                scheduled = set(remaining)
                if paused_before is not None:
                    scheduled.add(paused_before)
                if not set(invalidated_breakpoints) <= scheduled:
                    raise Conflict('The execution breakpoints changed before the edit was applied')
                if paused_before in invalidated_breakpoints:
                    value.pop('paused_before')
                remaining = [step for step in remaining if step not in invalidated_breakpoints]
                invalidated = json.loads(settings.get('invalidated_breakpoints', '[]'))
                invalidated.extend(invalidated_breakpoints)
                db.execute("UPDATE settings SET value=? WHERE key='pause_before'", (json.dumps(remaining),))
                db.execute("INSERT OR REPLACE INTO settings VALUES('invalidated_breakpoints',?)",
                           (json.dumps(invalidated),))
            value['checkpoint_id'] = new_checkpoint_id
            value.pop('goal_review', None)
            db.execute("UPDATE settings SET value=? WHERE key='manual_pause'", (json.dumps(value),))

    def register_desktop(self,directory):
        from flowcraft.paths import PROJECT_ROOT
        directory=Path(directory).resolve()
        if directory.parent!=(PROJECT_ROOT/'.runtime/desktop').resolve():
            raise Conflict('Desktop session is not owned by FlowCraft')
        with self.db() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('desktop',str(directory)))
        self.check()

    def check(self):
        with self.db(read_only=True) as db:
            self._check_elapsed(db)

    def _check_elapsed(self, db, *, stopped_at=None):
        settings = dict(db.execute("SELECT key,value FROM settings "
                                   "WHERE key IN ('started','cancelled','model_paused_at','manual_pause')"))
        if settings.get('cancelled'):
            raise RunCancelled('Operator cancelled this workflow; completed effects are retained')
        self.require_background()
        started, now = float(settings['started']), time.time()
        if 'model_paused_at' in settings:
            stopped_at = float(settings['model_paused_at'])
        elif 'manual_pause' in settings:
            stopped_at = float(json.loads(settings['manual_pause'])['paused_at'])
        elif stopped_at is None or not started <= stopped_at <= now:
            stopped_at = now
        elapsed = max(0.0, stopped_at - started)
        if elapsed >= self.options.budget.max_seconds:
            raise BudgetExceeded('Workflow execution time limit is exhausted')
        return elapsed

    def action(self, node):
        self.check()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM actions WHERE id=?',(node,)).fetchone():
                return
            if db.execute('SELECT COUNT(*) FROM actions').fetchone()[0] >= self.options.budget.max_actions:
                raise BudgetExceeded('Workflow action budget is exhausted')
            db.execute('INSERT INTO actions VALUES(?)',(node,))

    def begin_model(self, node, input_token_bound, desired_output=2048, *, available=True, retry_not_sent=False):
        self.check()
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM models WHERE id=?',(node,)).fetchone()
            if existing:
                if existing['state'] == 'VERIFIED':
                    return json.loads(existing['result']), 0
                if existing['state'] == 'FAILED':
                    from flowcraft.models.gateway import ModelError
                    raise ModelError('This model request completed without a usable result')
                if not retry_not_sent or existing['state'] != 'NOT_SENT':
                    raise ReplayBlocked('A previous model request has an unconfirmed outcome; no automatic paid replay')
            if not available:
                from flowcraft.models.gateway import ModelError
                raise ModelError('The model gateway is not configured in the local environment')
            if existing:
                output = min(desired_output, existing['reserved'] - input_token_bound)
                if output < 128:
                    raise BudgetExceeded('The reserved budget no longer covers the model request')
                db.execute("UPDATE models SET state='IN_FLIGHT',actual=NULL WHERE id=?", (node,))
                return None, output
            count, tokens = _model_budget_usage(db)
            limits = self.options.budget
            output = min(desired_output,limits.max_tokens-tokens-input_token_bound)
            if count >= limits.max_model_calls or output < 128:
                raise BudgetExceeded('Workflow model-call or token budget is exhausted')
            db.execute('INSERT INTO models VALUES(?,?,?,?,?)',(node,'IN_FLIGHT',input_token_bound+output,None,None))
        return None, output

    def complete_model(self, node, metrics, result):
        usage = metrics.get('usage',{})
        total = usage.get('total_tokens')
        if type(total) is not int or total < 0:
            total = None  # Keep the conservative reservation when usage is unavailable.
        state = 'FAILED' if result is None else 'VERIFIED'
        with self.db() as db:
            db.execute('UPDATE models SET state=?,actual=?,result=? WHERE id=?',
                       (state,total,json.dumps(result),node))
        with self.db(read_only=True) as db:
            _, tokens = _model_budget_usage(db)
        if tokens > self.options.budget.max_tokens:
            raise BudgetExceeded('Reported model usage exceeded the reserved budget')

    def record_model_call(self, request_id, metrics):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT value FROM settings WHERE key='active_workflow_step'").fetchone()
            insert_model_call(db, request_id, metrics, step_id=row['value'] if row else None)

    def model_call_metrics(self, request_id=None):
        with self.db(read_only=True) as db:
            return read_model_calls(db, request_id)

    def stop_unsent_model(self, node):
        with self.db() as db:
            db.execute("UPDATE models SET state='FAILED',actual=0 WHERE id=? AND state='IN_FLIGHT'", (node,))

    def record_content_model_failure(self, node, diagnostic, *, usage=None):
        key = f'content_model_failure:{node}'
        info = {key: value for key, value in asdict(diagnostic).items() if value is not None}
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            attempt = json.loads(previous['value'])['attempt'] + 1 if previous else 1
            retry = attempt == 1 and _unsent_connection_failure(info)
            state = 'NOT_SENT' if retry else 'UNKNOWN' if diagnostic.kind == 'outcome_unknown' else 'FAILED'
            actual = 0 if diagnostic.kind == 'not_sent' else (usage or {}).get('total_tokens')
            if type(actual) is not int or actual < 0:
                actual = None
            updated = db.execute("UPDATE models SET state=?,actual=? WHERE id=? AND state='IN_FLIGHT'",
                                 (state, actual, node))
            if updated.rowcount != 1:
                raise Conflict('Model request intent no longer matches its diagnostic')
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, json.dumps({**info, 'attempt': attempt})))
            if state == 'FAILED' and _unsent_connection_failure(info):
                db.execute("INSERT OR REPLACE INTO settings VALUES('model_paused_at',?)", (str(time.time()),))
        if actual is not None:
            with self.db(read_only=True) as db:
                _, tokens = _model_budget_usage(db)
            if tokens > self.options.budget.max_tokens:
                raise BudgetExceeded('Reported model usage exceeded the reserved budget')
        return retry

    def content_model_failure(self, node):
        with self.db(read_only=True) as db:
            row = db.execute("SELECT value FROM settings WHERE key=? AND EXISTS("
                             "SELECT 1 FROM models WHERE id=? AND state IN ('FAILED','UNKNOWN'))",
                             (f'content_model_failure:{node}', node)).fetchone()
            return {**json.loads(row['value']), 'node_id': node} if row else None

    def can_continue_unsent_model(self, node, *, stopped_at=None):
        with self.db(read_only=True) as db:
            if not _stopped_unsent_model(db, node):
                return False
            try:
                self._check_elapsed(db, stopped_at=stopped_at)
            except (BudgetExceeded, Denied, RunCancelled):
                return False
            return True

    def allow_unsent_model_continuation(self, node, *, stopped_at=None):
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            if not _stopped_unsent_model(db, node):
                raise Conflict('The original model request is not confirmed unsent')
            elapsed = self._check_elapsed(db, stopped_at=stopped_at)
            # Restart the clock with the time already spent, in the same transaction as rearming the request.
            db.execute("UPDATE settings SET value=? WHERE key='started'", (str(time.time() - elapsed),))
            db.execute("DELETE FROM settings WHERE key='model_paused_at'")
            db.execute("UPDATE models SET state='NOT_SENT' WHERE id=?", (node,))

    def can_retry_unknown_content_model(self, node, *, stopped_at=None):
        with self.db(read_only=True) as db:
            if _unknown_model_for_retry(db, node) is None:
                return False
            try:
                self._check_elapsed(db, stopped_at=stopped_at)
            except (BudgetExceeded, Denied, RunCancelled):
                return False
            return True

    def allow_unknown_content_model_retry(self, node, decision_id, *, expected_model_calls, stopped_at=None):
        decision_id = str(uuid.UUID(decision_id))
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            model_calls = db.execute('SELECT COUNT(*) FROM models').fetchone()[0]
            if type(expected_model_calls) is not int or model_calls != expected_model_calls:
                raise Conflict('The stopped model request has changed')
            # Historical approvals used a step-keyed setting. Both formats record the same decision ID.
            if db.execute("SELECT 1 FROM settings WHERE key GLOB ? AND json_extract(value,'$.request_id')=?",
                          (_MODEL_RETRY_APPROVAL + '*', decision_id)).fetchone():
                raise Conflict('This model retry confirmation has already been used')
            previous = _unknown_model_for_retry(db, node)
            if previous is None:
                raise Conflict('The stopped model request is no longer eligible for an extra attempt')
            elapsed = self._check_elapsed(db, stopped_at=stopped_at)
            key = f'content_model_failure:{node}'
            failure = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
            archived = f'{_ARCHIVED_MODEL_REQUEST}{node}:{decision_id}'
            approval = {'request_id': decision_id, 'node_id': node, 'archived_request': archived,
                        'previous_failure': json.loads(failure['value']) if failure else None}
            db.execute('INSERT INTO settings VALUES(?,?)', (_MODEL_RETRY_APPROVAL + decision_id, json.dumps(approval)))
            db.execute('UPDATE models SET id=? WHERE id=?', (archived, node))
            db.execute('INSERT INTO models VALUES(?,?,?,?,?)', (node, 'NOT_SENT', previous['reserved'], 0, None))
            db.execute('DELETE FROM settings WHERE key=?', (key,))
            db.execute("UPDATE settings SET value=? WHERE key='started'", (str(time.time() - elapsed),))
            db.execute("DELETE FROM settings WHERE key='model_paused_at'")

    def has_unconfirmed_model_request(self, node):
        with self.db(read_only=True) as db:
            return db.execute("SELECT 1 FROM models WHERE id=? AND state IN ('IN_FLIGHT','UNKNOWN')",
                              (node,)).fetchone() is not None

    def summary(self):
        with self.db(read_only=True) as db:
            actions = db.execute('SELECT COUNT(*) FROM actions').fetchone()[0]
            calls,tokens = db.execute('SELECT COUNT(*),COALESCE(SUM(COALESCE(actual,reserved)),0) FROM models').fetchone()
        return {'limits':self.options.budget.model_dump(),'actions':actions,'model_calls':calls,
                'tokens_charged':tokens,'cancel_requested':bool(self.setting('cancelled')),
                'execution':self.execution}

    def register_worker(self, process, module, *, session_id=None):
        if session_id is not None:
            if module!='flowcraft.isolated_notepad' or not isinstance(session_id,str):
                raise Conflict('Only an isolated Notepad worker can register a desktop session')
            try:
                session_id=str(uuid.UUID(session_id))
            except (ValueError,TypeError,AttributeError):
                raise Conflict('Desktop session must be a UUID') from None
        import psutil
        owner = psutil.Process(os.getpid())
        child = psutil.Process(process.pid)
        info = {'pid':process.pid,'created':child.create_time(),'owner_pid':owner.pid,
                'owner_created':owner.create_time(),'module':module}
        if module=='flowcraft.office_adapter':
            args=child.cmdline()
            if '-m' not in args or args[args.index('-m')+1]!=module or '--cache' not in args:
                raise Conflict('Office worker command does not match its registration')
            from flowcraft.applications.office.private_worker import _request
            cache=Path(args[args.index('--cache')+1]).absolute()
            request=_request(cache)
            if (request['run_directory']!=str(self.directory.resolve())
                    or request['owner']!={'pid':owner.pid,'created':owner.create_time()}
                    or cache.parent.name!=self.directory.name):
                raise Conflict('Office worker cache belongs to another run or owner')
            info['cache_directory']=str(cache)
        if session_id is not None:
            info['session_id']=session_id
        directory = control_directory(self.directory.parent)/'workers'
        directory.mkdir(parents=True,exist_ok=True)
        try:
            record = (directory/f'{process.pid}.json').open('x', encoding='utf-8')
        except FileExistsError:
            record = (directory/f'{process.pid}-{uuid.uuid4().hex}.json').open('x', encoding='utf-8')
        # A crash during registration leaves even an incomplete record visible to reconciliation.
        with record:
            json.dump(info, record)
            record.flush()
            os.fsync(record.fileno())

    def register_publication(self, proposal):
        """Index durable ledgers, so new run/action IDs cannot evade an unknown target write."""
        directory=control_directory(self.directory.parent)
        directory.mkdir(parents=True,exist_ok=True)
        def resource_key(item):
            return item.target if item.capability == 'calendar.submit' else os.path.normcase(str(Path(item.target).resolve()))
        resource=resource_key(proposal)
        with closing(sqlite3.connect(directory/'publications.sqlite3',timeout=10)) as db,db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE IF NOT EXISTS publications (resource TEXT,run_dir TEXT,node TEXT,PRIMARY KEY(run_dir,node))')
            db.execute('CREATE INDEX IF NOT EXISTS publication_resource ON publications(resource)')
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS moved_sources (resource TEXT, run_dir TEXT, node TEXT, PRIMARY KEY(run_dir,node))')
            db.execute('CREATE INDEX IF NOT EXISTS moved_source_resource ON moved_sources(resource)')
            db.execute('CREATE TABLE IF NOT EXISTS publication_metadata (key TEXT PRIMARY KEY,value TEXT)')
            if not db.execute("SELECT 1 FROM publication_metadata WHERE key='legacy_import'").fetchone():
                # Recover the index from old action ledgers as well; upgrading must not erase unknown writes.
                from flowcraft.execution.file_policy import CopyProposal
                for ledger in self.directory.parent.glob('*/actions.sqlite3'):
                    try:
                        with closing(sqlite3.connect(ledger.resolve().as_uri()+'?mode=ro',uri=True)) as old:
                            pending=old.execute("SELECT proposal FROM actions WHERE state IN ('IN_FLIGHT','UNKNOWN')").fetchall()
                        for (raw,) in pending:
                            saved=CopyProposal.model_validate_json(raw)
                            old_resource=resource_key(saved)
                            db.execute('INSERT OR IGNORE INTO publications VALUES(?,?,?)',
                                       (old_resource,str(ledger.parent.resolve()),saved.action_id))
                            if saved.capability == 'file.move' and '/move/' in saved.action_id:
                                db.execute('INSERT OR IGNORE INTO moved_sources VALUES(?,?,?)',
                                           (os.path.normcase(str(Path(saved.source).resolve())), str(ledger.parent.resolve()), saved.action_id))
                    except (sqlite3.Error,ValueError,OSError):
                        raise ReplayBlocked('Historical action ledgers need reconciliation before new publications') from None
                db.execute('INSERT INTO publication_metadata VALUES(?,?)',('legacy_import','1'))
            resources = [resource]
            if proposal.capability == 'file.move' and '/move/' in proposal.action_id:
                source_resource = os.path.normcase(str(Path(proposal.source).resolve()))
                resources.append(source_resource)
                db.execute('INSERT OR IGNORE INTO moved_sources VALUES(?,?,?)',
                           (source_resource, str(self.directory.resolve()), proposal.action_id))
                saved_source = db.execute('SELECT resource FROM moved_sources WHERE run_dir=? AND node=?',
                                          (str(self.directory.resolve()), proposal.action_id)).fetchone()[0]
                if saved_source != source_resource:
                    raise Conflict('Logical move identity is bound to another source')
            rows = set()
            for key in resources:
                rows.update(db.execute('SELECT run_dir,node FROM publications WHERE resource=? UNION '
                                       'SELECT run_dir,node FROM moved_sources WHERE resource=?', (key, key)))
            for saved_dir,node in rows:
                if Path(saved_dir)==self.directory.resolve() and node==proposal.action_id:
                    continue
                ledger=Path(saved_dir)/'actions.sqlite3'
                if not ledger.exists():
                    raise ReplayBlocked('A previous target action lost its ledger; reconcile before writing')
                with closing(sqlite3.connect(ledger.resolve().as_uri()+'?mode=ro',uri=True)) as previous:
                    row=previous.execute('SELECT state FROM actions WHERE action_id=?',(node,)).fetchone()
                if row is None or row[0] in {'IN_FLIGHT','UNKNOWN'}:
                    raise ReplayBlocked('Another run has an unconfirmed write to this target; a new ID cannot replay it')
            db.execute('INSERT OR IGNORE INTO publications VALUES(?,?,?)',(resource,str(self.directory.resolve()),proposal.action_id))
            bound=db.execute('SELECT resource FROM publications WHERE run_dir=? AND node=?',
                             (str(self.directory.resolve()),proposal.action_id)).fetchone()[0]
            if bound!=resource:
                raise Conflict('Logical publication identity is bound to another target')


class RequestStore:
    def __init__(self, runs_root):
        self.path = control_directory(runs_root)/'requests.sqlite3'
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('CREATE TABLE IF NOT EXISTS requests (kind TEXT,id TEXT,digest TEXT,run_id TEXT,PRIMARY KEY(kind,id))')

    def lookup(self,kind,request_id,payload):
        digest=hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        with closing(sqlite3.connect(self.path,timeout=10)) as db:
            row=db.execute('SELECT digest,run_id FROM requests WHERE kind=? AND id=?',(kind,request_id)).fetchone()
        if row and row[0]!=digest:
            raise Conflict('Request identity is already bound to different parameters')
        return row[1] if row else None

    def bind(self, kind, request_id, payload, run_id=None):
        digest = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        with closing(sqlite3.connect(self.path,timeout=10)) as db,db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('BEGIN IMMEDIATE')
            previous = db.execute('SELECT digest,run_id FROM requests WHERE kind=? AND id=?',(kind,request_id)).fetchone()
            if previous:
                if previous[0] != digest:
                    raise Conflict('Request identity is already bound to different parameters')
                return previous[1], False
            run_id = run_id or str(uuid.uuid4())
            db.execute('INSERT INTO requests VALUES(?,?,?,?)',(kind,request_id,digest,run_id))
        return run_id, True


def cleanup_orphan_workers(runs_root):
    """Never terminate an editor: only exact registered Python worker identities qualify."""
    import psutil
    from flowcraft.execution.worker_registry import archive_released_worker
    for path in (control_directory(runs_root)/'workers').glob('*.json'):
        if archive_released_worker(path, runs_root):
            continue
        try:
            info = json.loads(path.read_text(encoding='utf-8'))
            if info['module'] not in {'flowcraft.isolated_notepad','flowcraft.office_adapter'}:
                continue
            session_id=info.get('session_id')
            if session_id is not None:
                if info['module']!='flowcraft.isolated_notepad' or not isinstance(session_id,str):
                    continue
                session_id=str(uuid.UUID(session_id))
            try:
                owner = psutil.Process(info['owner_pid'])
                if owner.create_time() == info['owner_created'] and owner.is_running():
                    continue
            except psutil.NoSuchProcess:
                pass
            try:
                child = psutil.Process(info['pid'])
                args = child.cmdline()
                if (child.create_time()!=info['created'] or '-m' not in args
                        or args[args.index('-m')+1]!=info['module']):
                    continue
                child.kill(); child.wait(timeout=5)
            except psutil.NoSuchProcess:
                # The helper can be gone while its owned application window
                # still holds the private Desktop open.
                pass
            if info['module']=='flowcraft.isolated_notepad' and session_id is not None:
                from flowcraft.applications.notepad.private_worker import recover_orphan_session
                recover_orphan_session(session_id)
            elif info['module']=='flowcraft.office_adapter' and info.get('cache_directory'):
                from flowcraft.applications.office.private_worker import _request,recover_orphan_office
                cache=Path(info['cache_directory']).absolute()
                request=_request(cache)
                if (request['owner']!={'pid':info['owner_pid'],'created':info['owner_created']}
                        or Path(request['run_directory'])!=Path(runs_root).resolve()/cache.parent.name):
                    continue
                if not recover_orphan_office(cache):
                    raise ReplayBlocked('Owned Office resources need review before another workflow')
        except (OSError,ValueError,KeyError,IndexError,TypeError,OverflowError,psutil.Error):
            continue


@contextmanager
def executor_lock(runs_root, *, read_only=False):
    directory = control_directory(runs_root)
    directory.mkdir(parents=True,exist_ok=True)
    with (directory/'.executor.lock').open('a+b') as file:
        if file.tell()==0:
            file.write(b'0'); file.flush()
        file.seek(0)
        owner = directory/'.executor-owner.json'
        if read_only:
            from flowcraft.execution.shared_lock import shared_executor_byte
            with shared_executor_byte(file):
                if not owner.exists() and not any((directory/'workers').glob('*.json')):
                    yield
                    return
            # A previous executor left work to reconcile. Perform that under the
            # original exclusive protocol before executing even a read-only graph.
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            raise Conflict('Another FlowCraft workflow owns the executor') from None
        owner.write_text(json.dumps({'pid':os.getpid(),'started':time.time()}),encoding='utf-8')
        try:
            cleanup_orphan_workers(runs_root)
            yield
        finally:
            from flowcraft.execution.worker_registry import archive_released_worker
            for registration in (directory/'workers').glob('*.json'):
                archive_released_worker(registration, runs_root)
            owner.unlink(missing_ok=True)
            file.seek(0)
            if os.name=='nt':
                msvcrt.locking(file.fileno(),msvcrt.LK_UNLCK,1)
            else:
                fcntl.flock(file,fcntl.LOCK_UN)
