"""Unified observe/act/verify session, independent of applications and drivers.

Model requests contain only ComputerAction fields. Binding, routing, approvals,
verification, budgets and durable intents belong to the application host.
"""
from __future__ import annotations
from contextlib import contextmanager
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import time
import uuid

from flowcraft.execution.file_policy import Conflict,Denied,ReplayBlocked,Unsupported
from flowcraft.computer.window_messages import WindowRenderUnavailable, input_lock
from flowcraft.computer.diagnostic_stages import diagnostic, failure_point
from flowcraft.computer.protocol import ComputerAction, Observation, VerificationEvidence, LIST_FOCUS_UNCONFIRMED, canonical_uuid
from flowcraft.computer.protocol import normalize_dispatch_receipt
from flowcraft.computer.control_query import scope_complete
from flowcraft.records import json_digest as digest
from flowcraft.artifacts.preview_frames import _png
from flowcraft.execution.control import RuntimeControl


CLICK_CONTEXT_RADIUS = 24  # Physical pixels on each side of an unidentified click.


class NeedsApproval(Conflict):
    def __init__(self,action_digest):
        super().__init__('This computer action requires an operator decision')
        self.digest=self.action_digest=action_digest


class ObservationChanged(Conflict):
    """Fresh evidence invalidated a decision before any dispatch was recorded."""


class UnavailablePreparation(Unsupported):
    """A trusted backend declined this specific input before intent or dispatch."""


def _coordinate_evidence(action, observation, target):
    if action.action != 'click':
        return observation.sha256
    capture = observation.capture
    if target is not None:
        x, y, width, height = target.bounds
        region = (x, y, x+width, y+height)
    else:
        x, y = action.x, action.y
        radius = CLICK_CONTEXT_RADIUS
        region = (max(0, x-radius), max(0, y-radius),
                  min(capture.width, x+radius+1), min(capture.height, y+radius+1))
    from PIL import Image
    with Image.open(io.BytesIO(capture.png)) as image:
        pixels = image.crop(region).convert('RGBA').tobytes()
    return digest({'region': region, 'pixels': hashlib.sha256(pixels).hexdigest(),
                   'geometry': capture.geometry, 'dpi': capture.dpi})


def safe(path):
    path=Path(path).absolute()
    if any(p.is_symlink() or getattr(p,'is_junction',lambda:False)() or p.resolve()!=p for p in (path,*path.parents)):
        raise Denied('Computer session paths cannot be redirected')
    return path


def write_new(path,value):
    import os
    with safe(path).open('x',encoding='utf-8') as stream:
        json.dump(value,stream,ensure_ascii=False,sort_keys=True);stream.flush();os.fsync(stream.fileno())


