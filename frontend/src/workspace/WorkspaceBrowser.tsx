import {useEffect,useId,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import {ChevronRight,File,Folder,FolderOpen,LoaderCircle,RotateCcw,Workflow,X} from 'lucide-react';
import {WorkspaceFileSelection,WorkspaceFilterForm,emptyWorkspaceFilters,listWorkspace} from './WorkspaceControls';
import type {WorkspaceFilters} from './WorkspaceControls';
import {errorFailure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import WorkspaceTree from './WorkspaceTree';
import {isWorkflowFile,workflowFilename} from './workflowNames';
import type {WorkspaceTreeProps} from './WorkspaceTree';
import type {Failure} from '../shared/failures';
import type {WorkspaceEntry,WorkspaceView} from './types';
import './workspace-panel.css';

type Props = Omit<WorkspaceTreeProps,'mode'> & {
  open:boolean;
  inline?:WorkspaceTreeProps['mode'];
  initialFilename?:string;
  onClose?:()=>void;
  onSaveWorkflow?:(path:string)=>Promise<void>;
};

function size(value:number|null) {
  if(value===null)return '—';
  return value<1024?`${value} B`:value<1024*1024?`${(value/1024).toFixed(1)} KB`:`${(value/1024/1024).toFixed(1)} MB`;
}

export default function WorkspaceBrowser(props:Props) {
  if(props.inline){
    return props.open&&props.root?<WorkspaceTree key={`${props.inline}:${props.root}`} {...props} mode={props.inline}/>:null;
  }
  return <WorkspaceDialog key={props.root} {...props}/>;
}

function WorkspaceDialog({open,root,initialDirectory,initialFilename,currentWorkflow,onClose,onDirectoryChange,
  onOpenWorkflow,onSaveWorkflow}:Props) {
  const [view,setView]=useState<WorkspaceView|null>(null);
  const [path,setPath]=useState('');
  const [cache,setCache]=useState(new Map<string,WorkspaceEntry[]>());
  const [loading,setLoading]=useState(false);
  const [failure,setFailure]=useState<Failure|null>(null);
  const [selected,setSelected]=useState<WorkspaceEntry|null>(null);
  const [filters,setFilters]=useState(emptyWorkspaceFilters);
  const [pages,setPages]=useState(['']);
  const [filename,setFilename]=useState('');
  const [documentBusy,setDocumentBusy]=useState(false);
  const [documentFailure,setDocumentFailure]=useState<Failure|null>(null);
  const dialog=useRef<HTMLElement>(null);
  const request=useRef<AbortController|null>(null);
  const closeButton=useRef<HTMLButtonElement>(null);
  const titleId=useId();
  const visible=open&&!!root;

  const load=async(next:string,query:WorkspaceFilters,cursors:string[])=>{
    request.current?.abort();
    const controller=new AbortController();
    request.current=controller;
    setLoading(true);
    setFailure(null);
    setDocumentFailure(null);
    setSelected(null);
    try{
      const result=await listWorkspace(next,query,cursors.at(-1)??'',controller.signal);
      if(controller.signal.aborted)return;
      setView(result);
      setPath(result.path);
      setFilters(query);
      setPages(cursors);
      if(query.kind==='all'&&!query.name&&!query.suffix&&cursors.length===1){
        setCache(previous=>new Map(previous).set(result.path,result.entries));
      }
      onDirectoryChange?.(result.path);
    }catch(error){if(!controller.signal.aborted)setFailure(errorFailure(error));}
    finally{if(!controller.signal.aborted)setLoading(false);}
  };

  useEffect(()=>{
    if(!visible)return;
    const previous=document.activeElement as HTMLElement|null;
    closeButton.current?.focus();
    setFilename(initialFilename||'');
    if(initialDirectory!==undefined){
      setPath(initialDirectory);
      setView(null);
      void load(initialDirectory,emptyWorkspaceFilters,['']);
    }else{
      void load(path,filters,pages);
    }
    return ()=>{request.current?.abort();previous?.focus();};
  },[visible]);

  useEffect(()=>{
    if(!visible)return;
    const key=(event:KeyboardEvent)=>{
      if(event.key==='Escape'){event.preventDefault();if(!documentBusy)onClose?.();}
      if(event.key!=='Tab')return;
      const controls=dialog.current?.querySelectorAll<HTMLElement>('button:not(:disabled),input:not(:disabled),select:not(:disabled),a[href],summary');
      const focusable=controls&&Array.from(controls).filter(control=>control.getClientRects().length);
      if(!focusable?.length)return;
      const first=focusable[0],last=focusable[focusable.length-1];
      if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}
      else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}
    };
    window.addEventListener('keydown',key);
    return ()=>window.removeEventListener('keydown',key);
  },[visible,onClose,documentBusy]);

  if(!visible)return null;

  const pieces=path.split('/').filter(Boolean);
  const navigate=(next:string)=>void load(next,filters,['']);
  const folders=(directory:string,depth=0):ReactNode=>depth>8?null:(cache.get(directory)||[])
    .filter(entry=>entry.kind==='directory').map(entry=><div key={entry.path}>
      <button className={`workspace-tree-folder ${path===entry.path?'active':''}`} style={{paddingLeft:12+depth*12}}
        onClick={()=>navigate(entry.path)} disabled={loading||documentBusy} title={entry.path}>
        <ChevronRight size={11}/><Folder size={13}/><span>{entry.name}</span>
      </button>
      {(path===entry.path||path.startsWith(entry.path+'/'))&&folders(entry.path,depth+1)}
    </div>);

  const workOnFile=async(action:(relative:string)=>Promise<void>,relative:string)=>{
    setDocumentBusy(true);
    setDocumentFailure(null);
    try{await action(relative);onClose?.();}
    catch(error){setDocumentFailure(errorFailure(error));}
    finally{setDocumentBusy(false);}
  };

  const name=filename.trim();
  const fileName=workflowFilename(name);
  const invalidName=!name||/[\/\\]/.test(name);
  const navigationDisabled=loading||documentBusy;
  return <div className="workspace-overlay" onClick={()=>{if(!documentBusy)onClose?.();}}>
    <section className="workspace-browser" ref={dialog} role="dialog" aria-modal="true" aria-labelledby={titleId}
      onClick={event=>event.stopPropagation()}>
      <header><div><FolderOpen size={19}/><div><h2 id={titleId}>工作空间</h2>
        <p>{onSaveWorkflow?'选择保存工作流的目录':'浏览当前授权目录中的文件与产物'}</p></div></div>
        <button className="icon-button" ref={closeButton} onClick={onClose} disabled={documentBusy} aria-label="关闭工作空间">
          <X size={20}/>
        </button>
      </header>
      <div className="workspace-root"><span>当前项目</span><code title={view?.root||root}>{(view?.root||root).split(/[\\/]/).filter(Boolean).at(-1)||'项目根目录'}</code></div>
      <nav className="workspace-breadcrumbs" aria-label="目录路径">
        <button onClick={()=>navigate('')} disabled={navigationDisabled} aria-current={path===''?'location':undefined}>工作目录</button>
        {pieces.map((piece,index)=><span key={index}>
          <ChevronRight size={12}/>
          <button onClick={()=>navigate(pieces.slice(0,index+1).join('/'))} disabled={navigationDisabled}
            aria-current={index===pieces.length-1?'location':undefined}>{piece}</button>
        </span>)}
      </nav>
      <div className="workspace-browser-toolbar">
        {view&&!failure&&<span>本页 {view.entries.length} 项</span>}
        <button onClick={()=>void load(path,filters,pages)} disabled={navigationDisabled} aria-label="刷新工作空间">
          {loading?<LoaderCircle size={14} className="spin"/>:<RotateCcw size={14}/>}刷新
        </button>
      </div>
      <WorkspaceFilterForm initial={initialDirectory===undefined?filters:emptyWorkspaceFilters} disabled={navigationDisabled}
        onApply={query=>void load(path,query,[''])}/>
      {failure&&<FailurePanel failure={failure} alert/>}
      <div className="workspace-browser-body">
        <aside className="workspace-tree" aria-label="工作目录树">
          <button className={`workspace-tree-folder ${path===''?'active':''}`} onClick={()=>navigate('')} disabled={navigationDisabled}>
            <FolderOpen size={13}/><span>工作目录</span>
          </button>
          {folders('')}
        </aside>
        <div className="workspace-entries" aria-busy={navigationDisabled}>
          {loading?<div className="workspace-empty" role="status"><LoaderCircle className="spin" size={17}/>正在读取目录…</div>:
            !failure&&(view?.entries.length?<table>
              <thead><tr><th>名称</th><th>类型</th><th>大小</th></tr></thead>
              <tbody>{view.entries.map(entry=><tr key={entry.path} className={selected?.path===entry.path?'selected':''}>
                <td><button className="workspace-entry" type="button" title={entry.path} disabled={documentBusy}
                  aria-current={currentWorkflow===entry.path?'true':undefined} onClick={()=>{
                    if(entry.kind==='directory'){navigate(entry.path);return;}
                    setSelected(entry);setDocumentFailure(null);
                  }}>
                  {entry.kind==='directory'?<Folder size={16}/>:isWorkflowFile(entry.name)?<Workflow size={16}/>:<File size={16}/>}
                  <span>{entry.name}</span>{entry.kind==='directory'&&<ChevronRight size={13}/>}
                </button></td>
                <td>{entry.kind==='directory'?'文件夹':'文件'}</td><td>{size(entry.size)}</td>
              </tr>)}</tbody>
            </table>:<div className="workspace-empty">此目录暂无可见文件。</div>)}
          {view?.truncated&&!view.next_cursor&&!loading&&<p className="workspace-truncated">仅显示前 {view.limit} 项。</p>}
        </div>
      </div>
      {!failure&&(pages.length>1||view?.next_cursor)&&<div className="workspace-browser-toolbar" aria-label="目录分页">
        <button disabled={navigationDisabled||pages.length===1} onClick={()=>void load(path,filters,pages.slice(0,-1))}>上一页</button>
        <span>第 {pages.length} 页</span>
        <button disabled={navigationDisabled||!view?.next_cursor}
          onClick={()=>{if(view?.next_cursor)void load(path,filters,[...pages,view.next_cursor]);}}>下一页</button>
      </div>}
      {selected&&<WorkspaceFileSelection key={selected.path} path={selected.path} busy={documentBusy}
        onOpen={onOpenWorkflow&&!onSaveWorkflow&&isWorkflowFile(selected.name)
          ?()=>void workOnFile(onOpenWorkflow,selected.path):undefined}/>}
      {onSaveWorkflow&&<form className="workspace-file-selection" onSubmit={event=>{
        event.preventDefault();
        if(view&&!loading&&!failure&&!invalidName&&!documentBusy)void workOnFile(onSaveWorkflow,path?path+'/'+fileName:fileName);
      }}>
        <label htmlFor="workspace-workflow-filename">工作流文件名</label>
        <div><input id="workspace-workflow-filename" value={filename} onChange={event=>setFilename(event.target.value)} maxLength={240}
          placeholder="工作流名称.workflow" disabled={documentBusy}/>
          <button disabled={!view||loading||!!failure||invalidName||documentBusy}>保存工作流文件</button></div>
      </form>}
      {documentFailure&&<FailurePanel failure={documentFailure} alert/>}
      <footer>{onSaveWorkflow?'只保存工作流和画布布局。未填写扩展名时会自动加上 .workflow。':'只能查看当前项目中的文件。'}</footer>
    </section>
  </div>;
}
