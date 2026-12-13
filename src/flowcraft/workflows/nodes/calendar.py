"""Query, draft and create calendar events with an explicit, replay-safe approval."""
from hashlib import sha256
import json
from pathlib import Path
import time
from urllib.parse import urlsplit

from flowcraft.artifacts.calendar_event import appointment, calendar_draft
from flowcraft.artifacts.data_reconciliation import encode_json
from flowcraft.artifacts.store import describe_file, read_verified_artifact
from flowcraft.execution.calendar_connector import CalendarConnection, PeerResponse, TransportError
from flowcraft.execution.file_policy import Conflict, CopyProposal, Denied, FilePolicy, ReplayBlocked
from flowcraft.records import atomic_json
from flowcraft.workflows.definition import goal_file_path


def calendar_readiness(workspace):
    try:
        CalendarConnection.from_project(workspace)
    except (Denied, OSError, RuntimeError, ValueError):
        return {'name':'CalDAV','status':'unavailable'}
    return {'name':'CalDAV','status':'configured'}


def _source(policy, source, digest):
    ref = describe_file(policy, source)
    if ref['sha256'] != digest:
        raise Conflict('Calendar draft changed before submission')
    data = read_verified_artifact(policy, ref)
    return ref, data, appointment(data, strict=True)


def _proposal(connection, tools, node, ref, event):
    return CopyProposal(run_id=tools.run_id, action_id=node, capability='calendar.submit', source=ref['path'],
                        source_hash=ref['sha256'], target=connection.resource(event['UID']), target_hash=connection.identity())


def validate_calendar_approval(workspace, proposal):
    connection = CalendarConnection.from_project(workspace)
    _, _, event = _source(FilePolicy(workspace), proposal.source, proposal.source_hash)
    try:
        if (connection.resource(event['UID']) != proposal.target or connection.identity() != proposal.target_hash):
            raise Conflict('The calendar collection or authenticated account changed after review')
    except (TransportError, PeerResponse):
        raise Conflict('The calendar account could not be reverified') from None


def _review_path(directory, node):
    return directory / ('calendar-review-'+node+'.json')


def _summary(connection, event):
    # The human-readable account label is supplied by the local operator.
    return {'account':connection.account, 'host':urlsplit(connection.collection).netloc,
            'summary':event['SUMMARY'], 'start':event['DTSTART'], 'end':event['DTEND'], 'uid':event['UID'],
            'location':event.get('LOCATION',''), 'description':event.get('DESCRIPTION','')}


def calendar_review(directory, proposal):
    try:
        record = json.loads(_review_path(directory, proposal.action_id).read_text(encoding='utf8'))
        workspace = json.loads((directory/'manifest.json').read_text(encoding='utf8'))['workspace']
        config = CalendarConnection.from_project(workspace)
        _,_,event = _source(FilePolicy(Path(workspace)), proposal.source, proposal.source_hash)
        preview = _summary(config,event)
        if record.pop('digest') == proposal.digest and record == preview and config.resource(event['UID']) == proposal.target:
            return record
    except (ValueError, OSError, KeyError, AttributeError, Conflict, Denied):
        pass
    return None


