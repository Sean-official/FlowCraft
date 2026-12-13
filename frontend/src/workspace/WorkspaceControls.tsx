import {useId,useState} from 'react';
import {Copy,FolderOpen,Plus} from 'lucide-react';
import {api} from '../shared/api';
import type {WorkspaceView} from './types';

export type WorkspaceFilters = {name:string;suffix:string;kind:'all'|'file'|'directory'};
export const emptyWorkspaceFilters:WorkspaceFilters = {name:'',suffix:'',kind:'all'};

export function workspaceParent(path:string) {
  return path.slice(0,Math.max(0,path.lastIndexOf('/')));
}

export function listWorkspace(path:string,filters:WorkspaceFilters,after:string,signal:AbortSignal,workflowsOnly=false) {
  const params=new URLSearchParams({path,...filters,after});
  if(workflowsOnly)params.set('workflows_only','true');
  return api<WorkspaceView>('workspace?'+params.toString(),undefined,signal);
}

export function WorkspaceFilterForm({initial=emptyWorkspaceFilters,disabled,onApply}:{
  initial?:WorkspaceFilters;disabled:boolean;onApply:(filters:WorkspaceFilters)=>void;
}) {
  const [filters,setFilters]=useState(initial);
  return <form className="workspace-browser-filters" onSubmit={event=>{event.preventDefault();if(!disabled)onApply(filters);}}>
    <input aria-label="按名称筛选" placeholder="名称包含" maxLength={255} value={filters.name}
      onChange={event=>setFilters({...filters,name:event.target.value})}/>
    <input aria-label="按扩展名筛选" placeholder="扩展名" maxLength={255} value={filters.suffix}
      onChange={event=>setFilters({...filters,suffix:event.target.value})}/>
    <select aria-label="条目类型" value={filters.kind}
      onChange={event=>setFilters({...filters,kind:event.target.value as WorkspaceFilters['kind']})}>
      <option value="all">所有类型</option><option value="file">文件</option><option value="directory">文件夹</option>
    </select>
    <button disabled={disabled}>筛选当前目录</button>
  </form>;
}

export function WorkspaceFileSelection({path,onOpen,onUseInput,busy}:{path:string;onOpen?:()=>void;onUseInput?:()=>void;busy:boolean}) {
  const id=useId();
  const [copied,setCopied]=useState('');
  const copy=async()=>{
    try{
      await navigator.clipboard.writeText(path);
      setCopied('已复制相对路径');
    }catch{
      setCopied('自动复制不可用，请选中下方路径手动复制。');
    }
  };
  return <div className="workspace-file-selection">
    <label htmlFor={id}>文件相对路径</label>
    <div>
      <input id={id} value={path} readOnly onFocus={event=>event.target.select()}/>
      <button type="button" onClick={()=>void copy()}><Copy size={14}/>复制路径</button>
      {onOpen&&<button type="button" disabled={busy} onClick={onOpen}><FolderOpen size={14}/>打开工作流</button>}
    </div>
    {onUseInput&&<button type="button" disabled={busy} onClick={onUseInput}><Plus size={14}/>用作节点输入</button>}
    {copied&&<p role="status">{copied}</p>}
  </div>;
}
