"""Local plan admission and view/run handoff; GUI supervision stays in the CU runtime."""
import hashlib
import json
from pathlib import Path
from threading import Lock
import uuid

from flowcraft.execution.file_policy import Conflict, Denied, Unsupported
from flowcraft.computer.application_binding import ApplicationBinding, require_idle, resolve_application
from flowcraft.records import durable_json
from flowcraft.computer.session import safe, write_new
from flowcraft.desktop.workflow import DesktopJob, DesktopPlan, generate_plan
from flowcraft.records import utc
from flowcraft.execution.failures import failure_for, tagged
from flowcraft.models.gateway import ModelSettings
from flowcraft.execution.control import Budget, RunOptions, RuntimeControl


class DesktopWorkflowService:
    def __init__(self, root, workspace, gateway, submit, runner=None, *, computer_model=None, require_application=False):
        self.base = safe(Path(root) / '.runtime/computer-use')
        self.workspace_key = hashlib.sha256(str(Path(workspace).resolve()).encode()).hexdigest()
        self.gateway, self.submit, self.runner = gateway, submit, runner
        self.require_application = require_application
        computer_settings = ModelSettings.load(Path(root), role='computer')
        self.computer_model = computer_settings.model if computer_model is None else computer_model
        self.computer_reasoning_effort = computer_settings.reasoning_effort
        self.jobs = {}
        self.lock = Lock()

    def directory(self, run_id):
        if str(uuid.UUID(run_id)) != run_id: raise Denied('Invalid desktop run ID')
        directory = safe(self.base / 'runs' / run_id)
        if self.read(directory / 'desktop-owner.json')['workspace_key'] != self.workspace_key:
            raise Denied('Desktop run belongs to another workspace')
        return directory

    @staticmethod
    def read(path):
        return json.loads(safe(path).read_text(encoding='utf-8'))

    def _resolve_application(self, selection):
        try:
            binding = resolve_application(selection)
            require_idle(Path(binding.executable))
            return binding
        except Unsupported as error:
            raise tagged(error, 'APPLICATION_UNSUPPORTED') from None

    def resolve_application(self, selection):
        return self._resolve_application(selection).public()

    def prepare(self, goal, application=None):
        from flowcraft.computer.hosts.registry import WORKFLOW_HOST, APPLICATION_HOST
        if self.require_application and application is None:
            raise tagged(Denied('Choose an installed application before planning'), 'APPLICATION_APPROVAL_REQUIRED')
        binding = self._resolve_application(application) if application else None
        run_id = str(uuid.uuid4())
        directory = safe(self.base / 'runs' / run_id)
        directory.mkdir(parents=True)
        (directory / 'budget').mkdir()
        write_new(directory / 'desktop-owner.json', {'workspace_key': self.workspace_key,
                  'host': APPLICATION_HOST if binding else WORKFLOW_HOST})
        if binding: write_new(directory / 'application-binding.json', binding.model_dump(mode='json'))
        control = RuntimeControl(directory / 'budget', RunOptions(budget=Budget(max_seconds=600, max_actions=32, max_model_calls=12, max_tokens=131072)))
        planner_settings = getattr(self.gateway, 'settings', None)
        write_new(directory / 'models.json', {
            'planner': getattr(planner_settings, 'model', None),
            'planner_reasoning_effort': getattr(planner_settings, 'reasoning_effort', None),
            'computer': self.computer_model,
            'computer_reasoning_effort': self.computer_reasoning_effort,
        })
        plan = generate_plan(self.gateway, control, goal, binding.name if binding else 'VS Code')
        write_new(directory / 'candidate.json', plan.model_dump(mode='json', exclude_none=True))
        durable_json(directory / 'desktop-job.json', DesktopJob(plan=plan).model_dump(mode='json', exclude_none=True))
        return self.status(run_id)

    def edit(self, run_id, plan: DesktopPlan):
        directory = self.directory(run_id)
        with self.lock:
            if (directory / 'dispatch.json').exists(): raise Conflict('运行后不能修改冻结的业务计划')
            durable_json(directory / 'desktop-job.json', DesktopJob(plan=plan).model_dump(mode='json', exclude_none=True))
        return self.status(run_id)

    def present(self, run_id, version):
        directory = self.directory(run_id)
        with self.lock:
            plan = DesktopJob.model_validate(self.read(directory / 'desktop-job.json')).plan
            if version != plan.version: raise Conflict('画布版本已变化，请重新展示当前计划')
            path = directory / ('presented-' + version + '.json')
            if not path.exists(): write_new(path, {'version': version, 'at': utc(), 'surface': 'react_flow'})
        return self.status(run_id)

    def start(self, run_id, version, launch_approved=False, application_digest=None):
        directory = self.directory(run_id)
        with self.lock:
            plan = DesktopJob.model_validate(self.read(directory / 'desktop-job.json')).plan
            if version != plan.version: raise Conflict('执行版本与画布版本不一致')
            if not (directory / ('presented-' + version + '.json')).exists():
                raise Conflict('请先在画布展示本次计划，再执行')
            dispatch = directory / 'dispatch.json'
            if dispatch.exists(): return self.status(run_id)
            RuntimeControl(directory / 'budget').check()
            binding_path = directory / 'application-binding.json'
            if self.require_application and not binding_path.exists():
                raise tagged(Denied('The built-in desktop application route has been retired'), 'APPLICATION_UNSUPPORTED')
            if binding_path.exists():
                binding = ApplicationBinding.model_validate(self.read(binding_path))
                if launch_approved is not True or application_digest != binding.digest:
                    raise tagged(Denied('请明确授权当前应用、文档范围和计划版本后执行'), 'APPLICATION_APPROVAL_REQUIRED')
                write_new(directory / 'launch-approval.json', {'version': version, 'application_digest': binding.digest,
                          'approved': True, 'at': utc(), 'scope': 'new_text_document'})
            write_new(dispatch, {'version': version, 'at': utc()})
            self.jobs[run_id] = self.submit(self._execute, run_id)
        return self.status(run_id)

    def _execute(self, run_id):
        directory = self.directory(run_id)
        try:
            from flowcraft.computer.task_service import run_desktop_job
            (self.runner or run_desktop_job)(directory / 'desktop-job.json', run_id)
        except Exception as error:
            # No original model/server body enters the public error record.
            durable_json(directory / 'desktop-error.json', {'state': 'FAILED', 'error_type': type(error).__name__,
                         'failure': failure_for(error)})

    def status(self, run_id):
        directory = self.directory(run_id)
        plan = DesktopJob.model_validate(self.read(directory / 'desktop-job.json')).plan
        presented = directory / ('presented-' + plan.version + '.json')
        result = {'run_id': run_id, 'plan': plan.model_dump(mode='json', exclude_none=True),
                  'version': plan.version, 'presented': presented.exists(), 'state': 'PLAN_READY',
                  'runtime': RuntimeControl(directory / 'budget').summary()}
        if (directory / 'models.json').exists(): result['models'] = self.read(directory / 'models.json')
        if (directory / 'application-binding.json').exists():
            result['application'] = ApplicationBinding.model_validate(self.read(directory / 'application-binding.json')).public()
        if (directory / 'dispatch.json').exists():
            result['state'] = 'RUNNING' if run_id in self.jobs else 'NEEDS_REVIEW'
        progress = directory / 'workflow-progress.json'
        if progress.exists(): result['workflow'] = self.read(progress)
        for name in ('desktop-error.json', 'report.json'):
            if (directory / name).exists():
                report = self.read(directory / name)
                result['state'] = report['state']
                result['report'] = report
        return result

    def cancel(self, run_id):
        directory = self.directory(run_id)
        RuntimeControl(directory / 'budget').cancel()
        (directory / 'stop.flag').touch()
        return {'run_id': run_id, 'cancel_requested': True}

    def frame(self, run_id, frame_id):
        self.directory(run_id)
        if str(uuid.UUID(frame_id)) != frame_id: raise Denied('Invalid frame reference')
        image = safe(self.base / 'sessions' / run_id / 'frames' / (frame_id + '.png'))
        from flowcraft.artifacts.preview_frames import _png
        metadata = self.read(image.with_suffix('.json'))
        raw = image.read_bytes()
        if _png(raw) != (metadata['width'], metadata['height']) or hashlib.sha256(raw).hexdigest() != metadata['sha256']:
            raise Conflict('Desktop evidence frame changed')
        return raw

    def output(self, run_id):
        directory = self.directory(run_id)
        report = self.read(directory / 'report.json')
        if not report['passed']: raise Conflict('任务、动作和资源核验通过后才能下载结果')
        path = safe(self.read(directory / 'resources.json')['document.txt'])
        raw = path.read_bytes()
        record = next(item for item in report['artifacts'] if item['path'] == 'document.txt')
        if hashlib.sha256(raw).hexdigest() != record['sha256']: raise Conflict('输出文件在核验后已变化')
        return {'name': 'document.txt', 'text': raw.decode('utf-8'), 'sha256': record['sha256']}
