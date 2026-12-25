import argparse
import base64
from io import BytesIO
import json
from pathlib import Path
import sys

from flowcraft.models.gateway import OpenAIGateway, ModelError, ModelSettings
from flowcraft.models.deepseek import load_planner_gateway


def _registered_projects(workspaces, config_path):
    from flowcraft.web.projects import WorkspaceProject

    if config_path is None:
        return [WorkspaceProject(path.resolve().name or str(path), path) for path in workspaces]
    config_path = config_path.resolve(strict=True)
    values = json.loads(config_path.read_text(encoding='utf-8-sig'))
    if not isinstance(values, list) or not values:
        raise ValueError('The projects file must contain a non-empty list of projects')
    projects = []
    for entry in values:
        if (not isinstance(entry, dict) or set(entry) - {'name', 'path', 'model_budget'}
                or any(not isinstance(entry.get(key), str) or not entry[key].strip() for key in ('name','path'))):
            raise ValueError('Each project needs a name and a workspace path')
        budget_dir = trial = None
        if 'model_budget' in entry:
            budget = entry['model_budget']
            if (not isinstance(budget, dict) or set(budget) != {'directory', 'trial'}
                    or any(not isinstance(value, str) or not value.strip() for value in budget.values())):
                raise ValueError('A project model budget needs an existing directory and a trial identifier')
            budget_dir, trial = config_path.parent / budget['directory'], budget['trial']
        projects.append(WorkspaceProject(entry['name'].strip(), config_path.parent / entry['path'], budget_dir, trial))
    return projects


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(prog='flowcraft')
    parser.add_argument('--project-root', type=Path, default=Path.cwd())
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('doctor', help='Print redacted local readiness information')
    serve = commands.add_parser('serve', help='Serve the local workflow canvas on loopback')
    workspaces = serve.add_mutually_exclusive_group()
    workspaces.add_argument('--workspace', type=Path, action='append', default=[],
                            help='Authorized directory; repeat to register multiple projects')
    workspaces.add_argument('--projects-file', type=Path, help='Trusted local JSON project list')
    serve.add_argument('--port', type=int, choices=(8765,), default=8765)
    serve.add_argument('--computer-capabilities', type=Path, help='Trusted local application capability registry')
    commands.add_parser('computer-use-hosts',help='List host registrations available for background tasks')
    commands.add_parser('computer-use-apps',help='Discover or refresh applications in the current Windows Start menu')
    task=commands.add_parser('computer-use-run',help='Run a declarative UI task on an owned private window')
    task.add_argument('task_file',type=Path,help='Local UTF-8 background task JSON')
    task.add_argument('--host',required=True,help='Trusted host name from computer-use-hosts')
    for name in ('computer-use-status','computer-use-cancel'):
        command=commands.add_parser(name,help='Inspect or cancel an owned generic computer-use run')
        command.add_argument('run_id')
    model = commands.add_parser('model-probe', help='One small live request to the provider for this role')
    model.add_argument('--vision', action='store_true', help='Send a synthetic red square, not a desktop screenshot')
    model.add_argument('--role', choices=('default','planner','computer'), default='default',
                       help='Probe the model configured for this role; makes one request')
    for command in ('workflow-validate', 'workflow-run'):
        workflow = commands.add_parser(command, help='Validate or execute a WorkflowSpec JSON file')
        workflow.add_argument('spec', type=Path)
        workflow.add_argument('--workspace', type=Path, required=True, help='Authorized file directory')
        workflow.add_argument('--computer-capabilities', type=Path, help='Trusted local application capability registry')
        if command=='workflow-run':
            workflow.add_argument('--max-seconds',type=int,default=600)
            workflow.add_argument('--max-actions',type=int,default=64)
            workflow.add_argument('--pause-before', action='append', default=[], metavar='STEP',
                                  help='Pause once before a step in the validated schedule. Repeat for more steps.')
            workflow.add_argument('--max-model-calls',type=int)
            workflow.add_argument('--max-tokens',type=int)
            workflow.add_argument('--allow-public-web', action='store_true',
                                  help='Authorize public HTTPS reads within the sites shown by workflow-validate')
            workflow.add_argument('--allow-browser-collection', action='store_true',
                                  help='Authorize the configured computer model to inspect scoped public page text and controls')
            workflow.add_argument('--browser-collection-mode', choices=('public_snapshot', 'public_interactive'),
                                  help='Choose the browser environment shown by workflow-validate (default: public_snapshot)')
            workflow.add_argument('--allow-model-content', action='store_true',
                                  help='Authorize sending bound materials and instructions to the configured OpenAI content model')
            workflow.add_argument('--allow-computer', action='store_true', help='Authorize the bound background applications')
    commands.add_parser('workflow-demo', help='Run the three-node example in a new synthetic workspace')
    status = commands.add_parser('workflow-status', help='Read a saved workflow report and checkpoint count')
    status.add_argument('run_dir', type=Path)
    pause = commands.add_parser('workflow-pause', help='Ask the executor to pause before dispatching its next step')
    pause.add_argument('run_dir', type=Path)
    recover = commands.add_parser('workflow-resume', help='Continue a frozen workflow from its latest checkpoint')
    recover.add_argument('run_dir', type=Path)
    recover.add_argument('--plan-choice', help='Choose one of the evidence sources listed in the stopped run')
    recover.add_argument('--checkpoint-id', help='Checkpoint displayed with the plan decision')
    recover.add_argument('--plan-revision', type=int, help='Revision displayed with the plan decision')
    recover.add_argument('--computer-capabilities', type=Path, help='Trusted local application capability registry')
    cancel=commands.add_parser('workflow-cancel',help='Persist a request to stop future actions')
    cancel.add_argument('run_dir',type=Path)
    args = parser.parse_args(argv)
    root = args.project_root.resolve()
    try:
        capabilities = {}
        if registry := getattr(args, 'computer_capabilities', None):
            from flowcraft.workflows.purpose.computer_steps import load_computer_capabilities
            capabilities = load_computer_capabilities(registry)
        if args.command == 'serve':
            import uvicorn
            from flowcraft.web.projects import create_project_hub
            from flowcraft.web.folder_picker import select_project_folder
            workspaces = args.workspace
            default_projects = root / '.runtime/workbench-projects.json'
            legacy_root = args.projects_file is None and len(workspaces) < 2
            configured = _registered_projects([], default_projects) if default_projects.is_file() else []
            use_configured = not workspaces and args.projects_file is None and bool(configured)
            if legacy_root and not use_configured:
                workspace = workspaces[0] if workspaces else root / '.runtime/ui-workspace'
                workspace.mkdir(parents=True, exist_ok=True)
                workspaces = [workspace]
            selected = configured if use_configured else _registered_projects(workspaces, args.projects_file)
            app = create_project_hub(root, selected, port=args.port, budget_projects=configured,
                                     registry_path=root / '.runtime/ui-projects.sqlite3', legacy_root=legacy_root,
                                     purpose_mode=True, computer_capabilities=capabilities,
                                     folder_picker=select_project_folder if sys.platform == 'win32' else None)
            uvicorn.run(app, host='127.0.0.1', port=args.port, access_log=False)
            return 0
        elif args.command=='computer-use-apps':
            from flowcraft.computer.installed_apps import discover_system_apps
            result=discover_system_apps()
        elif args.command=='computer-use-hosts':
            from flowcraft.computer.hosts.registry import WORKFLOW_HOST, provider_names
            result={'hosts':[name for name in provider_names() if name != WORKFLOW_HOST]}
        elif args.command=='computer-use-run':
            from flowcraft.computer.hosts.registry import WORKFLOW_HOST
            if args.host == WORKFLOW_HOST:
                raise ValueError('VS Code 专用入口已退役，请使用已登记的后台应用能力。')
            from flowcraft.computer.task_service import run_file
            report=run_file(args.task_file,args.host,on_start=lambda rid: print(f'FlowCraft run {rid}',file=sys.stderr,flush=True))
            print(json.dumps(report,ensure_ascii=False,indent=2))
            return 0 if report['passed'] else 1
        elif args.command in {'computer-use-status','computer-use-cancel'}:
            from flowcraft.computer.task_service import _directory
            from flowcraft.computer.records import read_record
            directory = _directory(args.run_id)
            read_record(directory/'request.json')
            if args.command=='computer-use-cancel':
                from flowcraft.execution.control import RuntimeControl
                control=directory/'budget'
                try:
                    if (control/'runtime.sqlite3').exists():RuntimeControl(control).cancel()
                finally:
                    (directory/'stop.flag').touch()
                result={'run_id':args.run_id,'cancel_requested':True}
            else:
                report=directory/'report.json'
                result=read_record(report) if report.exists() else {'run_id':args.run_id,'state':'RUNNING',
                    'progress':read_record(directory/'progress.json') if (directory/'progress.json').exists() else None}
        elif args.command == 'doctor':
            settings = ModelSettings.load(root)
            planner = load_planner_gateway(root)
            result = {
                'provider': 'openai',
                'planner_provider': getattr(planner, 'provider', 'openai'),
                'planner_configured': bool(planner.settings.api_key),
                'model': settings.model,
                'models': {'planner': planner.settings.model,
                           **{role: ModelSettings.load(root, role=role).model for role in ('content', 'computer')}},
                'api_key_configured': bool(settings.api_key),
                'frontend_built': (root / 'frontend/dist/index.html').is_file(),
            }
        elif args.command == 'workflow-pause':
            from flowcraft.workflows.runner import pause_workflow
            report = pause_workflow(args.run_dir.resolve())
            result = {key: report.get(key) for key in ('run_id', 'status', 'checkpoint_id')}
        elif args.command=='workflow-cancel':
            from flowcraft.workflows.runner import cancel_workflow
            result=cancel_workflow(args.run_dir.resolve())
        elif args.command == 'workflow-demo':
            import uuid
            from flowcraft.workspace.workflow_files import load_cli_workflow
            from flowcraft.workflows.runner import run_workflow
            from flowcraft.workflows.purpose.definition import AUTHORED_WORKFLOW_VERSION
            workspace = root / '.runtime/demo' / str(uuid.uuid4()) / 'workspace'
            workspace.mkdir(parents=True)
            (workspace / 'source.txt').write_text('FlowCraft workflow demo\n合成测试资料\n', encoding='utf-8')
            report, run_dir = run_workflow(load_cli_workflow(root / 'examples/quickstart/复核材料副本.workflow.json',
                                                            required_version=AUTHORED_WORKFLOW_VERSION),
                                           workspace, root / '.runtime/workflows')
            print(json.dumps({'status': report['status'], 'run_dir': str(run_dir),
                              'workspace': str(workspace), 'nodes': report['nodes']}, ensure_ascii=False, indent=2))
            return 0 if report['status'] == 'SUCCEEDED' else 1
        elif args.command in {'workflow-validate', 'workflow-run'}:
            from flowcraft.execution.file_policy import FilePolicy
            from flowcraft.workflows.definition import validate_workflow
            from flowcraft.workflows.purpose.execution_plan import prepare_purpose
            from flowcraft.workflows.purpose.definition import AUTHORED_WORKFLOW_VERSION
            from flowcraft.workflows.runner import browser_collection_steps, content_step_ids, public_browser_grant, run_workflow
            from flowcraft.workflows.web_collection import BrowserCollection, collection_authorization
            from flowcraft.workspace.workflow_files import load_cli_workflow
            from flowcraft.workspace.desktop_environments import ProjectDesktopEnvironments
            policy = FilePolicy(args.workspace)
            capabilities = {**ProjectDesktopEnvironments(root, policy).capabilities(), **capabilities}
            spec = load_cli_workflow(args.spec, required_version=AUTHORED_WORKFLOW_VERSION)
            if args.command == 'workflow-validate':
                compiled, tasks = prepare_purpose(spec, capabilities)
                validated = validate_workflow(compiled.execution, policy,
                                              artifact_tasks=tasks, allow_content=True)
                result = {'valid': True, 'version': spec.digest, 'execution_version': validated.spec.digest,
                          'schedule': validated.order, 'purpose_trace': compiled.trace}
                if sites := public_browser_grant(validated):
                    result['browser_sites'] = sites
                if steps := content_step_ids(validated.spec):
                    from flowcraft.workflows.nodes.content import optional_content_authorization
                    result['content_processing'] = {'model': ModelSettings.load(root, role='content').model,
                                                    'steps': steps}
                    if optional_content_authorization(validated, steps):
                        result['content_processing']['optional'] = True
                if steps := browser_collection_steps(validated.spec):
                    collection = BrowserCollection(OpenAIGateway(ModelSettings.load(root, role='computer')))
                    result['browser_collection'] = collection_authorization(collection, validated, steps)
            else:
                from flowcraft.execution.control import DEFAULT_BROWSER_CU_BUDGET, DEFAULT_DESKTOP_CU_BUDGET, RunOptions, Budget
                if args.browser_collection_mode is not None and not args.allow_browser_collection:
                    raise ValueError('--browser-collection-mode requires --allow-browser-collection')
                defaults = DEFAULT_BROWSER_CU_BUDGET if args.allow_browser_collection else (
                    DEFAULT_DESKTOP_CU_BUDGET if args.allow_computer else Budget())
                options=RunOptions(budget=Budget(
                    max_seconds=args.max_seconds, max_actions=args.max_actions,
                    max_model_calls=defaults.max_model_calls if args.max_model_calls is None else args.max_model_calls,
                    max_tokens=defaults.max_tokens if args.max_tokens is None else args.max_tokens))
                report, run_dir = run_workflow(spec, args.workspace, root / '.runtime/workflows',options=options,
                                               pause_before=tuple(args.pause_before),
                                               browser_authorized=args.allow_public_web,
                                               computer_authorized=args.allow_computer,
                                               computer_capabilities=capabilities,
                                               browser_collection_authorized=args.allow_browser_collection,
                                               browser_collection=(BrowserCollection(OpenAIGateway(ModelSettings.load(root, role='computer')),
                                                                                     mode=args.browser_collection_mode or 'public_snapshot')
                                                                   if args.allow_browser_collection else None),
                                               content_authorized=args.allow_model_content,
                                               content_gateway=(OpenAIGateway(ModelSettings.load(root, role='content'))
                                                                if args.allow_model_content else None))
                result = {'status': report['status'], 'run_dir': str(run_dir), 'report': report}
                print(json.dumps(result, ensure_ascii=False, indent=2))
                return 0 if report['status'] == 'SUCCEEDED' else 1
        elif args.command == 'workflow-resume':
            from flowcraft.workflows.runner import resume_workflow, saved_run
            from flowcraft.workflows.web_collection import BrowserCollection
            directory = args.run_dir.resolve()
            manifest, _ = saved_run(directory)
            if 'purpose_workflow' not in manifest:
                raise ValueError('此运行属于已退役格式，请用原版本核对并恢复。')
            from flowcraft.execution.file_policy import FilePolicy
            from flowcraft.workspace.desktop_environments import ProjectDesktopEnvironments
            capabilities = {**ProjectDesktopEnvironments(root, FilePolicy(Path(manifest['workspace']))).capabilities(),
                            **capabilities}
            report, run_dir = resume_workflow(directory, computer_capabilities=capabilities,
                plan_choice=args.plan_choice, expected_plan_revision=args.plan_revision,
                expected_checkpoint=args.checkpoint_id, expected_version=manifest['version'],
                browser_collection=(BrowserCollection(OpenAIGateway(ModelSettings.load(root, role='computer')))
                                    if 'browser_collection' in manifest else None),
                content_gateway=(OpenAIGateway(ModelSettings.load(root, role='content'))
                                 if 'content_processing' in manifest else None))
            print(json.dumps({'status': report['status'], 'run_dir': str(run_dir), 'report': report}, ensure_ascii=False, indent=2))
            return 0 if report['status'] == 'SUCCEEDED' else 1
        elif args.command == 'workflow-status':
            from flowcraft.workflows.runner import workflow_status
            result = workflow_status(args.run_dir)
        else:
            probe = (load_planner_gateway(root) if args.role == 'planner'
                     else OpenAIGateway(ModelSettings.load(root, role=args.role)))
            provider = getattr(probe, 'provider', 'openai')
            if args.vision and provider == 'deepseek':
                raise ValueError('DeepSeek 在此处仅用于文本规划，不能用于视觉测试。')
            image = None
            if args.vision:
                from PIL import Image
                buffer = BytesIO()
                Image.new('RGB', (64, 64), 'red').save(buffer, format='PNG')
                image = 'data:image/png;base64,' + base64.b64encode(buffer.getvalue()).decode()
            prompt = ('Identify the image color. Return JSON with one key "color" and a lowercase English color name.' if image
                      else 'Return exactly this JSON object: {"ok":true}')
            answer, metrics = probe.complete_json(prompt, **({'image_data_url':image} if image else {}))
            passed = answer.get('color') == 'red' if image else answer.get('ok') is True
            result = {'passed': passed, 'metrics': metrics}
            suffix = '' if args.role == 'default' else '-' + args.role
            output = root / '.runtime' / (provider + suffix + ('-vision-probe.json' if image else '-probe.json'))
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(result, indent=2), encoding='utf-8')
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if passed else 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except ModelError as error:
        print(json.dumps({'error': str(error)}, ensure_ascii=False))
        return 2
    except (ValueError, RuntimeError, OSError) as error:
        result = {'error_type': type(error).__name__, 'error': str(error)}
        if hasattr(error, 'location'):
            result.update(location=list(error.location), code=error.code)
        elif code := getattr(error, 'user_failure_code', None):
            result['code'] = code
        print(json.dumps(result, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