class ComputerSession:
    def __init__(self,backend,directory,*,policy=None,control=None,event_callback=None,max_frame_age=5,synthetic=False,
                 resource_key:str|None=None,before_input=None):
        if type(max_frame_age) not in {int,float} or not 0<max_frame_age<=15:raise ValueError('Frame age must be bounded')
        if type(synthetic)is not bool:raise ValueError('Synthetic authorization must be a host boolean')
        self.directory=safe(directory)
        if self.directory.exists() and any(self.directory.iterdir()):raise ReplayBlocked('Existing computer sessions cannot be restarted or overwritten')
        self.directory.mkdir(parents=True,exist_ok=True);(self.directory/'frames').mkdir()
        self.backend=backend;self.policy=policy or (lambda *_:'approve');self.callback=event_callback
        self.before_input = before_input
        self.max_frame_age=float(max_frame_age);self.synthetic=bool(synthetic)
        self._last_observation_seconds = 0.0
        self.workflow_context=None  # Trusted business-node association; never supplied by an action.
        self.resource_key=resource_key
        self.session_id=str(uuid.uuid4());self.current=None;self.observations={};self.pending={};self.closed=False
        self._approval_epoch=0
        self.status={'state':'ACTIVE','session_id':self.session_id};self.event_count=0
        self.path=self.directory/'computer.sqlite3';self.registry=safe(self.directory.parent/'computer-control.sqlite3')
        self.control=control or RuntimeControl(self.directory)
        with self.db() as db:
            db.executescript('''CREATE TABLE actions(id TEXT PRIMARY KEY,state TEXT,record TEXT);
                CREATE TABLE approvals(digest TEXT PRIMARY KEY,state TEXT,record TEXT);
                CREATE TABLE events(id INTEGER PRIMARY KEY,kind TEXT,record TEXT);''')
        with self.db(registry=True) as db:
            db.execute('CREATE TABLE IF NOT EXISTS actions(resource TEXT,session TEXT,id TEXT,state TEXT,directory TEXT,PRIMARY KEY(session,id))')
        self._import_unresolved()
        write_new(self.directory/'session.json',{'session_id':self.session_id,'synthetic':self.synthetic,
            'frame_max_age':self.max_frame_age,'resource_key':self.resource_key})
    @contextmanager
    def db(self,*,registry=False):
        db=sqlite3.connect(safe(self.registry if registry else self.path),timeout=10)
        db.row_factory=sqlite3.Row;db.execute('PRAGMA synchronous=FULL')
        try:
            with db:yield db
        finally:db.close()
    def event(self,kind,data):
        # Event producers are trusted host code, never raw model/server errors.
        source='event_store'
        try:
            self.event_count+=1
            with self.db() as db:db.execute('INSERT INTO events VALUES(?,?,?)',(self.event_count,kind,json.dumps(data,ensure_ascii=False)))
            source='callback'
            if self.callback:self.callback(kind,data)
        except Exception as error:
            # A progress consumer is not an effect verifier. Keep its
            # failure separate from the action outcome and private text.
            failure={'event_kind':kind,'source':source,'error_type':type(error).__name__}
            self.status.setdefault('progress_errors',[]).append(failure)
            try:
                self.event_count+=1
                with self.db() as db:
                    db.execute('INSERT INTO events VALUES(?,?,?)',
                        (self.event_count,'progress_error',json.dumps(failure)))
            except Exception:
                # The in-memory status still reports a failed event store.
                pass
    def _check(self):
        if self.closed:raise Conflict('Computer session is closed')
        self.control.check();self.backend.check()
    def _resource(self,capture):
        if self.resource_key is not None:return digest({'resource_key':self.resource_key})
        b=capture.binding
        value={k:b[k] for k in ('pid','created','desktop') if k in b}
        return digest(value if len(value)==3 else b)
    def _import_unresolved(self):
        # Only a matching pair of verified records clears a previous intent.
        # Rebuilding an index or picking a new session must keep any doubt.
        with self.db(registry=True) as index:
            index.execute('BEGIN IMMEDIATE')
            indexed = {(row['session'], row['id']): row for row in
                       index.execute('SELECT resource,session,id,state FROM actions')}
            locally_verified = set()
            for path in self.directory.parent.glob('*/computer.sqlite3'):
                if path.parent==self.directory:continue
                try:
                    old=sqlite3.connect(safe(path).as_uri()+'?mode=ro',uri=True,timeout=2)
                    try:rows=old.execute('SELECT id,state,record FROM actions').fetchall()
                    finally:old.close()
                    if not rows:
                        continue
                    previous=json.loads(safe(path.parent/'session.json').read_text(encoding='utf-8'))
                    previous_id=canonical_uuid(previous['session_id'])
                    directory=str(path.parent)
                    for action_id,state,raw in rows:
                        value=json.loads(raw);resource=value.get('resource')
                        if (not isinstance(resource,str) or len(resource)!=64
                                or state not in {'IN_FLIGHT','UNKNOWN','VERIFIED'}):
                            raise ValueError()
                        key = (previous_id, action_id)
                        if state == 'VERIFIED':
                            locally_verified.add(key)
                        saved = indexed.get(key)
                        if saved is None:
                            index.execute('INSERT INTO actions VALUES(?,?,?,?,?)',
                                (resource,previous_id,action_id,'UNKNOWN' if state=='VERIFIED' else state,directory))
                        elif saved['resource'] != resource:
                            raise ValueError()
                except (OSError,ValueError,KeyError,sqlite3.Error):
                    raise ReplayBlocked('Historical computer action records require review') from None
            for (session_id, action_id), saved in indexed.items():
                if saved['state'] == 'VERIFIED' and (session_id, action_id) not in locally_verified:
                    index.execute("UPDATE actions SET state='UNKNOWN' WHERE session=? AND id=?", (session_id, action_id))
    @staticmethod
    def _manifest_controls(o):
        values=[]
        for c in o.capture.controls:
            value=c.public();value.pop('label');value.pop('value')
            if c.automation_id:
                value['automation_id_sha256']=digest(c.automation_id)
            value.update(label_sha256=digest(c.label),value_sha256=digest(c.value) if c.value is not None else None)
            values.append(value)
        return values
    def _unresolved(self,capture):
        with self.db() as db:
            unresolved = db.execute("SELECT 1 FROM actions WHERE state!='VERIFIED' LIMIT 1").fetchone()
            if self.status['state'] == 'UNKNOWN' or unresolved:
                raise ReplayBlocked('An unconfirmed computer action needs review; no new action or backend retry')
        with self.db(registry=True) as db:
            if db.execute("SELECT 1 FROM actions WHERE resource=? AND state!='VERIFIED' LIMIT 1",(self._resource(capture),)).fetchone():
                raise ReplayBlocked('This application has an unconfirmed action in another session')
    def _validate_capture(self,c):
        if _png(c.png)!=(c.width,c.height):raise Conflict('Invalid computer screenshot dimensions')
        from PIL import Image
        with Image.open(io.BytesIO(c.png)) as image:
            if image.format!='PNG' or image.size!=(c.width,c.height):raise Conflict('Invalid computer screenshot')
            image.verify()
        if len(c.controls)>512:raise Conflict('Computer control tree exceeds its bound')
        ids=set()
        for control in c.controls:
            x,y,w,h=control.bounds
            if (not control.id or control.id in ids or w<=0 or h<=0
                    or x<0 or y<0 or x+w>c.width or y+h>c.height):raise Conflict('Invalid or ambiguous observed control')
            ids.add(control.id)
    def observe(self):
        self.current = None
        started = time.monotonic()
        self._check()
        try:
            capture = self.backend.capture()
            captured_monotonic = time.monotonic()
        except WindowRenderUnavailable as error:
            self.event('frame_unavailable', {'attempts': [{'method': method, 'reason': reason}
                                                        for method, reason in error.render_attempts]})
            raise
        self._validate_capture(capture);self._check()
        frame_id=str(uuid.uuid4());path=self.directory/'frames'/(frame_id+'.png')
        import os
        with safe(path).open('xb') as stream:stream.write(capture.png);stream.flush();os.fsync(stream.fileno())
        observation=Observation(self.session_id,frame_id,path,hashlib.sha256(capture.png).hexdigest(),captured_monotonic,capture)
        metadata={**observation.public(),'controls':self._manifest_controls(observation),
                  'sha256':observation.sha256,'binding_digest':digest(capture.binding),
                  'geometry':list(capture.geometry),'captured_monotonic':observation.captured_monotonic,
                  **({'dpi':capture.dpi} if capture.dpi is not None else {}),
                  **({'render_method':capture.render_method} if capture.render_method else {})}
        if isinstance(capture.private, dict) and capture.private.get('uia_readback'):
            metadata['uia_readback'] = capture.private['uia_readback']
        write_new(path.with_suffix('.json'),metadata)
        # Superseded frames remain on disk for audit. Only the current one can
        # be refreshed; retaining their PNGs and UIA objects exhausts long waits.
        self.current=observation;self.observations={frame_id:observation}
        incomplete = (metadata.get('uia_readback') or {}).get('status') == 'incomplete'
        self.event('observed',{'frame_id':frame_id,'scope':capture.scope,'controls':len(capture.controls),
                               **({'controls_incomplete': True} if incomplete else {})})
        self._last_observation_seconds = time.monotonic() - started
        return observation
    def _fresh(self,action):
        self._check();o=self.current
        if not o or o.frame_id!=action.frame_id or o.session_id!=self.session_id:raise Conflict('Observe this session again before acting')
        self._saved_fresh(o)
        for target in (action.target,action.destination):
            if target is None:continue
            controls=[c for c in o.capture.controls if c.id==target]
            if len(controls)!=1 or not controls[0].enabled or controls[0].sensitive:raise Denied('Target is missing, disabled or sensitive')
        if any(x>=o.capture.width or y>=o.capture.height for x,y in action.points):
            raise Denied('Pointer position is outside the observed image')
        return o
    def reusable_observation(self, frame_id):
        """Reuse only the current complete live frame, never an old or persisted observation."""
        self._check()
        frame = self.current
        if (not frame_id or frame is None or frame.frame_id != frame_id or frame.session_id != self.session_id
                or self.status.get('state') != 'ACTIVE' or self.pending
                or self.observations.get(frame_id) is not frame or not scope_complete(frame.capture)
                or time.monotonic() - frame.captured_monotonic > self.max_frame_age):
            return None
        can_reuse = getattr(self.backend, 'can_reuse_frame', None)
        if not callable(can_reuse) or can_reuse(frame.capture) is not True:
            return None
        # Integrity errors must remain visible, even for a read-only terminal check.
        self._saved_fresh(frame)
        return frame

    def _saved_fresh(self,o):
        if time.monotonic()-o.captured_monotonic>self.max_frame_age:raise Conflict('Computer frame expired')
        image=safe(o.image)
        if image.stat().st_size>4*1024*1024 or hashlib.sha256(image.read_bytes()).hexdigest()!=o.sha256:
            raise Conflict('Computer observation image changed')
        saved=json.loads(safe(o.image.with_suffix('.json')).read_text(encoding='utf-8'))
        if (saved.get('frame_id')!=o.frame_id or saved.get('sha256')!=o.sha256 or saved.get('controls')!=self._manifest_controls(o)
                or saved.get('binding_digest')!=digest(o.capture.binding) or saved.get('geometry')!=list(o.capture.geometry)
                or saved.get('dpi')!=o.capture.dpi
                or saved.get('render_method')!=o.capture.render_method):raise Conflict('Computer observation metadata changed')
    @failure_point('target_rebind')
    def _recheck_target(self,action,observed,expected):
        if expected is not None and not any(c.id == expected.id and c.signature == expected.signature
                                            for c in observed.capture.controls):
            raise ObservationChanged('Computer interaction target changed')
        prepared=self._prepare(action,observed)
        actual=prepared.target
        # A pixel-only driver has no control identity and relies on the checked image.
        if expected is None and actual is None:return prepared
        if (expected is None or actual is None or not expected.signature
                or (actual.id,actual.signature)!=(expected.id,expected.signature)):
            raise ObservationChanged('Computer interaction target changed')
        return prepared
    @staticmethod
    def _check_refresh_scope(old, new):
        before, after = old.capture, new.capture
        if before.scope != after.scope or before.binding != after.binding:
            with failure_point('owner'):
                raise Conflict('Computer window scope or ownership changed during observation')
        if ((before.geometry, before.dpi, before.width, before.height)
                != (after.geometry, after.dpi, after.width, after.height)):
            with failure_point('window_geometry'):
                raise ObservationChanged('Computer window geometry or scale changed during observation')
    @staticmethod
    def _needs_route_recheck(action, prepared):
        return (action.spatial or action.action in {'drag', 'open'} or prepared.backend=='screenshot_key'
                or (action.key == 'Enter' and prepared.target is not None
                    and prepared.target.role == 'listitem'))
    def _refresh_bound_route(self,action,old,prepared):
        new=self.observe()
        self._check_refresh_scope(old, new)
        refreshed=action.model_copy(update={'frame_id':new.frame_id})
        if (action.spatial and old.sha256 != new.sha256 and
                _coordinate_evidence(action, old, prepared.target) != _coordinate_evidence(refreshed, new, prepared.target)):
            raise ObservationChanged('Coordinate target region changed during observation')
        routed=self._recheck_target(refreshed,new,prepared.target)
        if ((routed.backend, routed.effect, routed.destination, routed.metadata)
                != (prepared.backend, prepared.effect, prepared.destination, prepared.metadata)):
            raise ObservationChanged('Computer input routing changed during observation')
        return refreshed,new,routed
    def _prepare(self, action, observation):
        if (action.effect_region is not None or action.mouse_button is not None
                or action.action=='press_key' and action.target is None) and not (
            isinstance(observation.capture.private, dict) and observation.capture.private.get('screenshot_only') is True
        ):
            raise Denied('Pixel input options require an admitted screenshot-only surface')
        try:
            return self.backend.prepare(action, observation)
        except Unsupported as error:
            if getattr(error, 'user_failure_code', None) == LIST_FOCUS_UNCONFIRMED:
                raise
            raise UnavailablePreparation('This control cannot perform the requested input in its observed state') from None

    def refresh(self,action:ComputerAction):
        self._check()
        old=self.observations.get(action.frame_id)
        if old is None:raise Conflict('Cannot refresh another session or unknown frame')
        if self.current is not old:raise Conflict('Action observation was already superseded')
        if action.action in {'wait','wait_for','finish'}:
            new=self.observe();return action.model_copy(update={'frame_id':new.frame_id})
        before=self._prepare(action,old)
        if self._needs_route_recheck(action, before):
            refreshed,_,_=self._refresh_bound_route(action,old,before)
            return refreshed
        new=self.observe()
        self._check_refresh_scope(old, new)
        refreshed=action.model_copy(update={'frame_id':new.frame_id})
        if before.target is not None:
            targets=[c for c in new.capture.controls if c.id==before.target.id]
            if len(targets)!=1 or not targets[0].signature or targets[0].signature!=before.target.signature:
                raise ObservationChanged('Computer target changed during decision')
        elif old.sha256!=new.sha256:
            raise Conflict('Computer target image changed during decision')
        return refreshed
    def _approval_digest(self,action,o,prepared):
        value=action.redacted();value.pop('frame_id')
        destination={'destination':prepared.destination.signature} if prepared.destination else {}
        coordinate = _coordinate_evidence(action,o,prepared.target) if action.spatial else None
        window_state = (digest(sorted((c.id, c.signature or digest(c.public())) for c in o.capture.controls))
                        if action.spatial and action.action == 'click' else None)
        return digest({'action':value,'binding':o.capture.binding,'scope':o.capture.scope,
                       'target':prepared.target.signature if prepared.target else coordinate or o.sha256,'backend':prepared.backend,
                       'effect':prepared.effect,'route_digest':digest(prepared.metadata),
                       'coordinate_evidence':coordinate,'coordinate_window_state':window_state,'approval_epoch':self._approval_epoch,
                       'target_id':prepared.target.id if prepared.target else None,**destination})
    def approve(self,action_digest,allowed):
        if type(allowed)is not bool or action_digest not in self.pending:raise Denied('No matching operator approval request')
        self._check()
        with self.db() as db:
            row=db.execute('SELECT state FROM approvals WHERE digest=?',(action_digest,)).fetchone()
            if not row or row['state']!='PENDING':raise ReplayBlocked('Approval was already decided')
            db.execute('UPDATE approvals SET state=? WHERE digest=?',('APPROVED' if allowed else 'DENIED',action_digest))
        if not allowed:self.status['state']='DENIED'
        self.event('approval_decided',{'digest':action_digest,'allowed':allowed})
    def supersede_approval(self, action_digest):
        """Retire a live approval whose target changed before dispatch."""
        with input_lock(self.directory):
            self._check()
            if action_digest not in self.pending or self.status.get('state') != 'NEEDS_APPROVAL':
                raise ReplayBlocked('The original pending approval is unavailable')
            with self.db() as db:
                result = db.execute('UPDATE approvals SET state=? WHERE digest=? AND state=?',
                                    ('SUPERSEDED', action_digest, 'APPROVED'))
                if result.rowcount != 1:
                    raise ReplayBlocked('The original approval was not active')
            self.pending.pop(action_digest)
            self._approval_epoch += 1
            self.status['state'] = 'ACTIVE'
            self.status.pop('approval_digest', None)
            self.event('approval_superseded', {'digest': action_digest})
    def cancel(self):
        self.control.cancel();self.event('cancel_requested',{'session_id':self.session_id})
    def act(self,action,*,skip_satisfied_navigation=False,expected_approval_digest=None):
        action=ComputerAction.model_validate(action)
        with input_lock(self.directory):
            return self._act(action,skip_satisfied_navigation=skip_satisfied_navigation,
                             expected_approval_digest=expected_approval_digest)
    def click(self,frame_id,*,target=None,x=None,y=None):
        return self.act(ComputerAction(action='click',frame_id=frame_id,target=target,x=x,y=y))
    def open_control(self,frame_id,target):
        return self.act(ComputerAction(action='open',frame_id=frame_id,target=target))
    def type_text(self,frame_id,target,text,*,mode):
        return self.act(ComputerAction(action='type_text',frame_id=frame_id,target=target,text=text,mode=mode))
    def press_key(self,frame_id,target,key):
        return self.act(ComputerAction(action='press_key',frame_id=frame_id,target=target,key=key))
    def key_combo(self,frame_id,target,shortcut):
        return self.act(ComputerAction(action='key_combo',frame_id=frame_id,target=target,shortcut=shortcut))
    def drag(self,frame_id,target,destination):
        return self.act(ComputerAction(action='drag',frame_id=frame_id,target=target,destination=destination))
    def scroll(self,frame_id,target,direction,amount=1):
        return self.act(ComputerAction(action='scroll',frame_id=frame_id,target=target,direction=direction,amount=amount))
    def wait(self,frame_id):return self.act(ComputerAction(action='wait',frame_id=frame_id))

    def _poll_wait_target(self, current, target, deadline):
        """An unchanged target can defer a scan, never certify success or timeout."""
        poll = getattr(self.backend, 'unchanged_wait_target', None)
        # Leave room for the full confirmation. A slow window can take most
        # of the four-second wait just to enumerate once.
        until = min(deadline - self._last_observation_seconds,
                    current.captured_monotonic + min(1.5, self.max_frame_age))
        unchanged = 0
        while True:
            time.sleep(min(.25, max(0, deadline-time.monotonic())))
            self._check()
            if (target is None or not callable(poll) or time.monotonic() >= until
                    or poll(current.capture, target) is not True):
                return unchanged
            unchanged += 1
            if time.monotonic() >= until:
                return unchanged

    def _act(self,action,*,skip_satisfied_navigation=False,expected_approval_digest=None):
        o=self._fresh(action);self._unresolved(o.capture)
        if self.status.get('state')=='DENIED':raise Denied('Operator rejected this computer session')
        if action.action in {'finish', 'blocked'}:raise Denied('Terminal decisions belong to the host loop')
        if action.action in {'inspect_list','find_controls'}:raise Denied('Inspection only changes the decision context')
        if action.action=='wait_for':
            if expected_approval_digest is not None:
                raise Conflict('Approved input cannot become a condition wait')
            from flowcraft.computer.control_query import match_controls, satisfies, scope_complete
            self.control.action('cu-wait:'+str(uuid.uuid4()))
            deadline = time.monotonic() + 4
            current = o
            partial_reads = 0
            while True:
                self._check()
                matches = match_controls(current.capture.controls, action.text)
                complete = scope_complete(current.capture)
                if complete and len(matches) == 1 and satisfies(matches[0], action.condition):
                    outcome = 'condition_met'
                    break
                if time.monotonic() >= deadline:
                    outcome = ('condition_incomplete' if not complete else
                               'condition_ambiguous' if len(matches) > 1 else 'condition_timeout')
                    break
                target = matches[0] if complete and len(matches) == 1 else None
                partial_reads += self._poll_wait_target(current, target, deadline)
                current = self.observe()
                if (current.capture.binding != o.capture.binding or current.capture.scope != o.capture.scope):
                    self.current = None
                    raise Conflict('Window changed while waiting for a control')
            result = {'state':'VERIFIED' if outcome=='condition_met' else 'OBSERVED', 'backend':'host_wait',
                      'verification':outcome, 'matches':len(matches), 'action':action.redacted(),
                      **({'unchanged_polls':partial_reads} if partial_reads else {}),
                      'before_frame_id':o.frame_id, 'after_frame_id':current.frame_id}
            self.event('condition_observed',result)
            return result
        if action.action=='wait':
            if expected_approval_digest is not None:raise Conflict('Approved action cannot become a wait')
            self.control.action('cu-wait:'+str(uuid.uuid4()));self.current=None;time.sleep(.05);self._check()
            return {'state':'VERIFIED','backend':'host_wait','verification':'host_wait','action':action.redacted()}
        # Drivers implement ComputerBackend; validate external actions and
        # observed targets here, rather than rechecking internal Python types.
        prepared=self._prepare(action,o)
        if prepared.target is not None and prepared.target not in o.capture.controls:raise Denied('Backend target is outside this observation')
        if prepared.target and (prepared.target.sensitive or not prepared.target.enabled):raise Denied('Sensitive or disabled computer target is not available')
        if action.destination is not None and (prepared.destination not in o.capture.controls
                or prepared.destination.id!=action.destination):
            raise Denied('Backend did not bind the observed drag destination')
        decision=self.policy(action,o,prepared)
        if decision not in {'allow','approve','deny'}:raise Denied('Invalid trusted computer policy')
        if decision=='deny':raise Denied('Computer action denied by host policy')
        if (expected_approval_digest is None and skip_satisfied_navigation and action.key=='End'
                and prepared.target is not None and prepared.target.caret_at_line_end is True):
            self._fresh(action)
            record={'state':'SKIPPED','action':action.redacted(),'backend':prepared.backend,
                    'before_frame_id':o.frame_id,'verification':'already_at_line_end'}
            if self.workflow_context is not None:record['workflow']=self.workflow_context.copy()
            self.current=None
            self.event('action_skipped',record)
            return record
        approval=self._approval_digest(action,o,prepared) if decision=='approve' else None
        if expected_approval_digest is not None and (decision!='approve' or approval!=expected_approval_digest):
            raise Conflict('Refreshed computer action no longer matches its operator approval')
        if decision=='approve':
            with self.db() as db:
                row=db.execute('SELECT state FROM approvals WHERE digest=?',(approval,)).fetchone()
                if row and row['state'] in {'CONSUMED','DENIED'}:raise ReplayBlocked('Computer approval cannot be reused')
                granted=row and row['state']=='APPROVED'
                if expected_approval_digest is not None and not granted:
                    raise ReplayBlocked('Computer action has no remaining operator approval')
                if not row:db.execute('INSERT INTO approvals VALUES(?,?,?)',(approval,'PENDING',json.dumps(action.redacted())))
            if not granted:
                self.pending[approval]=action;self.status.update(state='NEEDS_APPROVAL',approval_digest=approval)
                self.event('approval_required',{'digest':approval,'action':action.redacted()})
                raise NeedsApproval(approval)
        if self._needs_route_recheck(action, prepared):
            # Enumerating a real UIA tree can outlast the original frame. The
            # rechecked target and relevant pixels now have their own saved frame.
            action,o,prepared=self._refresh_bound_route(action,o,prepared)
            if self.policy(action,o,prepared)!=decision:
                raise Conflict('Computer policy changed before dispatch')
            if approval is not None and self._approval_digest(action,o,prepared)!=approval:
                raise ObservationChanged('Approved interaction context changed before dispatch')
        self._fresh(action);action_id=str(uuid.uuid4());self.control.action('cu:'+action_id)
        resource=self._resource(o.capture)
        record={'action_id':action_id,'action':action.redacted(),'before_frame_id':o.frame_id,'frame_sha256':o.sha256,'resource':resource,
                'binding_digest':digest(o.capture.binding),'backend':prepared.backend,'effect':prepared.effect,
                'route_digest':digest(prepared.metadata),
                'approval_digest':approval if decision=='approve' else None}
        if self.workflow_context is not None:record['workflow']=self.workflow_context.copy()
        with self.db(registry=True) as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute("SELECT 1 FROM actions WHERE resource=? AND state!='VERIFIED'",(resource,)).fetchone():
                raise ReplayBlocked('Another computer action is unresolved')
            db.execute('INSERT INTO actions VALUES(?,?,?,?,?)',(resource,self.session_id,action_id,'IN_FLIGHT',str(self.directory)))
        with self.db() as db:
            db.execute('INSERT INTO actions VALUES(?,?,?)',(action_id,'IN_FLIGHT',json.dumps(record)))
            if decision=='approve':db.execute('UPDATE approvals SET state=? WHERE digest=?',('CONSUMED',approval))
        self.current=None;self.status['state']='RUNNING'
        stage = 'before_input'
        try:
            try:
                self.event('action_started',record);self._check();self._saved_fresh(o)
                if self.before_input is not None:
                    self.before_input(action_id, o)
                    self._check()
                    self._saved_fresh(o)
                stage = 'dispatch'
                prepared.perform()
            finally:
                if prepared.dispatch_receipt is not None:
                    try:
                        receipt = normalize_dispatch_receipt(prepared.dispatch_receipt(), action)
                    except Exception:
                        receipt = None
                    if receipt is not None:
                        record['dispatch_receipt'] = receipt
                        # Preserve what the sender acknowledged before waiting
                        # for the action's independent postcondition.
                        try:
                            with self.db() as db:
                                saved = db.execute("UPDATE actions SET record=? WHERE id=? AND state='IN_FLIGHT'",
                                                   (json.dumps(record),action_id))
                                if saved.rowcount != 1:
                                    raise ReplayBlocked('Computer dispatch intent disappeared')
                        except Exception:
                            stage = 'dispatch_receipt'
                            raise
            stage = 'effect_observation'
            self._check()
            deadline=time.monotonic()+3;after=None
            while time.monotonic()<deadline:
                stage = 'effect_observation'
                after=self.observe()
                if self._resource(after.capture)!=resource:raise Conflict('Computer process binding changed during the action')
                identity_keys=('pid','created','desktop')
                if (all(k in o.capture.binding for k in identity_keys)
                        and any(o.capture.binding.get(k)!=after.capture.binding.get(k) for k in identity_keys)):
                    raise Conflict('Computer process binding changed during the action')
                stage = 'effect_verification'
                evidence=prepared.verify(after.capture)
                if isinstance(evidence,VerificationEvidence):
                    record['verification']=evidence.value;break
                if evidence is True:
                    record['verification']='backend_readback';break
                self._check();time.sleep(.04)
            else:raise Conflict('Computer action effect was not independently confirmed')
            stage = 'ledger_commit'
            record.update(state='VERIFIED',after_frame_id=after.frame_id)
            with self.db() as db:
                saved = db.execute("UPDATE actions SET state='VERIFIED',record=? WHERE id=? AND state='IN_FLIGHT'",
                                   (json.dumps(record),action_id))
                if saved.rowcount != 1:
                    raise ReplayBlocked('Computer action intent disappeared')
            with self.db(registry=True) as db:
                saved = db.execute("UPDATE actions SET state='VERIFIED' WHERE session=? AND id=? AND state='IN_FLIGHT'",
                                   (self.session_id,action_id))
                if saved.rowcount != 1:
                    raise ReplayBlocked('Computer resource intent disappeared')
            self.status['state']='ACTIVE'
        except Exception as error:
            import traceback
            record.update(state='UNKNOWN',error_type=type(error).__name__,failure_diagnostic=diagnostic(stage,error))
            if prepared.readback_on_failure is not None:
                try:record['failure_readback']=prepared.readback_on_failure()
                except Exception:record['failure_readback']='unavailable'
            record['error_trace']=[{'file':Path(f.filename).name,'line':f.lineno,'function':f.name}
                                   for f in traceback.extract_tb(error.__traceback__)]
            self.status.update(state='UNKNOWN',unconfirmed_action={
                'action_id':action_id,'action':action.action,'backend':prepared.backend,
                'before_frame_id':o.frame_id,'error_type':type(error).__name__})
            if 'failure_readback' in record:self.status['unconfirmed_action']['readback']=record['failure_readback']
            self.current=None
            try:
                with self.db() as db:db.execute('UPDATE actions SET state=?,record=? WHERE id=?',('UNKNOWN',json.dumps(record),action_id))
            finally:
                with self.db(registry=True) as db:db.execute('UPDATE actions SET state=? WHERE session=? AND id=?',('UNKNOWN',self.session_id,action_id))
            self.event('action_unknown',record);raise
        self.event('action_verified',record);return record
    def close(self):
        if self.closed:return self.status.get('cleanup',{})
        self.closed=True
        try:result=self.backend.close()
        except Exception as error:result={'confirmed':False,'error_type':type(error).__name__}
        self.status['cleanup']=result;self.event('closed',result)
        write_new(self.directory/'checkpoint.json',{'session_id':self.session_id,'state':self.status['state'],
            'latest_frame':self.current.frame_id if self.current else None,'runtime':self.control.summary(),'cleanup':result,
            **({'progress_errors':self.status['progress_errors']} if self.status.get('progress_errors') else {})})
        return result
