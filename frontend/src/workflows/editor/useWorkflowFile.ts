import {useCallback,useEffect,useRef,useState} from 'react';
import {ApiError,api} from '../../shared/api';
import {EditingSession,emptyLayout,workflowFileRef} from './editing';
import {errorFailure} from '../../shared/failures';
import {stable} from '../../shared/stable';
import type {CanvasLayout} from '../types';
import type {EditorWorkflow,WorkspaceWorkflow} from './types';

const SAVE_DELAY_MS=650;
const workflowEndpoint='workspace/workflows';

export function readWorkspaceWorkflow(path:string,signal?:AbortSignal) {
  return api<WorkspaceWorkflow>(`${workflowEndpoint}?${new URLSearchParams({path})}`,undefined,signal);
}

function knownRejection(error:unknown) {
  return error instanceof ApiError&&[400,401,403,404,413,422].includes(error.status);
}

function invalidWorkflow(error:unknown) {
  return error instanceof ApiError && error.failure.code==='INVALID_WORKFLOW';
}

export function hasLayoutSaveConflict(current:EditingSession<EditorWorkflow>) {
  return !!current.file&&!current.hasBusinessEdits&&current.failure instanceof ApiError&&
    current.failure.failure.code==='WORKFLOW_FILE_CHANGED';
}

