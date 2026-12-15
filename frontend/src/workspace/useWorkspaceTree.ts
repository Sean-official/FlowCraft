import {useCallback,useEffect,useRef,useState} from 'react';
import {emptyWorkspaceFilters,listWorkspace,workspaceParent} from './WorkspaceControls';
import type {WorkspaceFilters} from './WorkspaceControls';
import {errorFailure} from '../shared/failures';
import {workspacePathAfterChange} from './types';
import type {Failure} from '../shared/failures';
import type {WorkspaceEntry,WorkspaceEntryChange,WorkspaceView} from './types';

type FolderPage = {
  view:WorkspaceView|null;
  cursors:readonly string[];
  loading:boolean;
  failure:Failure|null;
  revision:number;
  added?:WorkspaceEntry;
};

type TreeState = {
  directory:string;
  expanded:Set<string>;
  pages:Map<string,FolderPage>;
  filtered:{filters:WorkspaceFilters;page:FolderPage}|null;
  revision:number;
};

const firstPage:readonly string[]=[''];
const emptyPage:FolderPage={view:null,cursors:firstPage,loading:false,failure:null,revision:-1};
const filteredRequest=Symbol();

function reveal(expanded:Set<string>,path:string) {
  const next=new Set(expanded);
  for(let directory=path;directory;directory=workspaceParent(directory))next.add(directory);
  return next;
}

function pageAt(state:TreeState,path:string) {
  return path===state.directory&&state.filtered?state.filtered.page:state.pages.get(path);
}

export function folderEntries(page:FolderPage|undefined):WorkspaceEntry[] {
  const entries=page?.view?.entries??[];
  const added=page?.added;
  return added?[added,...entries.filter(entry=>entry.path!==added.path)]:entries;
}

export function workspaceEntryAfterChange(entry:WorkspaceEntry,change:WorkspaceEntryChange) {
  const path=workspacePathAfterChange(entry.path,change);
  return path===null?null:path===entry.path?entry:{...entry,path,name:path.split('/').at(-1)!};
}

function updatePage(state:TreeState,path:string,filters:WorkspaceFilters|null,update:(page:FolderPage)=>FolderPage) {
  if(filters){
    if(path!==state.directory||filters!==state.filtered?.filters)return state;
    return {...state,filtered:{filters,page:update(state.filtered.page)}};
  }
  const pages=new Map(state.pages);
  pages.set(path,update(pages.get(path)??emptyPage));
  return {...state,pages};
}

function remapPage(page:FolderPage,path:string,change:WorkspaceEntryChange,keepRenamedEntry:boolean) {
  const view=page.view&&{...page.view,path,parent:path?workspaceParent(path):null,
    entries:page.view.entries.flatMap(entry=>workspaceEntryAfterChange(entry,change)??[])};
  const renamed=keepRenamedEntry&&folderEntries(page).find(entry=>entry.path===change.path);
  const added=renamed||page.added;
  return {...page,view,
    added:added?workspaceEntryAfterChange(added,change)??undefined:undefined,loading:false,failure:null,revision:-1};
}

