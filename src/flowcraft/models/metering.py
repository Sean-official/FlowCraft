"""Local model attempt receipts. Inputs and provider response bodies stay in memory."""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import re
import sqlite3
from time import monotonic

from flowcraft.models.gateway import ModelError, public_model_id, public_usage


LOGGER = logging.getLogger(__name__)


def public_metrics(value):
    raw = value if isinstance(value, dict) else {}
    metrics = {'usage': public_usage(raw.get('usage'))}
    for key in ('provider', 'model_role', 'requested_model', 'response_model', 'reasoning_effort'):
        if safe := public_model_id(raw.get(key)):
            metrics[key] = safe
    for key in ('duration_ms', 'first_event_ms', 'max_event_gap_ms'):
        if type(raw.get(key)) is int and raw[key] >= 0:
            metrics[key] = raw[key]
    if isinstance(raw.get('request_id'), str) and re.fullmatch(r'req_[A-Za-z0-9]{1,64}', raw['request_id']):
        metrics['request_id'] = raw['request_id']
    return metrics


def call_json(gateway, prompt, *, record, role, template, schema_version, **options):
    """Count one gateway attempt independently of the host's action and replay ledger."""
    schema = options.get('schema')
    schema_hash = sha256(json.dumps(schema, sort_keys=True, separators=(',', ':')).encode()).hexdigest() if schema else None
    started = monotonic()

    def save(raw, result):
        metrics = public_metrics(raw)
        usage = metrics['usage']
        details = usage.get('input_tokens_details', {})
        receipt = {
            'role': role, 'template': template, 'schema_version': schema_version, 'schema_sha256': schema_hash,
            'requested_model': metrics.get('requested_model') or public_model_id(
                getattr(getattr(gateway, 'settings', None), 'model', None)),
            'response_model': metrics.get('response_model'),
            'provider': metrics.get('provider'), 'reasoning_effort': metrics.get('reasoning_effort'),
            'duration_ms': metrics.get('duration_ms', round((monotonic() - started) * 1000)),
            'input_tokens': usage.get('input_tokens'), 'output_tokens': usage.get('output_tokens'),
            'total_tokens': usage.get('total_tokens'), 'cache_read_tokens': details.get('cached_tokens'),
            'cache_write_tokens': details.get('cache_write_tokens'), 'result': result,
        }
        try:
            if record is None:
                LOGGER.info('Model attempt %s', receipt)
            else:
                record(receipt)
        except (OSError, sqlite3.Error):
            # A statistics write cannot change the provider outcome or the execution ledger.
            LOGGER.warning('Could not save model attempt statistics for %s', template)
        return metrics

    try:
        answer, metrics = gateway.complete_json(prompt, **options)
    except ModelError as error:
        save(error.metrics, error.diagnostic.kind if error.diagnostic else 'outcome_unknown')
        raise
    except Exception:
        save(None, 'outcome_unknown')
        raise
    return answer, save(metrics, 'completed')


def insert_model_call(db, request_id, metrics, *, step_id=None):
    db.execute('CREATE TABLE IF NOT EXISTS model_call_metrics '
               '(request_id TEXT NOT NULL, step_id TEXT, metrics TEXT NOT NULL)')
    db.execute('INSERT INTO model_call_metrics VALUES (?,?,?)', (request_id, step_id, json.dumps(metrics)))


def append_model_call(path, request_id, metrics):
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        insert_model_call(db, request_id, metrics)


def append_planning_outcome(path, request_id, *, project_id, mode, result, response_shape=None,
                            issue_code=None, stage=None, rule=None):
    """Store the host's planning decision alongside its independently metered attempt."""
    try:
        with closing(sqlite3.connect(path, timeout=10)) as db, db:
            db.execute('CREATE TABLE IF NOT EXISTS planning_outcomes ('
                       'request_id TEXT PRIMARY KEY, project_id TEXT, recorded_utc TEXT NOT NULL, '
                       'mode TEXT NOT NULL, result TEXT NOT NULL, response_shape TEXT, '
                       'issue_code TEXT, stage TEXT, rule TEXT)')
            db.execute('INSERT INTO planning_outcomes VALUES (?,?,?,?,?,?,?,?,?)',
                       (request_id, project_id, datetime.now(timezone.utc).isoformat(), mode, result,
                        response_shape, issue_code, stage, rule))
    except (OSError, sqlite3.Error):
        LOGGER.warning('Could not save planning outcome statistics')


def read_model_calls(db, request_id=None):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'model_call_metrics'").fetchone():
        return []
    if request_id is None:
        rows = db.execute('SELECT request_id, step_id, metrics FROM model_call_metrics ORDER BY rowid')
    else:
        rows = db.execute('SELECT request_id, step_id, metrics FROM model_call_metrics WHERE request_id = ? ORDER BY rowid',
                          (request_id,))
    return [{'request_id': key, 'step_id': step, **json.loads(metrics)} for key, step, metrics in rows]
