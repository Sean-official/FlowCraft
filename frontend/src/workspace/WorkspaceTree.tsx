import {useCallback,useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import type {CSSProperties,KeyboardEvent,ReactNode,RefObject} from 'react';
import {Braces,ChevronRight,File,FileImage,FileSpreadsheet,FileText,Film,Folder,FolderOpen,LoaderCircle,Plus,Workflow} from 'lucide-react';
import {isWorkflowFile,workflowTitle,type ExplorerCommand} from './workflowNames';
import {WorkspaceFileSelection,WorkspaceFilterForm,workspaceParent} from './WorkspaceControls';
import FailurePanel from '../shared/FailurePanel';
import WorkspaceEntryMenu,{WorkspaceDeleteDialog} from './WorkspaceEntryMenu';
import useWorkspaceTree,{folderEntries,workspaceEntryAfterChange} from './useWorkspaceTree';
import {errorFailure} from '../shared/failures';
import {workspaceDragType} from './types';
import type {Failure} from '../shared/failures';
import type {WorkspaceEntry,WorkspaceEntryAction,WorkspaceEntryChange} from './types';

export type WorkspaceTreeProps = {
  mode:'explorer'|'directory';
  root:string;
  initialDirectory?:string;
  currentWorkflow?:string;
  command?:ExplorerCommand;
  refreshKey?:number;
  entryChange?:WorkspaceEntryChange|null;
  onDirectoryChange?:(path:string)=>void;
  onCreateWorkflow?:(directory:string,name:string)=>Promise<string>;
  onCancelCreate?:()=>void;
  onChangeEntry?:(action:WorkspaceEntryAction)=>Promise<WorkspaceEntryChange>;
  onOpenWorkflow?:(path:string)=>Promise<void>;
  onUseInput?:(path:string)=>void;
};

const isWorkflow=(entry:WorkspaceEntry)=>entry.kind==='file'&&isWorkflowFile(entry.name);

function materialIcon(name:string) {
  if(/\.(csv|tsv|xlsx?|ods)$/i.test(name))return FileSpreadsheet;
  if(/\.(json|jsonl|ya?ml)$/i.test(name))return Braces;
  if(/\.(png|jpe?g|gif|webp|svg)$/i.test(name))return FileImage;
  if(/\.(mp4|mov|webm|mkv)$/i.test(name))return Film;
  if(/\.(docx?|md|pdf|txt)$/i.test(name))return FileText;
  return File;
}
type EntryTarget = {entry:WorkspaceEntry;anchor:HTMLButtonElement};
type ContextTarget = EntryTarget & {x:number;y:number};
const newWorkflowName='新建工作流';

function useConfirmNameOutside(row:RefObject<HTMLFormElement|null>,confirm:()=>void,isSaving:()=>boolean) {
  useLayoutEffect(()=>{
    const outside=(event:Event)=>event.target instanceof Node&&row.current&&!row.current.contains(event.target);
    const onPointerDown=(event:PointerEvent)=>{
      if(isSaving()||event.button!==0||!outside(event))return;
      // Keep focus here until the click, so blur can't replace the row before the click arrives.
      event.preventDefault();
      event.stopPropagation();
      if(event.target instanceof Element&&event.target.closest(':disabled'))confirm();
    };
    const onClick=(event:MouseEvent)=>{
      if(isSaving()||!outside(event))return;
      event.preventDefault();
      event.stopPropagation();
      confirm();
    };
    document.addEventListener('pointerdown',onPointerDown,true);
    document.addEventListener('click',onClick,true);
    return ()=>{
      document.removeEventListener('pointerdown',onPointerDown,true);
      document.removeEventListener('click',onClick,true);
    };
  },[row,confirm,isSaving]);
}

function NewWorkflowRow({onCreate,onCancel,onError}:{
  onCreate:(name:string)=>Promise<void>;onCancel?:()=>void;onError:(error:unknown)=>void;
}) {
  const row=useRef<HTMLFormElement>(null);
  const input=useRef<HTMLInputElement>(null);
  const submitting=useRef(false);
  const [name,setName]=useState(newWorkflowName);
  const [saving,setSaving]=useState(false);
  useLayoutEffect(()=>{input.current?.focus();input.current?.select();},[]);

  const commit=async(value:string)=>{
    if(submitting.current)return;
    submitting.current=true;
    setSaving(true);
    try{await onCreate(value.trim()||newWorkflowName);}
    catch(error){
      onError(error);
      submitting.current=false;
      setSaving(false);
      input.current?.focus();
      input.current?.select();
    }
  };

  useConfirmNameOutside(row,()=>void commit(name),()=>submitting.current);

  return <form ref={row} className="workspace-new-workflow" onSubmit={event=>event.preventDefault()}>
    <Workflow size={16} aria-hidden="true"/>
    <input ref={input} aria-label="新工作流名称" maxLength={120} value={name} readOnly={saving}
      onChange={event=>setName(event.target.value)} onBlur={()=>void commit(name)}
      onKeyDown={event=>{
        if(event.nativeEvent.isComposing)return;
        if(event.key==='Escape'&&!submitting.current){
          event.preventDefault();event.stopPropagation();submitting.current=true;onCancel?.();
        }else if(event.key==='Enter'){
          event.preventDefault();void commit(name);
        }
      }}/>
  </form>;
}

function RenameEntryRow({entry,busy,onCommit,onCancel}:{
  entry:WorkspaceEntry;busy:boolean;onCommit:(name:string)=>void;onCancel:()=>void;
}) {
  const row=useRef<HTMLFormElement>(null);
  const input=useRef<HTMLInputElement>(null);
  const [name,setName]=useState(entry.name);
  const cancelled=useRef(false);
  useLayoutEffect(()=>{
    const field=input.current;
    if(!field)return;
    const dot=entry.name.lastIndexOf('.');
    const end=isWorkflow(entry)?workflowTitle(entry.name).length:
      entry.kind==='file'&&dot>0?dot:entry.name.length;
    field.focus();
    field.setSelectionRange(0,end);
  },[entry]);
  const Icon=entry.kind==='directory'?Folder:isWorkflow(entry)?Workflow:File;
  const submit=()=>{
    if(busy||cancelled.current)return;
    if(!isWorkflow(entry)){onCommit(name);return;}
    const suffix=entry.name.slice(workflowTitle(entry.name).length);
    const next=name.trim();
    onCommit(next&&!isWorkflowFile(next)?next+suffix:next);
  };
  useConfirmNameOutside(row,submit,()=>busy||cancelled.current);
  return <form ref={row} className="workspace-rename-entry" onSubmit={event=>{event.preventDefault();submit();}}>
    <Icon size={16} aria-hidden="true"/>
    <input ref={input} aria-label="新名称" maxLength={255} value={name} readOnly={busy}
      onChange={event=>setName(event.target.value)} onBlur={submit}
      onKeyDown={event=>{
        if(event.nativeEvent.isComposing)return;
        if(event.key==='Enter'){event.preventDefault();submit();}
        if(event.key==='Escape'&&!busy){
          event.preventDefault();event.stopPropagation();cancelled.current=true;onCancel();
        }
      }}/>
  </form>;
}

function indent(depth:number) {
  return {'--workspace-tree-depth':depth} as CSSProperties;
}

export default function WorkspaceTree({mode,initialDirectory,currentWorkflow,command,refreshKey,entryChange,
  onDirectoryChange,onCreateWorkflow,onCancelCreate,onChangeEntry,onOpenWorkflow,onUseInput}:WorkspaceTreeProps) {
  const explorer=mode==='explorer';
  const openWorkflow=onOpenWorkflow;
  const tree=useWorkspaceTree(initialDirectory);
  const {directory,applyChange,refresh}=tree;
  const [selected,setSelected]=useState<WorkspaceEntry|null>(null);
  const [documentBusy,setDocumentBusy]=useState(false);
  const [documentFailure,setDocumentFailure]=useState<Failure|null>(null);
  const [entryMenu,setEntryMenu]=useState<ContextTarget|null>(null);
  const [entryEdit,setEntryEdit]=useState<(EntryTarget&{kind:'rename'|'delete'})|null>(null);
  const entryActionInFlight=useRef(false);
  const focusEntry=useRef('');
  const appliedRefresh=useRef(refreshKey);
  const appliedCommand=useRef<ExplorerCommand|undefined>(undefined);
  const list=useRef<HTMLUListElement>(null);
  const previousWorkflow=useRef<string|undefined>(undefined);
  const appliedEntryChange=useRef(entryChange);
  const treeId=useId();

  useEffect(()=>{onDirectoryChange?.(directory);},[directory,onDirectoryChange]);
  useEffect(()=>{
    if(appliedRefresh.current===refreshKey)return;
    appliedRefresh.current=refreshKey;
    refresh();
  },[refreshKey,refresh]);

  const acceptEntryChange=useCallback((change:WorkspaceEntryChange)=>{
    if(!applyChange(change))return;
    setSelected(previous=>previous&&workspaceEntryAfterChange(previous,change));
  },[applyChange]);

  useEffect(()=>{
    if(!entryChange||appliedEntryChange.current===entryChange)return;
    appliedEntryChange.current=entryChange;
    acceptEntryChange(entryChange);
  },[entryChange,acceptEntryChange]);

  useLayoutEffect(()=>{
    if(onCreateWorkflow&&directory&&!tree.expanded.has(directory))tree.select(directory);
  },[onCreateWorkflow,directory,tree.expanded,tree.select]);

  const createWorkflow=async(title:string)=>{
    if(!onCreateWorkflow)return;
    setDocumentFailure(null);
    const path=await onCreateWorkflow(directory,title);
    focusEntry.current=path;
    tree.showEntry({path,name:path.split('/').at(-1)!,kind:'file',size:null});
  };

  const selectDirectory=(path:string,toggle=false)=>{
    setSelected(null);
    setDocumentFailure(null);
    setEntryMenu(null);
    tree.select(path,toggle);
  };
  useLayoutEffect(()=>{
    if(!explorer)return;
    const action=command!==appliedCommand.current?command?.action:undefined;
    appliedCommand.current=command;
    const changed=previousWorkflow.current!==currentWorkflow;
    previousWorkflow.current=currentWorkflow;
    if(action==='collapse'){
      focusEntry.current='';
      setSelected(null);setEntryMenu(null);setDocumentFailure(null);
      tree.collapseAll();
    }else if(action==='root')selectDirectory('');
    else if(action==='browse'){
      requestAnimationFrame(()=>list.current?.querySelector<HTMLButtonElement>('.workspace-entry:enabled')?.focus());
    }else if(currentWorkflow&&(changed||action==='reveal')){
      if(action==='reveal'){
        focusEntry.current=currentWorkflow;
        const currentPage=tree.pageAt(workspaceParent(currentWorkflow));
        if(currentPage&&(currentPage.view?.truncated||currentPage.cursors.length>1)
          &&!folderEntries(currentPage).some(row=>row.path===currentWorkflow)){
          tree.showEntry({path:currentWorkflow,name:currentWorkflow.split('/').at(-1)!,kind:'file',size:null});
        }
      }
      selectDirectory(workspaceParent(currentWorkflow));
    }
  },[command,currentWorkflow,explorer]);

  const workOnFile=async(path:string)=>{
    if(!openWorkflow||!isWorkflowFile(path)||documentBusy)return;
    setDocumentBusy(true);
    setDocumentFailure(null);
    try{await openWorkflow(path);}
    catch(error){setDocumentFailure(errorFailure(error));}
    finally{setDocumentBusy(false);}
  };

  const closeEntryMenu=(restoreFocus=false)=>{
    if(restoreFocus)entryMenu?.anchor.focus();
    setEntryMenu(null);
  };

  const beginEntryEdit=(kind:'rename'|'delete')=>{
    if(!entryMenu||!onChangeEntry)return;
    setEntryEdit({entry:entryMenu.entry,anchor:entryMenu.anchor,kind});
    setEntryMenu(null);
  };

  const closeEntryEdit=()=>{
    if(!entryEdit||entryActionInFlight.current)return;
    if(entryEdit.kind==='rename')focusEntry.current=entryEdit.entry.path;
    else requestAnimationFrame(()=>entryEdit.anchor.focus());
    setEntryEdit(null);
    setDocumentFailure(null);
  };

  const applyEntryEdit=async(action:WorkspaceEntryAction)=>{
    if(!onChangeEntry||!entryEdit||entryActionInFlight.current)return;
    if(action.kind==='rename'&&action.name===entryEdit.entry.name){closeEntryEdit();return;}
    entryActionInFlight.current=true;
    setDocumentBusy(true);
    setDocumentFailure(null);
    try{
      const change=await onChangeEntry(action);
      focusEntry.current=change.new_path??workspaceParent(change.path);
      acceptEntryChange(change);
      setEntryEdit(null);
    }catch(error){setDocumentFailure(errorFailure(error));}
    finally{entryActionInFlight.current=false;setDocumentBusy(false);}
  };

  function selectEntry(entry:WorkspaceEntry) {
    if(entry.kind==='directory'){selectDirectory(entry.path,true);return;}
    const parent=workspaceParent(entry.path);
    if(parent!==directory)tree.select(parent);
    setSelected(entry);
    setDocumentFailure(null);
    if(explorer&&isWorkflow(entry)&&openWorkflow){
      focusEntry.current=entry.path;
      void workOnFile(entry.path);
    }
  }

  function navigate(event:KeyboardEvent<HTMLButtonElement>,entry:WorkspaceEntry,expanded:boolean) {
    if(!explorer||event.altKey||event.ctrlKey||event.metaKey||event.shiftKey||event.nativeEvent.isComposing)return;
    const {key,currentTarget}=event;
    if(!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight','Home','End','F2'].includes(key))return;
    event.preventDefault();
    event.stopPropagation();
    if(key==='F2'){
      if(onChangeEntry&&!entryEdit)setEntryEdit({kind:'rename',entry,anchor:currentTarget});
      return;
    }
    const row=currentTarget.closest('li');
    if(key==='ArrowLeft'){
      if(expanded)selectDirectory(entry.path,true);
      else row?.parentElement?.closest('li')?.querySelector<HTMLButtonElement>('.workspace-entry')?.focus();
      return;
    }
    if(key==='ArrowRight'){
      if(entry.kind!=='directory')return;
      if(!expanded)selectDirectory(entry.path);
      else row?.querySelector<HTMLButtonElement>(':scope > ul > li > .workspace-entry')?.focus();
      return;
    }
    const items=Array.from(list.current?.querySelectorAll<HTMLButtonElement>('button.workspace-entry:enabled')??[]);
    const index=items.indexOf(currentTarget);
    const next=key==='Home'?0:key==='End'?items.length-1:index+(key==='ArrowUp'?-1:1);
    items[next]?.focus();
  }

  function entryButton(entry:WorkspaceEntry,expanded:boolean,branchId?:string) {
    if(entryEdit?.kind==='rename'&&entryEdit.entry.path===entry.path){
      return <RenameEntryRow entry={entryEdit.entry} busy={documentBusy} onCancel={closeEntryEdit}
        onCommit={name=>void applyEntryEdit({kind:'rename',path:entry.path,name})}/>;
    }
    const folder=entry.kind==='directory';
    const workflow=isWorkflow(entry);
    const canDrag=!!onUseInput&&!folder&&!workflow&&!documentBusy;
    const Icon=folder?(expanded?FolderOpen:Folder):workflow?Workflow:materialIcon(entry.name);
    const menuAvailable=!!onChangeEntry&&!documentBusy&&!entryEdit;
    const openMenu=(anchor:HTMLButtonElement,point?:{x:number;y:number})=>{
      const rect=anchor.getBoundingClientRect();
      setDocumentFailure(null);
      setEntryMenu({entry,anchor,x:point?.x||rect.left,y:point?.y||rect.bottom});
    };
    return <button className={`workspace-entry${workflow?' workspace-workflow-entry':''}`} type="button"
      data-entry-kind={folder?'folder':workflow?'workflow':'material'}
      ref={element=>{
        if(element&&!documentBusy&&focusEntry.current===entry.path){focusEntry.current='';element.focus();}
      }}
      onClick={()=>selectEntry(entry)} title={!explorer&&workflow?'这是工作流，请在项目目录中打开':entry.path}
      disabled={documentBusy||(workflow&&!openWorkflow)}
      aria-description={explorer&&!folder&&!workflow?(canDrag?'项目素材，可拖到节点作为输入':'项目素材'):undefined}
      draggable={canDrag} onDragStart={canDrag?event=>{
        event.dataTransfer.setData(workspaceDragType,entry.path);
        event.dataTransfer.effectAllowed='copy';
      }:undefined}
      aria-haspopup={menuAvailable?'menu':undefined} aria-controls={branchId}
      aria-expanded={folder?expanded:entryMenu?.entry.path===entry.path?true:undefined}
      aria-current={folder&&entry.path===directory?'location':currentWorkflow===entry.path?'true':undefined}
      onContextMenu={menuAvailable?event=>{
        event.preventDefault();
        openMenu(event.currentTarget,{x:event.clientX,y:event.clientY});
      }:undefined}
      onKeyDown={event=>{
        if(menuAvailable&&(event.key==='ContextMenu'||event.shiftKey&&event.key==='F10')){
          event.preventDefault();
          openMenu(event.currentTarget);
        }else navigate(event,entry,expanded);
      }}>
      {folder?<ChevronRight className="workspace-entry-chevron" size={12} aria-hidden="true"/>:
        <span className="workspace-entry-chevron" aria-hidden="true"/>}
      <Icon size={16} aria-hidden="true"/>
      <span className="workspace-entry-name">{entry.name}</span>
    </button>;
  }

  function renderChildren(path:string,depth:number):ReactNode {
    const page=tree.pageAt(path);
    const entries=folderEntries(page);
    const creating=!!onCreateWorkflow&&path===directory;
    const stateRow=page?.failure?<FailurePanel failure={page.failure} alert/>:
      !page||page.loading&&!page.view?<div className="workspace-empty" role="status"><LoaderCircle className="spin" size={15}/>正在读取目录…</div>:
      !entries.length&&!creating?<div className="workspace-empty">{explorer?'空文件夹':'此目录暂无可见文件。'}</div>:null;
    const nextCursor=page?.view?.next_cursor;
    const turnPage=(cursors:readonly string[])=>{
      setSelected(null);
      tree.turnPage(path,cursors);
    };
    return <>
      {creating&&<li style={indent(depth)}>
        <NewWorkflowRow onCreate={createWorkflow} onCancel={()=>{
          setDocumentFailure(null);onCancelCreate?.();
          requestAnimationFrame(()=>document.getElementById('explorer-new-workflow')?.focus());
        }} onError={error=>setDocumentFailure(errorFailure(error))}/>
      </li>}
      {entries.map(entry=>{
        const folder=entry.kind==='directory';
        const expanded=folder&&tree.expanded.has(entry.path);
        const branchId=folder?`${treeId}-${encodeURIComponent(entry.path)}`:undefined;
        return <li key={entry.path} className={selected?.path===entry.path?'selected':undefined} style={indent(depth)}>
          {entryButton(entry,expanded,branchId)}
          {explorer&&!folder&&!isWorkflow(entry)&&onUseInput&&!entryEdit&&<button type="button"
            className="workspace-use-material" disabled={documentBusy} title="用作节点输入"
            aria-label={`用作节点输入 · ${entry.name}`} onClick={()=>onUseInput(entry.path)}><Plus size={15}/></button>}
          {folder&&<ul id={branchId} className="workspace-panel-list" role="list" hidden={!expanded}
            aria-busy={expanded&&!!tree.pageAt(entry.path)?.loading}>
            {expanded&&renderChildren(entry.path,depth+1)}
          </ul>}
        </li>;
      })}
      {stateRow&&<li className="workspace-tree-state" style={indent(depth)}>{stateRow}</li>}
      {page?.view?.truncated&&!nextCursor&&!page.loading&&<li style={indent(depth)} className="workspace-tree-state">
        <p className="workspace-truncated">仅显示前 {page.view.limit} 项。</p>
      </li>}
      {page&&(page.cursors.length>1||nextCursor)&&<li className="workspace-tree-pagination">
        <div className="workspace-browser-toolbar" role="group" aria-label={`目录分页：${path||'工作目录'}`}>
          <button type="button" disabled={documentBusy||page.loading||page.cursors.length===1}
            onClick={()=>turnPage(page.cursors.slice(0,-1))}>上一页</button>
          <span>第 {page.cursors.length} 页</span>
          <button type="button" disabled={documentBusy||page.loading||!nextCursor}
            onClick={()=>{if(nextCursor)turnPage([...page.cursors,nextCursor]);}}>下一页</button>
        </div>
      </li>}
    </>;
  }

  const loading=!!tree.pageAt('')?.loading||!!tree.pageAt(directory)?.loading;
  const visibleSelection=selected&&folderEntries(tree.pageAt(workspaceParent(selected.path))).find(entry=>entry.path===selected.path);
  return <section className={explorer?'workspace-panel workspace-explorer':'workspace-panel'}
    aria-label={explorer?'工作流文件':'工作目录文件'}>
    {!explorer&&<p className="dialog-explanation">选择项目中的素材，再点「用作节点输入」。工作流文件请在左侧目录中打开。</p>}
    {!explorer&&<details className="workspace-panel-filters">
      <summary>{tree.filters?'目录筛选（已应用）':'目录筛选'}</summary>
      <WorkspaceFilterForm key={directory} initial={tree.filters} disabled={loading||documentBusy} onApply={filters=>{
        setSelected(null);
        tree.applyFilters(filters);
      }}/>
    </details>}
    <div className="workspace-entries" aria-busy={!!tree.pageAt('')?.loading||documentBusy}>
      <ul ref={list} className="workspace-panel-list" role="list" aria-label="目录内容">{renderChildren('',0)}</ul>
    </div>
    {!explorer&&visibleSelection&&<WorkspaceFileSelection key={visibleSelection.path} path={visibleSelection.path}
      onUseInput={onUseInput&&!isWorkflow(visibleSelection)?()=>onUseInput(visibleSelection.path):undefined}
      busy={documentBusy}/>}
    {documentFailure&&entryEdit?.kind!=='delete'&&<FailurePanel failure={documentFailure} alert/>}
    {entryMenu&&onChangeEntry&&<WorkspaceEntryMenu x={entryMenu.x} y={entryMenu.y} onClose={closeEntryMenu}
      onRename={()=>beginEntryEdit('rename')} onDelete={()=>beginEntryEdit('delete')}/>}
    {entryEdit?.kind==='delete'&&<WorkspaceDeleteDialog entry={entryEdit.entry} busy={documentBusy} failure={documentFailure}
      onClose={closeEntryEdit} onConfirm={()=>void applyEntryEdit({kind:'delete',path:entryEdit.entry.path})}/>}
  </section>;
}
