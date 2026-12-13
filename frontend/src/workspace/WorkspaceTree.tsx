import {useCallback,useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import type {CSSProperties,ReactNode,RefObject} from 'react';
import {ChevronRight,File,Folder,FolderOpen,LoaderCircle,Workflow} from 'lucide-react';
import {WorkspaceFileSelection,WorkspaceFilterForm,workspaceParent} from './WorkspaceControls';
import FailurePanel from '../shared/FailurePanel';
import WorkspaceEntryMenu,{WorkspaceDeleteDialog} from './WorkspaceEntryMenu';
import useWorkspaceTree,{folderEntries,workspaceEntryAfterChange} from './useWorkspaceTree';
import {errorFailure} from '../shared/failures';
import {workspaceDragType} from './types';
import type {Failure} from '../shared/failures';
import type {WorkspaceEntry,WorkspaceEntryAction,WorkspaceEntryChange} from './types';

export type WorkspaceTreeProps = {
  mode:'workflows'|'directory';
  root:string;
  initialDirectory?:string;
  currentWorkflow?:string;
  rootSelectionKey?:number;
  refreshKey?:number;
  entryChange?:WorkspaceEntryChange|null;
  onDirectoryChange?:(path:string)=>void;
  onCreateWorkflow?:(directory:string,name:string)=>Promise<string>;
  onChangeEntry?:(action:WorkspaceEntryAction)=>Promise<WorkspaceEntryChange>;
  onOpenWorkflow?:(path:string)=>Promise<void>;
  onUseInput?:(path:string)=>void;
};

const isWorkflow=(entry:WorkspaceEntry)=>entry.kind==='file'&&entry.name.toLowerCase().endsWith('.workflow.json');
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

function NewWorkflowRow({onCreate,onError}:{onCreate:(name:string)=>Promise<void>;onError:(error:unknown)=>void}) {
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
        if(event.key==='Enter'||event.key==='Escape'){
          event.preventDefault();void commit(event.key==='Escape'?newWorkflowName:name);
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
    const end=isWorkflow(entry)?entry.name.length-'.workflow.json'.length:
      entry.kind==='file'&&dot>0?dot:entry.name.length;
    field.focus();
    field.setSelectionRange(0,end);
  },[entry]);
  const Icon=entry.kind==='directory'?Folder:isWorkflow(entry)?Workflow:File;
  const submit=()=>{if(!busy&&!cancelled.current)onCommit(name);};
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

export default function WorkspaceTree({mode,initialDirectory,currentWorkflow,rootSelectionKey,refreshKey,entryChange,
  onDirectoryChange,onCreateWorkflow,onChangeEntry,onOpenWorkflow,onUseInput}:WorkspaceTreeProps) {
  const workflowsOnly=mode==='workflows';
  const openWorkflow=onOpenWorkflow;
  const tree=useWorkspaceTree(workflowsOnly,initialDirectory);
  const {directory,applyChange,refresh}=tree;
  const [selected,setSelected]=useState<WorkspaceEntry|null>(null);
  const [documentBusy,setDocumentBusy]=useState(false);
  const [documentFailure,setDocumentFailure]=useState<Failure|null>(null);
  const [entryMenu,setEntryMenu]=useState<ContextTarget|null>(null);
  const [entryEdit,setEntryEdit]=useState<(EntryTarget&{kind:'rename'|'delete'})|null>(null);
  const entryActionInFlight=useRef(false);
  const focusEntry=useRef('');
  const appliedRefresh=useRef(refreshKey);
  const appliedRootSelection=useRef(rootSelectionKey);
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
    if(appliedRootSelection.current===rootSelectionKey)return;
    appliedRootSelection.current=rootSelectionKey;
    selectDirectory('');
  },[rootSelectionKey]);

  const workOnFile=async(path:string)=>{
    if(!openWorkflow)return;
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
    if(workflowsOnly&&isWorkflow(entry)&&openWorkflow)void workOnFile(entry.path);
  }

  function entryButton(entry:WorkspaceEntry,expanded:boolean,branchId?:string) {
    if(entryEdit?.kind==='rename'&&entryEdit.entry.path===entry.path){
      return <RenameEntryRow entry={entryEdit.entry} busy={documentBusy} onCancel={closeEntryEdit}
        onCommit={name=>void applyEntryEdit({kind:'rename',path:entry.path,name})}/>;
    }
    const folder=entry.kind==='directory';
    const workflow=isWorkflow(entry);
    const canDrag=!!onUseInput&&!folder&&!workflow&&!documentBusy;
    const Icon=folder?(expanded?FolderOpen:Folder):workflow?Workflow:File;
    const menuAvailable=!!onChangeEntry&&!documentBusy&&!entryEdit;
    const openMenu=(anchor:HTMLButtonElement,point?:{x:number;y:number})=>{
      const rect=anchor.getBoundingClientRect();
      setDocumentFailure(null);
      setEntryMenu({entry,anchor,x:point?.x||rect.left,y:point?.y||rect.bottom});
    };
    return <button className={`workspace-entry${workflow?' workspace-workflow-entry':''}`} type="button"
      ref={element=>{
        if(element&&!documentBusy&&focusEntry.current===entry.path){focusEntry.current='';element.focus();}
      }}
      onClick={()=>selectEntry(entry)} title={entry.path} disabled={documentBusy||(workflowsOnly&&workflow&&!openWorkflow)}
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
      onKeyDown={menuAvailable?event=>{
        if(event.key!=='ContextMenu'&&!(event.shiftKey&&event.key==='F10'))return;
        event.preventDefault();
        openMenu(event.currentTarget);
      }:undefined}>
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
      !entries.length&&!creating?<div className="workspace-empty">此目录暂无可见文件。</div>:null;
    const nextCursor=page?.view?.next_cursor;
    const turnPage=(cursors:readonly string[])=>{
      setSelected(null);
      tree.turnPage(path,cursors);
    };
    return <>
      {creating&&<li style={indent(depth)}>
        <NewWorkflowRow onCreate={createWorkflow} onError={error=>setDocumentFailure(errorFailure(error))}/>
      </li>}
      {entries.map(entry=>{
        const folder=entry.kind==='directory';
        const expanded=folder&&tree.expanded.has(entry.path);
        const branchId=folder?`${treeId}-${encodeURIComponent(entry.path)}`:undefined;
        return <li key={entry.path} className={selected?.path===entry.path?'selected':undefined} style={indent(depth)}>
          {entryButton(entry,expanded,branchId)}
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
  return <section className={workflowsOnly?'workspace-panel workspace-workflows-panel':'workspace-panel'}
    aria-label={workflowsOnly?'工作流文件':'工作目录文件'}>
    {!workflowsOnly&&<details className="workspace-panel-filters">
      <summary>{tree.filters?'目录筛选（已应用）':'目录筛选'}</summary>
      <WorkspaceFilterForm key={directory} initial={tree.filters} disabled={loading||documentBusy} onApply={filters=>{
        setSelected(null);
        tree.applyFilters(filters);
      }}/>
    </details>}
    <div className="workspace-entries" aria-busy={!!tree.pageAt('')?.loading||documentBusy}>
      <ul className="workspace-panel-list" role="list" aria-label="目录内容">{renderChildren('',0)}</ul>
    </div>
    {visibleSelection&&(!workflowsOnly||!isWorkflow(visibleSelection))&&<WorkspaceFileSelection key={visibleSelection.path} path={visibleSelection.path}
      onUseInput={onUseInput&&!isWorkflow(visibleSelection)?()=>onUseInput(visibleSelection.path):undefined}
      busy={documentBusy} onOpen={openWorkflow&&visibleSelection.name.toLowerCase().endsWith('.json')
        ?()=>void workOnFile(visibleSelection.path):undefined}/>}
    {documentFailure&&entryEdit?.kind!=='delete'&&<FailurePanel failure={documentFailure} alert/>}
    {entryMenu&&onChangeEntry&&<WorkspaceEntryMenu x={entryMenu.x} y={entryMenu.y} onClose={closeEntryMenu}
      onRename={()=>beginEntryEdit('rename')} onDelete={()=>beginEntryEdit('delete')}/>}
    {entryEdit?.kind==='delete'&&<WorkspaceDeleteDialog entry={entryEdit.entry} busy={documentBusy} failure={documentFailure}
      onClose={closeEntryEdit} onConfirm={()=>void applyEntryEdit({kind:'delete',path:entryEdit.entry.path})}/>}
  </section>;
}