export default function useWorkspaceTree(initialDirectory='') {
  const [state,setState]=useState<TreeState>(()=>{
    const directory=initialDirectory.replaceAll('\\','/').replace(/\/+$/,'');
    return {directory,expanded:reveal(new Set(),directory),pages:new Map(),filtered:null,revision:0};
  });
  const requests=useRef(new Map<string|symbol,{path:string;controller:AbortController}>());
  const appliedChange=useRef<WorkspaceEntryChange|null>(null);

  useEffect(()=>{
    const current=requests.current;
    return ()=>{for(const {controller} of current.values())controller.abort();current.clear();};
  },[]);

  const read=useCallback(async(path:string,filters:WorkspaceFilters|null,cursors:readonly string[],revision:number,keepAdded=true)=>{
    const key=filters?filteredRequest:path;
    requests.current.get(key)?.controller.abort();
    const controller=new AbortController();
    requests.current.set(key,{path,controller});
    setState(previous=>updatePage(previous,path,filters,page=>({...page,loading:true,failure:null,revision})));
    try{
      const view=await listWorkspace(path,filters??emptyWorkspaceFilters,cursors.at(-1)??'',controller.signal);
      if(controller.signal.aborted)return;
      setState(previous=>{
        const next=updatePage(previous,path,filters,page=>{
          const added=keepAdded&&page.added;
          const complete=!view.truncated&&cursors.length===1;
          const confirmed=added&&(complete||view.entries.some(entry=>entry.path===added.path));
          return {view,cursors,loading:false,failure:null,revision,added:added&&!confirmed?added:undefined};
        });
        // A new page or external deletion can hide an ancestor of the selected directory.
        const prefix=path?path+'/':'';
        if(filters||path===previous.directory||!previous.directory.startsWith(prefix))return next;
        const branch=prefix+previous.directory.slice(prefix.length).split('/')[0];
        const containsBranch=(page:FolderPage|undefined)=>folderEntries(page).some(entry=>entry.path===branch&&entry.kind==='directory');
        return containsBranch(previous.pages.get(path))&&!containsBranch(next.pages.get(path))
          ?{...next,directory:path,filtered:null}:next;
      });
    }catch(error){
      if(!controller.signal.aborted)setState(previous=>updatePage(previous,path,filters,page=>({...page,loading:false,failure:errorFailure(error)})));
    }finally{
      if(requests.current.get(key)?.controller===controller)requests.current.delete(key);
    }
  },[]);

  useEffect(()=>{
    // Reachable branches revalidate after refresh. Collapsed branches stay cached until reopened.
    const pending=[''];
    while(pending.length){
      const path=pending.pop()!;
      const filters=path===state.directory?state.filtered?.filters??null:null;
      const page=pageAt(state,path);
      if(page?.revision!==state.revision||(page.loading&&!requests.current.has(filters?filteredRequest:path))){
        void read(path,filters,page?.cursors??firstPage,state.revision);
      }
      for(const entry of folderEntries(page)){
        if(entry.kind==='directory'&&state.expanded.has(entry.path))pending.push(entry.path);
      }
    }
  },[state,read]);

  const select=useCallback((path:string,toggle=false)=>{
    if(path!==state.directory)requests.current.get(filteredRequest)?.controller.abort();
    setState(previous=>{
      const expanded=reveal(previous.expanded,path);
      if(toggle&&previous.expanded.has(path))expanded.delete(path);
      return {...previous,directory:path,expanded,filtered:path===previous.directory?previous.filtered:null};
    });
  },[state.directory]);

  const applyFilters=(filters:WorkspaceFilters)=>{
    requests.current.get(filteredRequest)?.controller.abort();
    const active=filters.name||filters.suffix||filters.kind!=='all';
    if(!active)requests.current.get(state.directory)?.controller.abort();
    setState(previous=>{
      const {directory}=previous;
      const expanded=reveal(previous.expanded,directory);
      if(active)return {...previous,expanded,filtered:{filters,page:emptyPage}};
      return updatePage({...previous,expanded,filtered:null},directory,null,page=>page.cursors.length>1?emptyPage:{...page,revision:-1});
    });
  };

  const turnPage=(path:string,cursors:readonly string[])=>{
    const filters=path===state.directory?state.filtered?.filters??null:null;
    void read(path,filters,cursors,state.revision,false);
  };

  const applyChange=useCallback((change:WorkspaceEntryChange)=>{
    if(appliedChange.current===change)return false;
    appliedChange.current=change;
    const parent=workspaceParent(change.path);
    const mapped=(path:string)=>workspacePathAfterChange(path,change);
    const affected=(path:string)=>path===parent||mapped(path)!==path;
    for(const {path,controller} of requests.current.values())if(affected(path))controller.abort();
    setState(previous=>{
      const pages=new Map<string,FolderPage>();
      for(const [path,page] of previous.pages){
        const next=mapped(path);
        if(next!==null)pages.set(next,affected(path)?remapPage(page,next,change,path===parent):page);
      }
      const expanded=new Set<string>();
      for(const path of previous.expanded){
        const next=mapped(path);
        if(next!==null)expanded.add(next);
      }
      const selected=mapped(previous.directory);
      const filter=previous.filtered;
      const filtered=selected===null?null:filter&&affected(previous.directory)
        ?{...filter,page:remapPage(filter.page,selected,change,false)}:filter;
      return {...previous,directory:selected??parent,expanded,pages,filtered};
    });
    return true;
  },[]);

  const showEntry=(entry:WorkspaceEntry)=>{
    const directory=workspaceParent(entry.path);
    requests.current.get(directory)?.controller.abort();
    setState(previous=>updatePage(previous,directory,null,page=>({...page,added:entry,revision:-1})));
  };

  const refresh=useCallback(()=>setState(previous=>({...previous,revision:previous.revision+1})),[]);
  const collapseAll=useCallback(()=>{
    requests.current.get(filteredRequest)?.controller.abort();
    setState(previous=>({...previous,directory:'',expanded:new Set(),filtered:null}));
  },[]);

  return {
    directory:state.directory,expanded:state.expanded,filters:state.filtered?.filters,
    pageAt:(path:string)=>pageAt(state,path),select,collapseAll,turnPage,applyFilters,applyChange,showEntry,refresh,
  };
}
