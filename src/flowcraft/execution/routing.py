"""Trusted preferred-capability dispatch with a bounded, real CU handoff.

This is a host API, not a model tool. Exception names never establish that an
operation had no effect. CU uses the same control, resource key and core ledger.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass,field
import json
from pathlib import Path
import sqlite3
from typing import Callable,Literal
import uuid

from flowcraft.execution.file_policy import Conflict,Denied,ReplayBlocked,Unsupported
from flowcraft.computer.window_messages import input_lock
from flowcraft.records import durable_json
from flowcraft.computer.session import ComputerSession,safe
from flowcraft.computer.task import BackgroundTask,run_background_task,resume_background_task
from flowcraft.records import json_digest as digest
from flowcraft.execution.control import BudgetExceeded,RunCancelled,RuntimeControl,control_directory


@dataclass(frozen=True)
class RouteContext:
    run_id:str
    node_id:str
    resource_key:str
    operation_digest:str
    control:RuntimeControl
    check:Callable[[],None]|None=None
    event:Callable|None=None
    workflow_version:str|None=None

    @property
    def session_root(self):
        return safe(control_directory(self.control.directory.parent)/'capability-sessions')

    def guard(self):
        self.control.require_background();self.control.check()
        if self.check:self.check()


@dataclass(frozen=True)
class TrustedResult:
    state:Literal['VERIFIED','NO_SIDE_EFFECT','UNKNOWN','STOPPED']
    output:dict=field(default_factory=dict)
    evidence:dict=field(default_factory=dict)


@dataclass(frozen=True)
class PreferredCapability:
    backend:str
    covered:bool
    available:bool
    execute:Callable[[RouteContext],TrustedResult]
    retry_no_effect: bool = False


@dataclass(frozen=True)
class ComputerFallback:
    """Transfer a fresh session to the router; it closes terminal CU sessions.

    Pending approval keeps this exact live object. ``output`` runs only after
    the task and normal cleanup have both been confirmed.
    """
    session:ComputerSession
    task:BackgroundTask
    output:Callable[[],dict]


@dataclass(frozen=True)
class SupervisedComputerFallback:
    """A private worker supervised to a durable terminal receipt by the caller."""
    execute: Callable[[RouteContext], TrustedResult]


@dataclass(frozen=True)
class RouteResult:
    state:str
    backend:str
    reason:str
    output:dict
    evidence:dict
    reused:bool=False
    pending:ComputerFallback|None=field(default=None,repr=False,compare=False)


@contextmanager
def _index(ctx):
    ctx.session_root.mkdir(parents=True,exist_ok=True)
    db=sqlite3.connect(safe(ctx.session_root/'computer-control.sqlite3'),timeout=10)
    db.row_factory=sqlite3.Row;db.execute('PRAGMA synchronous=FULL')
    try:
        with db:
            db.execute('CREATE TABLE IF NOT EXISTS actions(resource TEXT,session TEXT,id TEXT,state TEXT,directory TEXT,PRIMARY KEY(session,id))')
            yield db
    finally:db.close()


def _binding(ctx):
    return {'run_id':ctx.run_id,'node_id':ctx.node_id,'resource':digest({'resource_key':ctx.resource_key}),
            'operation_digest':ctx.operation_digest,'workflow_version':ctx.workflow_version}


def _journal_path(run_directory, node_id):
    return safe(run_directory / 'capability-routes' / (digest(node_id) + '.json'))


def _journal(ctx):
    path = _journal_path(ctx.control.directory, ctx.node_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _read(path):
    if safe(path).stat().st_size>65536:raise ReplayBlocked('Capability route evidence exceeds its bound')
    return json.loads(path.read_text(encoding='utf-8'))


def requires_route_review(run_directory, node_ids):
    """Inspect retained route intent without starting any capability or worker."""
    for node_id in node_ids:
        path = _journal_path(run_directory, node_id)
        if path.exists() and _read(path)['state'] in {'IN_FLIGHT', 'UNKNOWN', 'WAITING_APPROVAL'}:
            return True
    return False


def _identity(binding):
    return str(uuid.uuid5(uuid.NAMESPACE_URL,'capability-run:'+binding['run_id'])),str(uuid.uuid5(uuid.NAMESPACE_URL,digest(binding)))


def _mark_index(ctx,binding,state):
    session,action=_identity(binding)
    with _index(ctx) as db:
        db.execute('INSERT INTO actions VALUES(?,?,?,?,?) ON CONFLICT(session,id) DO UPDATE SET state=excluded.state',
                   (binding['resource'],session,action,state,str(ctx.control.directory)))


def _restore_and_check(ctx,*,own_waiting=None):
    resource=_binding(ctx)['resource']
    with _index(ctx) as db:
        db.execute('BEGIN IMMEDIATE')
        # The local route journals survive deletion of the shared accelerator.
        # The per-resource lock prevents importing a currently active route.
        for path in ctx.control.directory.parent.glob('*/capability-routes/*.json'):
            try:
                saved=_read(path);binding=saved['binding']
                if binding['resource']!=resource or saved['state'] not in {'IN_FLIGHT','UNKNOWN','WAITING_APPROVAL'}:continue
                session,action=_identity(binding)
                db.execute('INSERT INTO actions VALUES(?,?,?,?,?) ON CONFLICT(session,id) DO UPDATE SET state=excluded.state',
                    (resource,session,action,saved['state'],str(path.parent.parent)))
            except (OSError,ValueError,KeyError):
                raise ReplayBlocked('Historical capability route evidence requires review') from None
        rows=db.execute("SELECT session,id,state FROM actions WHERE resource=? AND state!='VERIFIED'",(resource,)).fetchall()
        if any(not (own_waiting==(row['session'],row['id']) and row['state']=='WAITING_APPROVAL') for row in rows):
            raise ReplayBlocked('This physical resource has an unconfirmed backend effect')


def _event(ctx,backend,previous,reason):
    if ctx.event:ctx.event('execution_route',backend=backend,previous_backend=previous,reason=reason)


def _save(ctx,saved,**changes):
    saved={**saved,**changes};durable_json(_journal(ctx),saved);return saved


def _unknown(ctx,saved,error):
    saved=_save(ctx,saved,state='UNKNOWN',error_type=type(error).__name__)
    _mark_index(ctx,saved['binding'],'UNKNOWN')


def _session(ctx,fallback):
    session=fallback.session
    if (not isinstance(session,ComputerSession) or session.closed or session.control is not ctx.control
            or session.resource_key!=ctx.resource_key or session.directory.parent!=ctx.session_root
            or safe(session.registry)!=ctx.session_root/'computer-control.sqlite3'):
        raise Denied('CU handoff must use the original control, physical resource and stable session root')
    return session


def _run_cu(ctx,saved,fallback,*,action_digest=None):
    session=None;previous=None
    try:
        session=_session(ctx,fallback)
        previous=session.workflow_context
        session.workflow_context={'operation_digest':ctx.operation_digest,'node_id':ctx.node_id}
        if ctx.workflow_version is not None:session.workflow_context['version']=ctx.workflow_version
        ctx.guard()
        task=(run_background_task(session,fallback.task) if action_digest is None else
              resume_background_task(session,fallback.task,action_digest=action_digest))
        if task['state']=='NEEDS_APPROVAL':
            saved=_save(ctx,saved,state='WAITING_APPROVAL',approval_digest=task['approval_digest'],
                        session_id=session.session_id)
            _mark_index(ctx,saved['binding'],'WAITING_APPROVAL')
            return RouteResult('NEEDS_APPROVAL','background_cu',saved['reason'],{},
                {'task':task},pending=fallback)
        if task['state']!='SUCCEEDED':saved=_save(ctx,saved,cu_evidence=task)
        if task['state']=='CANCELLED':raise RunCancelled('CU task was cancelled')
        if task['state']=='BUDGET_EXCEEDED':raise BudgetExceeded('CU task exhausted the inherited budget')
        if task['state']=='DENIED':raise Denied('CU task was denied by the inherited policy')
        if task['state']!='SUCCEEDED':
            # A terminal CU task is not a reason to replay the dedicated path.
            raise ReplayBlocked('CU did not independently confirm the requested operation')
        cleanup=session.close()
        if cleanup.get('confirmed') is not True:raise Conflict('CU resource cleanup is unconfirmed')
        output=fallback.output()
        result=RouteResult('VERIFIED','background_cu',saved['reason'],output,
                           {'task':task,'cleanup':cleanup})
        _save(ctx,saved,state='VERIFIED',backend=result.backend,output=output,evidence=result.evidence)
        return result
    except Exception as error:
        try:
            if session is not None:session.close()
        finally:_unknown(ctx,saved,error)
        raise
    finally:
        if session is not None:session.workflow_context=previous


def execute_capability(ctx:RouteContext,*,preferred:PreferredCapability|None,
                       cu:Callable[[RouteContext],ComputerFallback|SupervisedComputerFallback]|None=None,
                       revalidate:Callable[[dict],bool]|None=None)->RouteResult:
    """Execute one stable business sub-operation; never repeat a verified prefix.

    The caller retains publication and overwrite approval after this producer
    result. It must supply the same application/resource grant to the CU host.
    """
    ctx.guard()
    lock=safe(ctx.session_root.parent/'capability-route-locks'/_binding(ctx)['resource']);lock.mkdir(parents=True,exist_ok=True)
    with input_lock(lock):
        _restore_and_check(ctx)
        binding=_binding(ctx);path=_journal(ctx)
        saved=_read(path) if path.exists() else {'binding':binding,'state':'READY'}
        if saved['binding']!=binding:raise Conflict('Business node or physical resource differs from the saved route')
        if saved['state']=='VERIFIED':
            if revalidate is None or not revalidate(saved['output']):raise ReplayBlocked('Verified route output must be revalidated, not regenerated')
            return RouteResult('VERIFIED',saved['backend'],saved['reason'],saved['output'],saved['evidence'],True)
        if saved['state']=='WAITING_APPROVAL':raise ReplayBlocked('Continue the original live CU approval instead of opening another session')
        if saved['state'] not in {'READY','CU_READY'}:raise ReplayBlocked('The saved backend operation cannot be replayed')
        previous=preferred.backend if preferred else None
        if saved['state']=='READY' and preferred and preferred.covered and preferred.available:
            ctx.guard();ctx.control.action('route:'+_identity(binding)[1]+':preferred')
            saved=_save(ctx,saved,state='IN_FLIGHT',backend=preferred.backend,reason='preferred')
            _mark_index(ctx,binding,'IN_FLIGHT')
            try:
                _event(ctx,preferred.backend,None,'preferred')
                outcome=preferred.execute(ctx)
                if not isinstance(outcome,TrustedResult):raise Conflict('Preferred result has no trusted effect classification')
                if outcome.state=='VERIFIED':
                    saved=_save(ctx,saved,state='VERIFIED',output=outcome.output,evidence=outcome.evidence)
                    _mark_index(ctx,binding,'VERIFIED');ctx.guard()
                    return RouteResult('VERIFIED',preferred.backend,saved['reason'],outcome.output,outcome.evidence)
                if outcome.state!='NO_SIDE_EFFECT' or not outcome.evidence:
                    raise ReplayBlocked('Preferred backend effect is unknown')
                retry = preferred.retry_no_effect and cu is None
                saved=_save(ctx,saved,state='READY' if retry else 'CU_READY',reason='no_side_effect',
                            preferred_evidence=outcome.evidence)
                _mark_index(ctx,binding,'VERIFIED')
            except Exception as error:
                if saved['state']!='VERIFIED':_unknown(ctx,saved,error)
                raise
        elif saved['state']=='READY':
            reason='not_covered' if preferred is None or not preferred.covered else 'unavailable_before_dispatch'
            saved=_save(ctx,saved,state='CU_READY',reason=reason,previous_backend=previous)
        if cu is None:raise Unsupported('No compatible, authorized CU fallback is registered')
        ctx.guard();ctx.control.action('route:'+_identity(binding)[1]+':cu')
        saved=_save(ctx,saved,state='IN_FLIGHT',backend='background_cu',previous_backend=previous)
        try:
            _event(ctx,'background_cu',previous,saved['reason'])
            fallback=cu(ctx)
            if isinstance(fallback, SupervisedComputerFallback):
                _mark_index(ctx,binding,'IN_FLIGHT')
                outcome = fallback.execute(ctx)
                if outcome.state == 'STOPPED' and outcome.evidence and not outcome.output:
                    saved = _save(ctx, saved, state='STOPPED', evidence=outcome.evidence)
                    _mark_index(ctx, binding, 'VERIFIED')
                    return RouteResult('STOPPED', saved['backend'], saved['reason'], {}, outcome.evidence)
                if outcome.state != 'VERIFIED':
                    raise ReplayBlocked('Supervised CU did not verify its result')
                saved = _save(ctx,saved,state='VERIFIED',output=outcome.output,evidence=outcome.evidence)
                _mark_index(ctx,binding,'VERIFIED')
                ctx.guard()
                return RouteResult('VERIFIED','background_cu',saved['reason'],outcome.output,outcome.evidence)
        except Exception as error:
            if saved['state'] != 'VERIFIED':_unknown(ctx,saved,error)
            raise
        return _run_cu(ctx,saved,fallback)


def resume_capability(ctx:RouteContext,fallback:ComputerFallback,*,action_digest:str)->RouteResult:
    """Continue only a saved approval on the same live CU session; no relaunch."""
    ctx.guard()
    lock=safe(ctx.session_root.parent/'capability-route-locks'/_binding(ctx)['resource']);lock.mkdir(parents=True,exist_ok=True)
    with input_lock(lock):
        saved=_read(_journal(ctx));session=_session(ctx,fallback)
        if (saved['binding']!=_binding(ctx) or saved['state']!='WAITING_APPROVAL'
                or saved['approval_digest']!=action_digest or saved['session_id']!=session.session_id):
            raise Denied('CU approval does not match this live business-node continuation')
        with session.db() as db:
            approved=db.execute('SELECT state FROM approvals WHERE digest=?',(action_digest,)).fetchone()
        if not approved or approved['state']!='APPROVED':raise Denied('CU continuation needs the original unconsumed operator approval')
        _restore_and_check(ctx,own_waiting=_identity(saved['binding']))
        saved=_save(ctx,saved,state='IN_FLIGHT')
        # Only the original live continuation may pass its waiting marker.
        # The resource lock spans the entire segment; new routes cannot enter.
        # Individual CU actions immediately use the same shared core index.
        _mark_index(ctx,saved['binding'],'VERIFIED')
        return _run_cu(ctx,saved,fallback,action_digest=action_digest)