def _create(tools, node, args):
    existing = tools.ledger.get_proposal(tools.run_id,node)
    if existing:
        state = tools.ledger.state(existing)
        if state['state'] == 'VERIFIED':
            if args['expected_sha256'] != existing.source_hash:
                raise Conflict('Previous calendar submission has another source fingerprint')
            return encode_json(json.loads(state['result']), tools.policy.max_bytes)
        if state['state'] in ('IN_FLIGHT','UNKNOWN'):
            raise ReplayBlocked('Calendar creation may already have happened; review remote state before another attempt')
        if state['state'] != 'PREPARED':
            raise Denied('The previous calendar submission was refused')
    connection = CalendarConnection.from_project(tools.policy.root)
    ref, data, event = _source(tools.policy, args['source'], args['expected_sha256'])
    proposal = _proposal(connection, tools, node, ref, event)
    tools.ledger.prepare(proposal)
    tools.control.register_publication(proposal)
    decision = tools.ledger.latest_decision(proposal)
    if decision and not decision['allowed']:
        raise Denied('Calendar submission was rejected')
    atomic_json(_review_path(tools.control.directory, node), {'digest':proposal.digest, **_summary(connection,event)})
    tools.control.check()
    tools.ledger.claim(proposal, 'caldav.create', decision['id'] if decision and decision['expires'] > time.time() else None)
    accepted = False
    precondition_failed = False
    try:
        try:
            status,_ = connection.request('PUT',member=event['UID'],body=data,headers={
                'Content-Type':'text/calendar; charset=utf-8','If-None-Match':'*'},limit=65536)
            if status != 201:
                raise TransportError('Server did not confirm resource creation')
            accepted = True
        except PeerResponse as error:
            if error.status == 412:
                # Check the existing event before attributing a duplicate UID to this appointment.
                precondition_failed = True
            elif error.status in (400,401,403,404,405,409,415,422):
                tools.ledger.finish(proposal,'REJECTED',{'http_status':error.status})
                raise Denied('CalDAV rejected this create operation') from None
            else:
                raise
        connection.verify_created(event)
    except (Denied, Conflict, TransportError, PeerResponse) as error:
        if tools.ledger.state(proposal)['state'] == 'REJECTED':
            raise
        if precondition_failed:
            tools.ledger.finish(proposal,'CONFLICT',{'http_status':412})
            raise Conflict('The existing calendar event could not be verified against the approved draft') from error
        tools.ledger.finish(proposal,'UNKNOWN',{'server_confirmed_create':accepted})
        raise ReplayBlocked('Calendar write needs reconciliation after uncertain readback') from None
    except Exception:
        tools.ledger.finish(proposal,'UNKNOWN',{'server_confirmed_create':accepted})
        raise ReplayBlocked('Calendar write needs reconciliation after uncertain dispatch or readback') from None
    receipt = {'uid':event['UID'],'status':'created' if accepted else 'existing_verified',
               'draft_sha256':sha256(data).hexdigest(),'account':connection.account,'readback_verified':True}
    tools.ledger.finish(proposal,'VERIFIED',receipt)
    return encode_json(receipt,tools.policy.max_bytes)


def run_calendar_node(tools, node, tool, args):
    if tool == 'calendar.submit':
        # This node owns exactly one externally approved action. Publishing its
        # verified receipt to a named file is a separate file.copy node/action.
        if args.get('target') is not None:
            raise Denied('Publish a calendar receipt using a separate file copy step')
        tools.control.check()
        try:
            raw = _create(tools,node,args)
        except (TransportError, PeerResponse):
            raise Conflict('The configured calendar account could not be verified') from None
        return tools.prepared_bytes(node,raw,'.json')
    suffix = '.ics' if tool == 'calendar.draft' else '.json'
    target = goal_file_path(tools.policy,args['target']) if args.get('target') is not None else None
    if target is not None and target.suffix.casefold() != suffix:
        raise Denied('Choose a matching calendar output format')
    tools.control.check()
    try:
        if tool == 'calendar.draft':
            manifest = json.loads((tools.control.directory/'manifest.json').read_text(encoding='utf8'))
            raw = calendar_draft(args, manifest['started_utc'])
        else:
            connection = CalendarConnection.from_project(tools.policy.root)
            raw = encode_json(connection.query(args['start'],args['end'],tools.control.check), tools.policy.max_bytes)
    except (TransportError, PeerResponse):
        raise Conflict('The configured calendar is unavailable or returned an unreadable response') from None
    generated = tools.prepared_bytes(node, raw, suffix)
    if target is None:
        return generated
    return tools.publish(node,tool,generated['path'],target,generated_hash=generated['sha256'])
