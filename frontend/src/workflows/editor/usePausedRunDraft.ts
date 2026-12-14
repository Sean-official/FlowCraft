import {useEffect,useRef,useState} from 'react';
import {ApiError,api} from '../../shared/api';
import {errorFailure} from '../../shared/failures';
import type {Failure} from '../../shared/failures';
import {stable} from '../../shared/stable';
import type {PausedPlanPreview,Run,RunCheckpoint} from '../../runs/types';
import type {CanvasLayout,SubflowLayout} from '../types';
import type {PurposeWorkflowSpec} from '../purpose/types';
import {CanvasHistory} from './canvasHistory';
import {emptyLayout,retainedPositions,retainedSubflows} from './editing';

type Draft = RunCheckpoint & {workflow:PurposeWorkflowSpec;layout:CanvasLayout;runId:string};
type Preview = PausedPlanPreview & {binding:Omit<Draft,'runId'>;requestId:string};

export function usePausedRunDraft(run:Run|null,reloadRun:(id:string)=>Promise<Run>,reportError:(error:unknown)=>void){
  const [draft,setDraft]=useState<Draft|null>(null);
  const [preview,setPreview]=useState<Preview|null>(null);
  const [pending,setPending]=useState<'preview'|'apply'|null>(null);
  const [failure,setFailure]=useState<Failure|null>(null);
  const current=useRef<Draft|null>(null);
  const request=useRef<AbortController|null>(null);
  const edits=useRef(new CanvasHistory<PurposeWorkflowSpec>());

  const assign=(next:Draft|null)=>{
    current.current=next;setDraft(next);setPreview(null);setFailure(null);
  };
  useEffect(()=>{
    if(!draft||(run?.run_id===draft.runId&&run.version===draft.version&&run.checkpoint_id===draft.checkpoint_id&&run.status==='PAUSED'))return;
    assign(null);
    reportError(new ApiError({code:'PAUSED_PLAN_CHANGED',title:'运行状态已变化',message:'编辑时运行已更新。',
      next_step:'查看最新运行状态后再继续。'},409));
  },[draft,run?.run_id,run?.version,run?.checkpoint_id,run?.status,reportError]);
  useEffect(()=>()=>request.current?.abort(),[]);

  const start=()=>{
    if(current.current||request.current||run?.status!=='PAUSED'||!run.checkpoint_id||run.purpose_document?.schema_version!==5)return false;
    edits.current=new CanvasHistory<PurposeWorkflowSpec>();
    assign({runId:run.run_id,version:run.version,checkpoint_id:run.checkpoint_id,
      workflow:run.purpose_document,layout:run.editing_layout??emptyLayout()});
    return true;
  };
  const discard=()=>{if(!request.current)assign(null);};
  const change=(update:PurposeWorkflowSpec|((workflow:PurposeWorkflowSpec)=>PurposeWorkflowSpec),group?:string,
    layout=current.current?.layout)=>{
    const previous=current.current;
    if(!previous||!layout||request.current)return false;
    const workflow=typeof update==='function'?update(previous.workflow):update;
    const positions=retainedPositions(workflow,layout.positions);
    const subflows=retainedSubflows(workflow,layout.subflows??{});
    if(!edits.current.record({workflow:previous.workflow,...previous.layout},{workflow,positions,subflows},group))return false;
    assign({...previous,workflow,layout:{...layout,positions,subflows}});
    return true;
  };
  const movePositions=(positions:CanvasLayout['positions'])=>{
    const previous=current.current;
    if(previous)change(previous.workflow,undefined,{...previous.layout,positions});
  };
  const moveSubflow=(id:string,layout:SubflowLayout)=>{
    const previous=current.current;
    if(previous)change(previous.workflow,undefined,{...previous.layout,subflows:{...previous.layout.subflows,[id]:layout}});
  };
  const moveViewport=(viewport:NonNullable<CanvasLayout['viewport']>)=>{
    const previous=current.current;
    if(previous&&!request.current&&stable(previous.layout.viewport)!==stable(viewport)){
      assign({...previous,layout:{...previous.layout,viewport}});
    }
  };
  const moveHistory=(direction:'undo'|'redo')=>{
    const previous=current.current;
    if(!previous||request.current)return;
    const next=edits.current[direction]({workflow:previous.workflow,...previous.layout});
    if(next)assign({...previous,workflow:next.workflow,
      layout:{...previous.layout,positions:next.positions,subflows:next.subflows}});
  };
  const check=async()=>{
    if(!current.current||request.current)return;
    const {runId,...binding}=current.current;
    const controller=new AbortController();
    request.current=controller;setPending('preview');setPreview(null);setFailure(null);
    try{
      const result=await api<PausedPlanPreview>(`runs/${runId}/paused-edit/preview`,binding,controller.signal);
      if(!controller.signal.aborted)setPreview({...result,binding,requestId:crypto.randomUUID()});
    }catch(error){
      if(controller.signal.aborted)return;
      if(error instanceof ApiError&&error.status===409)await reloadRun(runId).catch(()=>null);
      setFailure(errorFailure(error));
    }finally{request.current=null;if(!controller.signal.aborted)setPending(null);}
  };
  const apply=async()=>{
    if(!current.current||!preview||request.current)return null;
    const {runId,...binding}=current.current;
    if(stable(binding)!==stable(preview.binding))return null;
    const controller=new AbortController();
    request.current=controller;setPending('apply');setFailure(null);
    try{
      const result=await api<RunCheckpoint>(`runs/${runId}/paused-edit`,{...binding,
        preview_digest:preview.preview_digest,request_id:preview.requestId},controller.signal);
      if(controller.signal.aborted)return null;
      assign(null);return {version:result.version,checkpoint_id:result.checkpoint_id};
    }catch(error){
      if(controller.signal.aborted)return null;
      const refreshed=await reloadRun(runId).catch(()=>null);
      if(refreshed&&(refreshed.checkpoint_id!==binding.checkpoint_id||refreshed.status!=='PAUSED')){
        assign(null);reportError(error);
      }else setFailure(errorFailure(error));
      return null;
    }finally{request.current=null;if(!controller.signal.aborted)setPending(null);}
  };
  return {draft,preview,pending,failure,start,discard,change,movePositions,moveSubflow,moveViewport,moveHistory,check,apply,
    canUndo:edits.current.canUndo,canRedo:edits.current.canRedo,
    finishGroup:()=>edits.current.finishGroup()};
}
