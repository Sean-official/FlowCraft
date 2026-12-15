import {useEffect, useId, useLayoutEffect, useRef, useState} from 'react';
import type {FocusEvent, PointerEvent, ReactNode} from 'react';
import {createPortal} from 'react-dom';
import {ChevronRight, CopyMinus, FilePlus2, Folder, FolderOpen, FolderPlus, LoaderCircle, LocateFixed, RefreshCw} from 'lucide-react';
import type {ExplorerCommand} from './workflowNames';
import {api, projectHref, projectIdFromLocation} from '../shared/api';
import FailurePanel from '../shared/FailurePanel';
import {errorFailure} from '../shared/failures';
import type {Bootstrap, ProjectSummary} from './types';
import type {Failure} from '../shared/failures';
import './project-location.css';

type Props = {
  boot: Bootstrap | null;
  bootFailed: boolean;
  canCreate: boolean;
  onCreate: () => void;
  canReveal: boolean;
  command?: ExplorerCommand;
  onCommand: (command: ExplorerCommand) => void;
  onRefresh: () => void;
  onNavigate: () => Promise<boolean>;
  children: ReactNode;
};

type ProjectLabel = HTMLButtonElement | HTMLAnchorElement;
type LocationTarget = {id: string; anchor: ProjectLabel; trigger: 'pointer' | 'focus'};

function ProjectLocation({id, path, anchor}: {id: string; path: string; anchor: ProjectLabel}) {
  const tooltip = useRef<HTMLDivElement>(null);

  useLayoutEffect(() => {
    const element = tooltip.current!;
    function position() {
      const gap = 8;
      const rect = anchor.getBoundingClientRect();
      const {width, height} = element.getBoundingClientRect();
      const right = document.documentElement.clientWidth - gap;
      const bottom = document.documentElement.clientHeight - gap;
      const side = rect.right + gap + width <= right;
      const left = side ? rect.right + gap : rect.left;
      const top = side ? rect.top : rect.bottom + gap + height <= bottom ? rect.bottom + gap : rect.top - height - gap;
      element.style.left = `${Math.max(gap, Math.min(left, right - width))}px`;
      element.style.top = `${Math.max(gap, Math.min(top, bottom - height))}px`;
    }
    position();
    window.addEventListener('resize', position);
    window.addEventListener('scroll', position, true);
    return () => {
      window.removeEventListener('resize', position);
      window.removeEventListener('scroll', position, true);
    };
  }, [anchor, path]);

  return createPortal(<div ref={tooltip} id={id} role="tooltip" dir="ltr" className="studio-project-location">
    {path}
  </div>, document.body);
}

