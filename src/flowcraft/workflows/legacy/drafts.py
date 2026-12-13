"""Draft revision storage for existing research entry points."""
from collections import Counter
from contextlib import closing,contextmanager
from datetime import datetime,timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from pydantic import Field,ValidationError
from flowcraft.execution.file_policy import Conflict
from flowcraft.models.schema import FrozenModel
from flowcraft.workflows.definition import GoalNodeSpec, workflow_format_error
from flowcraft.workflows.canvas_layout import CanvasLayout, checked_layout
from flowcraft.workflows.legacy.v3_editor import EditorSpec, checked_editor
from flowcraft.records import canonical, json_digest


class EditEvent(FrozenModel):
    id: uuid.UUID
    spec: EditorSpec|None = None
    layout: CanvasLayout|None = None
    active_ms: int = Field(default=0,ge=0,le=30000,strict=True)


class DraftRef(FrozenModel):
    draft_id: uuid.UUID
    revision: int = Field(ge=1,strict=True)


class SaveDraft(FrozenModel):
    request_id: uuid.UUID
    expected_revision: int = Field(ge=1,strict=True)
    expected_event_count: int | None = Field(default=None, ge=0, strict=True)
    events: tuple[EditEvent,...] = Field(min_length=1,max_length=64)


def semantic_diff(before,after):
    operations=[]
    if before.name!=after.name:
        operations.append({'kind':'workflow_rename'})
    if before.deliverables != after.deliverables:
        operations.append({'kind': 'deliverables_change'})
    old,new={n.id:n for n in before.nodes},{n.id:n for n in after.nodes}
    operations.extend({'kind':'node_remove','node':key} for key in sorted(old.keys()-new.keys()))
    operations.extend({'kind':'node_add','node':key} for key in sorted(new.keys()-old.keys()))
    for key in sorted(old.keys()&new.keys()):
        previous, current = old[key], new[key]
        if type(previous) is not type(current):
            operations.append({'kind': 'node_kind_change', 'node': key})
            continue
        if isinstance(previous, GoalNodeSpec):
            if previous.goal != current.goal:
                operations.append({'kind': 'goal_change', 'node': key})
            if previous.completion != current.completion:
                operations.append({'kind': 'completion_change', 'node': key})
            for field in sorted(previous.outputs.keys() | current.outputs.keys()):
                if previous.outputs.get(field) != current.outputs.get(field):
                    operations.append({'kind': 'output_change', 'node': key, 'field': field})
            for field in sorted(previous.input_types.keys() | current.input_types.keys()):
                if previous.input_types.get(field) != current.input_types.get(field):
                    operations.append({'kind': 'input_type_change', 'node': key, 'field': field})
        elif previous.tool != current.tool:
            operations.append({'kind':'tool_change','node':key})
        for field in sorted(previous.inputs.keys() | current.inputs.keys()):
            if previous.inputs.get(field) != current.inputs.get(field):
                operations.append({'kind':'input_change','node':key,'field':field})
    if old.keys()==new.keys() and [n.id for n in before.nodes]!=[n.id for n in after.nodes]:
        operations.append({'kind':'node_order'})
    a,b=Counter((e.source,e.target) for e in before.edges),Counter((e.source,e.target) for e in after.edges)
    for kind,delta in [('edge_remove',a-b),('edge_add',b-a)]:
        for (source,target),count in sorted(delta.items()):
            operations.extend({'kind':kind,'source':source,'target':target} for _ in range(count))
    return operations


EMPTY_METRICS={'semantic_actions':0,'semantic_changes':0,'layout_actions':0,'viewport_actions':0,
               'active_edit_ms':0,'event_count':0,'timing_source':'browser_activity_30s_idle_cutoff'}


