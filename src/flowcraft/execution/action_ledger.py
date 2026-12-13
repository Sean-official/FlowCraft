"""Durable write intent and one-use approvals; no external-system transaction claim."""
import json
from pathlib import Path
import sqlite3
import time
import uuid
from contextlib import contextmanager

from flowcraft.execution.file_policy import ApprovalRequired, Conflict, CopyProposal, Denied, ReplayBlocked


class Ledger:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS actions (
                  run_id TEXT, action_id TEXT, digest TEXT NOT NULL, proposal TEXT NOT NULL,
                  state TEXT NOT NULL, backend TEXT, result TEXT, PRIMARY KEY(run_id, action_id));
                CREATE TABLE IF NOT EXISTS approvals (
                  id TEXT PRIMARY KEY, digest TEXT NOT NULL, allowed INTEGER NOT NULL,
                  expires REAL NOT NULL, consumed INTEGER NOT NULL DEFAULT 0, actor TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                  seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, action_id TEXT,
                  kind TEXT NOT NULL, details TEXT NOT NULL, timestamp REAL NOT NULL);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        try:
            with db:
                yield db
        finally:
            db.close()

    def event(self, p, kind, **details):
        with self.connect() as db:
            db.execute("INSERT INTO events(run_id,action_id,kind,details,timestamp) VALUES(?,?,?,?,?)",
                       (p.run_id, p.action_id, kind, json.dumps(details), time.time()))

    def state(self, p):
        with self.connect() as db:
            return db.execute("SELECT * FROM actions WHERE run_id=? AND action_id=?",
                              (p.run_id, p.action_id)).fetchone()

    def prepare(self, p: CopyProposal):
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO actions VALUES(?,?,?,?,?,?,?)",
                       (p.run_id, p.action_id, p.digest, p.model_dump_json(), "PREPARED", None, None))
            row = db.execute("SELECT digest FROM actions WHERE run_id=? AND action_id=?",
                             (p.run_id, p.action_id)).fetchone()
            if row["digest"] != p.digest:
                raise Conflict("Logical action ID was reused with different parameters")

    def get_proposal(self, run_id, action_id):
        with self.connect() as db:
            row = db.execute('SELECT proposal,digest FROM actions WHERE run_id=? AND action_id=?',
                             (run_id, action_id)).fetchone()
        if row is None:
            return None
        proposal = CopyProposal.model_validate_json(row['proposal'])
        if proposal.run_id != run_id or proposal.action_id != action_id or proposal.digest != row['digest']:
            raise Conflict('Persisted action identity does not match its digest')
        return proposal

    def latest_decision(self, p):
        with self.connect() as db:
            return db.execute('SELECT * FROM approvals WHERE digest=? ORDER BY rowid DESC LIMIT 1',
                              (p.digest,)).fetchone()

    def pending_move(self, run_id, node):
        prefix = node + '/move/'
        with self.connect() as db:
            row = db.execute("SELECT action_id FROM actions WHERE run_id=? AND substr(action_id,1,?)=? "
                             "AND state='PREPARED' ORDER BY rowid LIMIT 1", (run_id, len(prefix), prefix)).fetchone()
        return row['action_id'] if row else None

    def decision(self, approval_id):
        with self.connect() as db:
            return db.execute('SELECT * FROM approvals WHERE id=?', (approval_id,)).fetchone()

    def undecided_effects(self, run_id):
        with self.connect() as db:
            return db.execute("SELECT action_id,state FROM actions WHERE run_id=? AND state IN ('IN_FLIGHT','UNKNOWN')",
                              (run_id,)).fetchall()

    def decide(self, p, allowed: bool, *, actor: str, ttl_s=300, decision_id=None):
        self.prepare(p)
        approval = str(uuid.UUID(decision_id)) if decision_id else str(uuid.uuid4())
        with self.connect() as db:
            db.execute("INSERT OR IGNORE INTO approvals VALUES(?,?,?,?,?,?)",
                       (approval, p.digest, int(allowed), time.time() + ttl_s, 0, actor))
            saved = db.execute('SELECT digest,allowed,actor FROM approvals WHERE id=?', (approval,)).fetchone()
            if (saved['digest'], saved['allowed'], saved['actor']) != (p.digest, int(allowed), actor):
                raise Conflict('Decision ID was reused for a different action or choice')
        self.event(p, "approval_decided", allowed=allowed, actor=actor)
        return approval

    def claim(self, p, backend: str, approval_id: str | None):
        self.prepare(p)
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM actions WHERE run_id=? AND action_id=?",
                             (p.run_id, p.action_id)).fetchone()
            if row["state"] == "VERIFIED":
                return json.loads(row["result"])
            if row["state"] != "PREPARED":
                raise ReplayBlocked("Action may already have effects; reconcile it before continuing")
            if p.target_hash != "missing" or p.capability == 'file.move' and '/move/' in p.action_id:
                approval = db.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
                if approval is None:
                    raise ApprovalRequired("Changing an existing workspace file requires operator approval")
                if not approval["allowed"]:
                    raise Denied("Operator rejected this action")
                if (approval["digest"] != p.digest or approval["expires"] <= time.time()
                        or approval["consumed"]):
                    raise Denied("Approval is expired, consumed, or bound to another action")
                db.execute("UPDATE approvals SET consumed=1 WHERE id=?", (approval_id,))
            db.execute("UPDATE actions SET state='IN_FLIGHT',backend=? WHERE run_id=? AND action_id=?",
                       (backend, p.run_id, p.action_id))
        # The transaction has committed before the caller is allowed to write.
        return None

    def finish(self, p, state: str, result: dict):
        with self.connect() as db:
            db.execute("UPDATE actions SET state=?,result=? WHERE run_id=? AND action_id=?",
                       (state, json.dumps(result), p.run_id, p.action_id))
        self.event(p, state.lower(), **result)