export default function ProjectTree({boot, bootFailed, canCreate, onCreate, canReveal, command, onCommand, onRefresh, onNavigate, children}: Props) {
  const scopedId = boot?.project_id || projectIdFromLocation();
  const currentId = scopedId || boot?.workspace_key;
  const [fallback, setFallback] = useState<ProjectSummary[]>([]);
  const [expanded, setExpanded] = useState(true);
  const [choosingFolder, setChoosingFolder] = useState(false);
  const [creationFailure, setCreationFailure] = useState<Failure | null>(null);
  const [locationTarget, setLocationTarget] = useState<LocationTarget | null>(null);
  const [loadedLocation, setLoadedLocation] = useState<{target: LocationTarget; path: string} | null>(null);
  const locationId = useId();
  const createButton = useRef<HTMLButtonElement>(null);
  useLayoutEffect(()=>{if(command)setExpanded(true);},[command]);

  useEffect(() => {
    if (!scopedId || boot || !bootFailed) return;
    const controller = new AbortController();
    void fetch('/api/projects', {cache: 'no-store', signal: controller.signal}).then(async response => {
      if (!response.ok) return;
      const result: {projects: ProjectSummary[]} = await response.json();
      if (!controller.signal.aborted) setFallback(result.projects);
    }).catch(() => {});
    return () => controller.abort();
  }, [scopedId, boot, bootFailed]);

  const session = boot?.session_token;
  useEffect(() => {
    if (!session || !locationTarget || locationTarget.id === currentId) return;
    const controller = new AbortController();
    const route = `projects/${encodeURIComponent(locationTarget.id)}/location`;
    void api<{path: string}>(route, undefined, controller.signal).then(({path}) => {
      if (!controller.signal.aborted) setLoadedLocation({target: locationTarget, path});
    }).catch(() => {});
    return () => controller.abort();
  }, [currentId, locationTarget, session]);

  useEffect(() => {
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setLocationTarget(null);
    };
    window.addEventListener('keydown', dismiss);
    return () => window.removeEventListener('keydown', dismiss);
  }, []);

  const locationPath = locationTarget?.id === currentId ? boot?.workspace
    : loadedLocation?.target === locationTarget ? loadedLocation?.path : undefined;

  function locationTrigger(id: string) {
    function dismiss(anchor: ProjectLabel, trigger: LocationTarget['trigger']) {
      setLocationTarget(current => current?.anchor === anchor && current.trigger === trigger ? null : current);
    }
    return {
      'aria-describedby': locationPath && locationTarget?.id === id ? locationId : undefined,
      onPointerEnter: ({currentTarget, pointerType}: PointerEvent<ProjectLabel>) => {
        if (boot && pointerType !== 'touch') setLocationTarget({id, anchor: currentTarget, trigger: 'pointer'});
      },
      onPointerLeave: ({currentTarget}: PointerEvent<ProjectLabel>) => dismiss(currentTarget, 'pointer'),
      onFocus: ({currentTarget}: FocusEvent<ProjectLabel>) => {
        if (boot && currentTarget.matches(':focus-visible')) setLocationTarget({id, anchor: currentTarget, trigger: 'focus'});
      },
      onBlur: ({currentTarget}: FocusEvent<ProjectLabel>) => dismiss(currentTarget, 'focus'),
    };
  }

  const projects = boot
    ? boot.projects ?? [{id: boot.workspace_key, name: boot.workspace.split(/[\\/]/).filter(Boolean).at(-1) || '当前项目'}]
    : fallback;
  const branchId = 'active-project-workflows';
  async function createProject() {
    setChoosingFolder(true);
    setCreationFailure(null);
    try {
      if (!await onNavigate()) return;
      const {project} = await api<{project: ProjectSummary | null}>('projects/create', {});
      if (project) {
        window.location.assign(projectHref(project.id));
        return;
      }
    } catch (error) {
      setCreationFailure(errorFailure(error));
    } finally {
      setChoosingFolder(false);
    }
    requestAnimationFrame(() => createButton.current?.focus({preventScroll:true}));
  }

  return <nav className="studio-project-nav" aria-label="项目">
    <div className="studio-project-heading">
      <h2>资源管理器</h2>
      <div role="group" aria-label="目录操作" className="studio-project-actions">
        <button id="explorer-new-workflow" type="button" className="studio-project-action" aria-label="新建工作流" title="新建工作流"
          disabled={!canCreate} onClick={() => {setExpanded(true);onCreate();}}><FilePlus2 size={16}/></button>
        {boot?.project_creation_available && <button ref={createButton} type="button" className="studio-project-action"
          aria-label="新建项目" title="新建项目"
          aria-busy={choosingFolder} disabled={choosingFolder} onClick={()=>void createProject()}>
          {choosingFolder ? <LoaderCircle className="spin" size={15} aria-hidden="true"/> : <FolderPlus size={15} aria-hidden="true"/>}
        </button>}
        <button type="button" className="studio-project-action" aria-label="定位当前工作流" title="定位当前工作流"
          disabled={!canReveal} onClick={()=>onCommand({action:'reveal'})}><LocateFixed size={16}/></button>
        <button type="button" className="studio-project-action" aria-label="刷新目录" title="刷新目录"
          disabled={!boot} onClick={onRefresh}><RefreshCw size={15}/></button>
        <button type="button" className="studio-project-action" aria-label="全部折叠" title="全部折叠"
          disabled={!boot} onClick={()=>onCommand({action:'collapse'})}><CopyMinus size={16}/></button>
      </div>
    </div>
    {choosingFolder&&<p role="status">请选择文件夹…</p>}
    {creationFailure && <FailurePanel failure={creationFailure} alert/>}
    <ul className="studio-project-list">
      {projects.map(project => project.id === currentId ? <li key={project.id} className="studio-project active">
        <div className="studio-project-row">
          <button className="studio-project-action studio-project-disclosure" type="button" aria-expanded={expanded}
            aria-controls={branchId} aria-label={expanded?'收起项目':'展开项目'} onClick={()=>setExpanded(open=>!open)}>
            <ChevronRight className="studio-project-chevron" size={14} aria-hidden="true"/>
          </button>
          <button className="studio-project-label" type="button" aria-current="page"
            {...locationTrigger(project.id)} onClick={()=>onCommand({action:'root'})}>
            {expanded ? <FolderOpen size={17} aria-hidden="true"/> : <Folder size={17} aria-hidden="true"/>}
            <span>{project.name}</span>
          </button>
        </div>
        <div className="studio-project-branch" id={branchId} hidden={!expanded}>{children}</div>
      </li> : <li key={project.id} className="studio-project">
        <a className="studio-project-label" href={projectHref(project.id)} {...locationTrigger(project.id)}
          onClick={event=>{
            if(event.button!==0||event.metaKey||event.ctrlKey||event.altKey||event.shiftKey)return;
            event.preventDefault();
            void onNavigate().then(saved=>{if(saved)window.location.assign(projectHref(project.id));});
          }}>
          <ChevronRight className="studio-project-chevron" size={14} aria-hidden="true"/>
          <Folder size={17} aria-hidden="true"/><span>{project.name}</span>
        </a>
      </li>)}
    </ul>
    {locationTarget && locationPath && <ProjectLocation id={locationId} path={locationPath} anchor={locationTarget.anchor}/>}
    {!projects.length && !bootFailed && <p className="studio-workspace-connecting" role="status">正在加载项目…</p>}
  </nav>;
}