export function useWorkflowFile<T extends EditorWorkflow>(enabled:boolean, initial:T) {
  const session=useRef(new EditingSession<T>(initial,emptyLayout()));
  const directory=useRef('');
  const writeFlight=useRef<Promise<void>|null>(null);
  const savingSuggestion=useRef(false);
  const suggestionRequest=useRef<{owner:EditingSession<T>;key:string;requestId:string}|null>(null);
  const copyRequest=useRef<{owner:EditingSession<T>;path:string;sequence:number;body:{path:string;workflow:T;layout:CanvasLayout;request_id:string;suggestion_id?:string}}|null>(null);
  const [stamp,setStamp]=useState(0);
  const redraw=useCallback(()=>setStamp(value=>value+1),[]);
  const setDefaultDirectory=useCallback((path:string)=>{directory.current=path;},[]);

  const install=(workflow:T,layout:CanvasLayout,file:WorkspaceWorkflow<T>|null)=>{
    session.current=new EditingSession(workflow,layout,file);
    copyRequest.current=null;
    suggestionRequest.current=null;
    redraw();
  };
  const capture=(workflow:T,layout:CanvasLayout,group?:string,suggestionId?:string)=>{
    const current=session.current;
    const corrected=invalidWorkflow(current.failure)&&stable(current.snapshot.workflow)!==stable(workflow);
    if(current.capture(workflow,layout,group,suggestionId)){
      if(corrected)current.failure=null;
      redraw();
    }
  };
  const markFailure=(error:unknown)=>{
    if(!session.current.dirty)session.current.sequence++;
    session.current.failure=error;redraw();
  };

  const persist=useCallback(async(drain=true,retry=false)=>{
    const current=session.current;
    if(retry){current.failure=null;redraw();}
    while(current===session.current){
      const pending=writeFlight.current;
      if(pending){
        await pending;
        if(drain)continue;
        break;
      }
      if(current.failure)throw current.failure;
      if(!current.dirty)break;
      const request=current.nextWrite(directory.current);
      const work=api<WorkspaceWorkflow<T>>(request.endpoint,request.body).then(file=>{
        if(current===session.current)current.accept(file,request.sequence,request.body.workflow,request.body.suggestion_id);
      }).catch(error=>{
        if(current===session.current){
          // A rejected definition can already have been edited while the save was pending.
          const superseded=invalidWorkflow(error)&&stable(request.body.workflow)!==stable(current.snapshot.workflow);
          current.failure=superseded?null:error;
          // A lost reply may follow a successful write. Replay the same request in that case.
          if(knownRejection(error))current.request=null;
        }
        throw error;
      }).finally(()=>{
        if(writeFlight.current===work)writeFlight.current=null;
        if(current===session.current)redraw();
      });
      writeFlight.current=work;
      await work;
      if(!drain)break;
    }
    if(current!==session.current)throw new Error('当前工作流已切换。');
    return current.file;
  },[redraw]);

  const waitForWrite=async()=>{await writeFlight.current?.catch(()=>{});};

  const saveSuggestion=async(workflow:T,layout:CanvasLayout,suggestionId:string,checkBase:()=>void)=>{
    const current=session.current;
    const earlierFailure=current.failure;
    savingSuggestion.current=true;
    try{
      await waitForWrite();
      checkBase();
      if(current.failure&&!hasLayoutSaveConflict(current)){
        if(!earlierFailure)throw current.failure;
        await persist(true,true).catch(error=>{if(!hasLayoutSaveConflict(current))throw error;});
        checkBase();
      }
      const reference=workflowFileRef(current.file);
      const savedLayout=current.file?{...layout,viewport:current.file.layout.viewport}:layout;
      const body={workflow,layout:savedLayout,suggestion_id:suggestionId,...(reference&&current.file
        ?{...reference,layout_base:current.file.layout}
        :{directory:directory.current,name:'新建工作流'})};
      const key=stable(body),previous=suggestionRequest.current;
      const request=previous?.owner===current&&previous.key===key?previous:{owner:current,key,requestId:crypto.randomUUID()};
      suggestionRequest.current=request;
      const file=await api<WorkspaceWorkflow<T>>(workflowEndpoint+(reference?'/update':'/create'),{...body,request_id:request.requestId});
      if(current!==session.current)throw new Error('当前工作流已切换。');
      current.capture(file.workflow,{...file.layout,viewport:layout.viewport},undefined,suggestionId);
      current.accept(file,current.sequence,file.workflow,suggestionId);
      suggestionRequest.current=null;
      return file;
    }catch(error){
      if(error instanceof ApiError&&error.status>=400&&error.status<500)suggestionRequest.current=null;
      throw error;
    }finally{
      savingSuggestion.current=false;
      redraw();
    }
  };

  useEffect(()=>{
    if(!enabled||savingSuggestion.current||!session.current.dirty||session.current.failure||writeFlight.current)return;
    const timer=window.setTimeout(()=>{if(!savingSuggestion.current)void persist(false).catch(()=>{});},SAVE_DELAY_MS);
    return ()=>window.clearTimeout(timer);
  },[enabled,stamp,persist]);

  useEffect(()=>{
    const warn=(event:BeforeUnloadEvent)=>{
      if(session.current.dirty){event.preventDefault();event.returnValue='';}
    };
    const pause=()=>session.current.activity(false);
    window.addEventListener('beforeunload',warn);
    window.addEventListener('blur',pause);
    return ()=>{window.removeEventListener('beforeunload',warn);window.removeEventListener('blur',pause);};
  },[]);

  const saveCopy=async(path:string)=>{
    const current=session.current;
    // A copy can recover the current canvas after an unsuccessful write to its original path.
    await writeFlight.current?.catch(()=>{});
    const existing=copyRequest.current;
    const request=existing?.path===path&&existing.owner===current?existing:{
      owner:current,path,sequence:current.sequence,body:{path,...structuredClone(current.snapshot),request_id:crypto.randomUUID(),
        suggestion_id:current.file?undefined:current.suggestionId},
    };
    copyRequest.current=request;
    try{
      const file=await api<WorkspaceWorkflow<T>>(workflowEndpoint,request.body);
      if(current!==session.current)throw new Error('当前工作流已切换。');
      current.accept(file,request.sequence,request.body.workflow,current.suggestionId);
      copyRequest.current=null;
      redraw();
      return file;
    }catch(error){
      if(knownRejection(error))copyRequest.current=null;
      throw error;
    }
  };

  const saved=session.current.file;
  const saveError=session.current.failure?errorFailure(session.current.failure):null;
  const saveState=saveError?'failed':session.current.dirty||writeFlight.current||savingSuggestion.current?'saving':saved?'saved':'idle';
  return {session,saved,saveState,saveError,install,capture,persist,saveCopy,waitForWrite,saveSuggestion,markFailure,
    setDefaultDirectory,
    defaultDirectory:()=>directory.current,
    rebind:(file:WorkspaceWorkflow<T>,workflow?:T)=>{
      const current=session.current;
      current.file=file;
      if(workflow){current.savedWorkflow=workflow;current.snapshot={...current.snapshot,workflow};}
      redraw();
    }} as const;
}