class DraftStore:
    def __init__(self,root):
        self.root=Path(root).resolve()
        self.path=self.root/'.runtime/drafts.sqlite3'
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:
            db.executescript('''
              CREATE TABLE IF NOT EXISTS drafts(id TEXT PRIMARY KEY,workspace TEXT,source TEXT,plan_id TEXT,
                candidate TEXT,candidate_version TEXT,current_revision INTEGER,created TEXT);
              CREATE TABLE IF NOT EXISTS draft_revisions(draft_id TEXT,revision INTEGER,version TEXT,spec TEXT,
                layout TEXT,layout_version TEXT,metrics TEXT,created TEXT,PRIMARY KEY(draft_id,revision));
              CREATE TABLE IF NOT EXISTS edit_events(draft_id TEXT,id TEXT,seq INTEGER,revision INTEGER,
                data TEXT,PRIMARY KEY(draft_id,id));
              CREATE TABLE IF NOT EXISTS draft_requests(draft_id TEXT,id TEXT,payload_digest TEXT,revision INTEGER,
                PRIMARY KEY(draft_id,id));
              CREATE TABLE IF NOT EXISTS draft_canvas_saves(draft_id TEXT,revision INTEGER,event_count INTEGER,
                request_id TEXT,layout TEXT,layout_version TEXT,metrics TEXT,
                PRIMARY KEY(draft_id,revision,event_count),UNIQUE(draft_id,request_id));
              CREATE TABLE IF NOT EXISTS draft_runs(draft_id TEXT,run_id TEXT PRIMARY KEY,revision INTEGER);
              CREATE TABLE IF NOT EXISTS draft_workflows(draft_id TEXT PRIMARY KEY,workflow_id TEXT NOT NULL);
              CREATE TRIGGER IF NOT EXISTS immutable_draft_revision BEFORE UPDATE ON draft_revisions
                BEGIN SELECT RAISE(ABORT,'immutable draft revision'); END;
              CREATE TRIGGER IF NOT EXISTS no_delete_draft_revision BEFORE DELETE ON draft_revisions
                BEGIN SELECT RAISE(ABORT,'immutable draft revision'); END;
            ''')

    @contextmanager
    def db(self):
        with closing(sqlite3.connect(self.path,timeout=10)) as db:
            db.row_factory=sqlite3.Row
            db.execute('PRAGMA synchronous=FULL')
            with db:
                yield db

    def _draft(self,db,workspace,id):
        row=db.execute('''SELECT drafts.*, draft_workflows.workflow_id FROM drafts
                          LEFT JOIN draft_workflows ON draft_workflows.draft_id=drafts.id
                          WHERE drafts.id=? AND drafts.workspace=?''',
                       (str(id),str(Path(workspace).resolve()))).fetchone()
        if row is None:
            raise FileNotFoundError('Draft does not belong to this workspace')
        return row

    def _revision(self, db, row, revision=None, *, canvas=None):
        if revision is None:
            revision = row['current_revision']
            canvas = db.execute(
                '''SELECT layout,layout_version,metrics FROM draft_canvas_saves
                   WHERE draft_id=? AND revision=? ORDER BY event_count DESC LIMIT 1''',
                (row['id'], revision),
            ).fetchone()
        saved=db.execute('SELECT * FROM draft_revisions WHERE draft_id=? AND revision=?',(row['id'],revision)).fetchone()
        if saved is None:
            raise FileNotFoundError('Draft revision does not exist')
        if canvas is not None:
            saved = {**dict(saved), **dict(canvas)}
        spec=checked_editor(json.loads(saved['spec']))
        layout=checked_layout(json.loads(saved['layout']),spec)
        candidate=checked_editor(json.loads(row['candidate']))
        if spec.digest!=saved['version'] or candidate.digest!=row['candidate_version'] or json_digest(layout.model_dump(mode='json'))!=saved['layout_version']:
            raise Conflict('Saved draft content does not match its immutable digest')
        return saved,spec,layout,candidate

    def _active_run(self,db,draft_id):
        for row in db.execute('SELECT run_id,revision FROM draft_runs WHERE draft_id=? ORDER BY rowid DESC',(draft_id,)):
            directory=self.root/'.runtime/workflows'/row['run_id']
            try:
                report=json.loads((directory/'report.json').read_text(encoding='utf-8'))
                if report['status'] in {'QUEUED','RUNNING','CANCELLING','WAITING_APPROVAL'}:
                    return {'run_id':row['run_id'],'revision':row['revision'],'status':report['status']}
            except (OSError,ValueError,sqlite3.Error,KeyError):
                return {'run_id':row['run_id'],'revision':row['revision'],'status':'NEEDS_REVIEW'}
        return None

    def _snapshot(self, db, row, revision=None, *, canvas=None):
        saved, spec, layout, candidate = self._revision(db, row, revision, canvas=canvas)
        metrics = json.loads(saved['metrics'])
        events = [json.loads(r['data']) for r in db.execute(
            'SELECT data FROM edit_events WHERE draft_id=? AND seq<=? ORDER BY seq',
            (row['id'], metrics['event_count']),
        )]
        snapshot = {'draft_id':row['id'],'revision':saved['revision'],'latest_revision':row['current_revision'],
                'version':saved['version'],'layout_version':saved['layout_version'],'workflow':spec.model_dump(mode='json'),
                'layout':layout.model_dump(mode='json'),'candidate':candidate.model_dump(mode='json'),
                'candidate_version':row['candidate_version'],'source':row['source'],'plan_id':row['plan_id'],
                'metrics':metrics,'events':events,'active_run':self._active_run(db,row['id'])}
        if row['workflow_id'] is not None:
            snapshot['workflow_id'] = row['workflow_id']
        return snapshot

    def create(self,workspace,candidate,layout=None,*,source='manual',plan_id=None,workflow_id=None):
        if source not in {'manual','template','import','history','plan'}:
            raise ValueError('Unknown draft source')
        if source=='plan' and plan_id is None:
            raise ValueError('A generated candidate must retain its plan identity')
        if plan_id is not None:
            plan_id=str(uuid.UUID(str(plan_id)))
        spec=checked_editor(candidate)
        layout=checked_layout(layout or CanvasLayout(),spec)
        id,created=str(uuid.uuid4()),datetime.now(timezone.utc).isoformat()
        definition = spec.canonical_json
        version = hashlib.sha256(definition.encode('utf-8')).hexdigest()
        with self.db() as db:
            db.execute('INSERT INTO drafts(id,workspace,source,plan_id,candidate,candidate_version,current_revision,created) VALUES(?,?,?,?,?,?,?,?)',
                       (id,str(Path(workspace).resolve()),source,plan_id,definition,version,1,created))
            db.execute('INSERT INTO draft_revisions VALUES(?,?,?,?,?,?,?,?)',
                       (id,1,version,definition,canonical(layout.model_dump(mode='json')),
                        json_digest(layout.model_dump(mode='json')),canonical(EMPTY_METRICS),created))
            if workflow_id is not None:
                db.execute('INSERT INTO draft_workflows VALUES(?,?)', (id,str(uuid.UUID(str(workflow_id)))))
            return self._snapshot(db,self._draft(db,workspace,id))

    def get(self,workspace,id,revision=None):
        with self.db() as db:
            db.execute('BEGIN')
            return self._snapshot(db,self._draft(db,workspace,id),revision)

    def list(self,workspace):
        with self.db() as db:
            db.execute('BEGIN')
            rows=db.execute('''SELECT id FROM drafts WHERE workspace=?
                            AND json_extract(candidate, '$.schema_version')=3 ORDER BY rowid DESC LIMIT 40''',
                            (str(Path(workspace).resolve()),)).fetchall()
            results=[]
            for row in rows:
                draft=self._draft(db,workspace,row['id'])
                saved,spec,_,_=self._revision(db,draft)
                results.append({'draft_id':draft['id'],'revision':saved['revision'],'name':spec.name,'version':spec.digest,
                                'source':draft['source'],'metrics':json.loads(saved['metrics'])})
            return results

    def save(self, workspace, id, body):
        body = SaveDraft.model_validate(body.model_dump(mode='json') if hasattr(body, 'model_dump') else body)
        # Keep the payload identity of requests cached or committed before the event cursor was added.
        payload = body.model_dump(mode='json')
        if body.expected_event_count is None:
            del payload['expected_event_count']
        payload_hash = json_digest(payload)
        draft_id, request_id = str(id), str(body.request_id)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._draft(db, workspace, id)
            replay = db.execute(
                'SELECT payload_digest,revision FROM draft_requests WHERE draft_id=? AND id=?',
                (draft_id, request_id),
            ).fetchone()
            if replay:
                if replay['payload_digest'] != payload_hash:
                    raise Conflict('Save request identity has different editing data')
                canvas = db.execute(
                    'SELECT layout,layout_version,metrics FROM draft_canvas_saves WHERE draft_id=? AND request_id=?',
                    (draft_id, request_id),
                ).fetchone()
                return self._snapshot(db, row, replay['revision'], canvas=canvas)
            if row['current_revision'] != body.expected_revision:
                raise Conflict('Draft has a newer revision; export your changes or reload it')
            if self._active_run(db, draft_id):
                raise Conflict('This draft is in use by an unfinished run; cancel or finish it before editing')
            saved, spec, layout, _ = self._revision(db, row)
            metrics = json.loads(saved['metrics'])
            if body.expected_event_count is not None and body.expected_event_count != metrics['event_count']:
                raise Conflict('Draft has newer saved edits; export your changes or reload it')
            spec_version, layout_version = saved['version'], saved['layout_version']
            pending = {}
            for event in body.events:
                event_id = str(event.id)
                if event_id in pending or db.execute(
                    'SELECT 1 FROM edit_events WHERE draft_id=? AND id=?', (draft_id, event_id),
                ).fetchone():
                    raise Conflict('Editing event already committed; reload the saved revision')
                before_spec, before_layout = spec, layout
                before_version, before_layout_version = spec_version, layout_version
                if event.spec is not None:
                    spec = checked_editor(event.spec)
                    spec_version = spec.digest
                if event.spec is not None or event.layout is not None:
                    layout = checked_layout(event.layout if event.layout is not None else layout, spec)
                if event.layout is not None:
                    layout_version = json_digest(layout.model_dump(mode='json'))
                operations = semantic_diff(before_spec, spec)
                changed_positions = any(before_layout.positions[k] != layout.positions[k]
                                        for k in before_layout.positions.keys() & layout.positions.keys())
                viewport_changed = before_layout.viewport != layout.viewport
                metrics['semantic_actions'] += int(bool(operations))
                metrics['semantic_changes'] += len(operations)
                metrics['layout_actions'] += int(changed_positions)
                metrics['viewport_actions'] += int(viewport_changed)
                metrics['active_edit_ms'] += event.active_ms
                metrics['event_count'] += 1
                if metrics['event_count'] > 4096:
                    raise Conflict('Draft editing log limit reached; create another draft')
                pending[event_id] = {
                    'id': event_id, 'seq': metrics['event_count'], 'operations': operations,
                    'before_version': before_version, 'after_version': spec_version,
                    'before_layout': before_layout_version, 'after_layout': layout_version,
                    'layout_move': changed_positions, 'viewport_change': viewport_changed, 'active_ms': event.active_ms,
                }
            revision = saved['revision']
            layout_json, metrics_json = canonical(layout.model_dump(mode='json')), canonical(metrics)
            if spec_version != saved['version']:
                revision += 1
                db.execute('INSERT INTO draft_revisions VALUES(?,?,?,?,?,?,?,?)',
                           (draft_id, revision, spec_version, spec.canonical_json, layout_json, layout_version,
                            metrics_json, datetime.now(timezone.utc).isoformat()))
                db.execute('UPDATE drafts SET current_revision=? WHERE id=?', (revision, draft_id))
            else:
                db.execute('INSERT INTO draft_canvas_saves VALUES(?,?,?,?,?,?,?)',
                           (draft_id, revision, metrics['event_count'], request_id, layout_json, layout_version, metrics_json))
            db.executemany('INSERT INTO edit_events VALUES(?,?,?,?,?)', (
                (draft_id, event['id'], event['seq'], revision, canonical({**event, 'revision': revision}))
                for event in pending.values()
            ))
            db.execute('INSERT INTO draft_requests VALUES(?,?,?,?)', (draft_id, request_id, payload_hash, revision))
            return self._snapshot(db, self._draft(db, workspace, id))

    def freeze(self,workspace,reference,spec):
        reference=DraftRef.model_validate(reference.model_dump(mode='json') if hasattr(reference,'model_dump') else reference)
        with self.db() as db:
            db.execute('BEGIN')
            row = self._draft(db, workspace, reference.draft_id)
            revision = None if reference.revision == row['current_revision'] else reference.revision
            snapshot = self._snapshot(db, row, revision)
        if snapshot['version']!=spec.digest or canonical(snapshot['workflow'])!=canonical(spec.model_dump(mode='json')):
            raise Conflict('Execution definition differs from the selected saved revision')
        return snapshot

    def bind_run(self,workspace,reference,run_id):
        with self.db() as db:
            row=self._draft(db,workspace,reference.draft_id)
            self._revision(db,row,reference.revision)
            db.execute('INSERT INTO draft_runs VALUES(?,?,?)',(str(reference.draft_id),str(run_id),reference.revision))
