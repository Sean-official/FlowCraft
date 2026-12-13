"""Local read-only API for a run's observed browser collection turns and frames."""
import json
from pathlib import Path
import secrets
import sqlite3
from typing import Annotated
import uuid

from fastapi import APIRouter, Depends, HTTPException, Path as RoutePath, Query, Request, Response

from flowcraft.computer.session import safe
from flowcraft.execution.control import RuntimeControl
from flowcraft.execution.file_policy import Conflict, Denied
from flowcraft.workflows import browser_history
from flowcraft.workflows.definition import BROWSER_CU_TOOLS, NodeSpec, WorkflowInvalid
from flowcraft.workflows.runner import _browser_binding, saved_run
from flowcraft.workflows.run_history import report_matches_manifest
from flowcraft.workflows.web_collection import partial_row_sample


NodeId = Annotated[str, Query(pattern=r'^[A-Za-z][A-Za-z0-9_]{0,47}$')]
FrameHash = Annotated[str, RoutePath(pattern=r'^[0-9a-f]{64}$')]
Cursor = Annotated[int, Query(ge=0, le=2**63 - 1)]
PageSize = Annotated[int, Query(ge=1, le=50)]


def _control(runs_root, workspace, run_id, node_id, tools=BROWSER_CU_TOOLS):
    directory = safe(runs_root / run_id)
    safe(directory / 'manifest.json')
    safe(directory / 'workflow.json')
    manifest, spec = saved_run(directory)
    if (Path(manifest['workspace']).resolve() != workspace or node_id not in manifest['schedule']
            or not any(isinstance(node, NodeSpec) and node.id == node_id and node.tool in tools
                       for node in spec.nodes)):
        raise FileNotFoundError('Browser node does not belong to this run')
    collection = manifest.get('browser_collection')
    if collection is None:
        return None  # A historical run can predate the bound collection and history.
    if manifest.get('browser_authorized') is not True or node_id not in collection['steps']:
        raise Conflict('Browser collection differs from the run grant')
    for name in ('runtime.sqlite3', 'runtime.sqlite3-wal', 'runtime.sqlite3-shm', 'runtime.sqlite3-journal'):
        safe(directory / name)
    control = RuntimeControl(directory, create=False)
    binding = control.setting('browser_binding')
    if binding is None or json.loads(binding) != _browser_binding(manifest):
        raise Conflict('Browser collection history belongs to a different grant')
    return control


def attach_browser_history(app, runs_root, workspace, session_token):
    def require_session(request: Request):
        if not secrets.compare_digest(request.headers.get('x-flowcraft-session', ''), session_token):
            raise HTTPException(403, '网页采集历史需要当前本地操作者会话')

    router = APIRouter(prefix='/api/runs', dependencies=[Depends(require_session)])

    def read(run_id, node_id, reader, tools=BROWSER_CU_TOOLS):
        try:
            return reader(_control(runs_root, workspace, str(run_id), node_id, tools))
        except (FileNotFoundError, WorkflowInvalid):
            raise HTTPException(404, '未找到当前运行和节点的网页采集历史') from None
        except (Conflict, Denied, OSError, sqlite3.Error, ValueError, KeyError, TypeError):
            raise HTTPException(409, '网页采集历史暂不可校验') from None

    @router.get('/{run_id}/cu-history')
    def browser_turns(run_id: uuid.UUID, node_id: NodeId, after: Cursor = 0, limit: PageSize = 50):
        def page(control):
            if control is None:
                return {'turns': [], 'next_after': None}
            return browser_history.history_page(control, node_id, after=after, limit=limit)

        return read(run_id, node_id, page)

    @router.get('/{run_id}/partial-sample', response_class=Response,
                responses={200: {'content': {'application/json': {}}}})
    def partial_sample(run_id: uuid.UUID, node_id: NodeId):
        def sample(control):
            if control is None:
                raise FileNotFoundError('This run lacks a collection grant')
            report = json.loads(safe(control.directory / 'report.json').read_text(encoding='utf-8'))
            if not report_matches_manifest(report, json.loads(control.setting('browser_binding'))):
                raise Conflict('The collection report belongs to a different run')
            return partial_row_sample(control, node_id, report)
        data = read(run_id, node_id, sample, {'browser.collect'})
        return Response(json.dumps(data, ensure_ascii=False), media_type='application/json',
                        headers={'Content-Disposition': f'attachment; filename="partial-sample-{node_id}.json"'})

    @router.get('/{run_id}/cu-history/frames/{sha256}', response_class=Response,
                responses={200: {'content': {'image/png': {'schema': {'type': 'string', 'format': 'binary'}}}}})
    def browser_frame(run_id: uuid.UUID, sha256: FrameHash, node_id: NodeId):
        frame = read(run_id, node_id,
                     lambda control: browser_history.history_frame(control, node_id, sha256) if control else None)
        if frame is None:
            raise HTTPException(404, '未找到当前节点的网页截图')
        return Response(frame['data'], media_type='image/png')

    app.include_router(router)
