import {useEffect,useRef,useState} from 'react';
import {ApiError,api} from '../../shared/api';
import {errorFailure} from '../../shared/failures';
import type {Failure} from '../../shared/failures';
import {stable} from '../../shared/stable';
import type {GoalReview,PausedPlanPreview,Run,RunCheckpoint} from '../../runs/types';
import type {PausedSuggestionSource} from '../../runs/plan/pausedPlanScope';
import type {CanvasLayout,SubflowLayout} from '../types';
import type {PurposeOperation,PurposeTrace,PurposeWorkflowSpec} from '../purpose/types';
import {CanvasHistory} from './canvasHistory';
import {emptyLayout,retainedPositions,retainedSubflows} from './editing';

type Draft = RunCheckpoint & {workflow:PurposeWorkflowSpec;layout:CanvasLayout;runId:string};
type Binding = Omit<Draft,'runId'>;
type SuggestionInput = {node_id:string;instruction:string;local_only?:true};
type Preview = PausedPlanPreview & {binding:Binding;requestId:string;suggestion?:PausedSuggestionSource;goalFix?:boolean};
type Suggestion = Pick<Binding,'workflow'|'layout'> & {preview:PausedPlanPreview;previous_changes?:PausedPlanPreview['changes']};

function samePause(run:Run|null,draft:Draft){
  return run?.run_id===draft.runId&&run.version===draft.version&&run.checkpoint_id===draft.checkpoint_id&&run.status==='PAUSED';
}

function correctedStep(workflow:PurposeWorkflowSpec,trace:PurposeTrace|undefined,review:GoalReview) {
  const origin=trace?.steps[review.step];
  if(!origin||!review.patch)return workflow;
  const field=review.kind==='selection'?'selection':'rules';
  const value=review.patch[field];
  if(!value||review.kind==='match_once')return workflow;
  const update=(step:PurposeOperation):PurposeOperation=>{
    if(step.kind||step.tool!==(field==='rules'?'data.transform':'json.select')
      ||!step.goal_checks?.some(goal=>goal.kind===review.kind))return step;
    return {...step,inputs:{...step.inputs,[field]:value}};
  };
  return {...workflow,nodes:workflow.nodes.map(node=>{
    if(node.id!==origin.node)return node;
    if(node.kind==='purpose'&&node.subflow&&origin.step){
      const port=review.input_port;
      if(port){
        const links=node.subflow.input_map.filter(m=>m.port===port);
        if(links.length!==1||links[0].node!==origin.step||links[0].input!==field||!node.inputs[port])return node;
        return {...node,inputs:{...node.inputs,[port]:{...node.inputs[port],value}}};
      }
      return {...node,subflow:{...node.subflow,
        nodes:node.subflow.nodes.map(step=>step.id===origin.step?update(step):step)}};
    }
    return node.kind==='purpose'||origin.step?node:update(node);
  })};
}

export function usePausedRunDraft(run:Run|null,reloadRun:(id:string)=>Promise<Run>,reportError:(error:unknown)=>void){
  const [draft,setDraft]=useState<Draft|null>(null);
  const [preview,setPreview]=useState<Preview|null>(null);
  const [pending,setPending]=useState<'preview'|'suggest'|'apply'|null>(null);
  const [failure,setFailure]=useState<Failure|null>(null);
  const current=useRef<Draft|null>(null);
  const request=useRef<AbortController|null>(null);
  const edits=useRef(new CanvasHistory<PurposeWorkflowSpec>());

  const assign=(next:Draft|null)=>{
    current.current=next;setDraft(next);setPreview(null);setFailure(null);
  };
  useEffect(()=>{
    if(!draft||samePause(run,draft))return;
    request.current?.abort();
    request.current=null;setPending(null);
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
    if(previous&&!preview&&!request.current&&stable(previous.layout.viewport)!==stable(viewport)){
      const next={...previous,layout:{...previous.layout,viewport}};
      current.current=next;setDraft(next);
    }
  };
  const moveHistory=(direction:'undo'|'redo')=>{
    const previous=current.current;
    if(!previous||request.current)return;
    const next=edits.current[direction]({workflow:previous.workflow,...previous.layout});
    if(next)assign({...previous,workflow:next.workflow,
      layout:{...previous.layout,positions:next.positions,subflows:next.subflows}});
  };
  const closePreview=()=>{
    if(request.current)return;
    if(preview?.suggestion)moveHistory('undo');
    else setPreview(null);
  };
  const inspect=async(suggestion?:SuggestionInput,goalFix?:string)=>{
    const previous=current.current;
    if(!previous||request.current)return;
    const {runId,...binding}=previous;
    const controller=new AbortController();
    request.current=controller;setPending(suggestion?'suggest':'preview');setPreview(null);setFailure(null);
    try{
      const endpoint=`runs/${runId}/paused-edit/`;
      if(suggestion){
        const {workflow,layout,preview:result,previous_changes}=await api<Suggestion>(endpoint+'suggest',
          {...binding,...suggestion,request_id:crypto.randomUUID()},controller.signal);
        if(controller.signal.aborted||current.current!==previous)return;
        if(!edits.current.record({workflow:previous.workflow,...previous.layout},{workflow,...layout})){
          setFailure({code:'PAUSED_SUGGESTION_EMPTY',title:'草稿未发生修改',message:'所选节点的配置保持原样。',
            next_step:'补充具体的修改要求，或手动调整参数。'});
          return;
        }
        const next={...binding,workflow,layout};
        assign({...next,runId});
        setPreview({...result,binding:next,requestId:crypto.randomUUID(),
          suggestion:{nodeId:suggestion.node_id,local:!!suggestion.local_only,previousChanges:previous_changes}});
      }else{
        const result=await api<PausedPlanPreview>(endpoint+'preview',binding,controller.signal);
        if(!controller.signal.aborted&&current.current===previous){
          setPreview({...result,binding,requestId:crypto.randomUUID(),goalFix:!!goalFix,
            suggestion:goalFix?{nodeId:goalFix,local:true}:undefined});
        }
      }
    }catch(error){
      if(controller.signal.aborted)return;
      if(error instanceof ApiError&&error.status===409){
        const refreshed=await reloadRun(runId).catch(()=>null);
        if(refreshed&&!samePause(refreshed,previous)){
          if(current.current===previous){assign(null);reportError(error);}
          return;
        }
      }
      if(!controller.signal.aborted&&current.current===previous)setFailure(errorFailure(error));
    }finally{
      if(request.current===controller){request.current=null;setPending(null);}
    }
  };
  const apply=async()=>{
    const previous=current.current;
    if(!previous||!preview||request.current||preview.goal_reviews?.length)return null;
    const {runId,...binding}=previous;
    if(stable(binding)!==stable(preview.binding))return null;
    const controller=new AbortController();
    request.current=controller;setPending('apply');setFailure(null);
    try{
      const result=await api<RunCheckpoint>(`runs/${runId}/paused-edit`,{...binding,
        preview_digest:preview.preview_digest,request_id:preview.requestId},controller.signal);
      if(controller.signal.aborted||current.current!==previous)return null;
      assign(null);return {version:result.version,checkpoint_id:result.checkpoint_id};
    }catch(error){
      if(controller.signal.aborted)return null;
      const refreshed=await reloadRun(runId).catch(()=>null);
      if(controller.signal.aborted||current.current!==previous)return null;
      if(refreshed&&!samePause(refreshed,previous)){
        assign(null);reportError(error);
      }else{
        if(error instanceof ApiError&&error.status===409)setPreview(null);
        setFailure(errorFailure(error));
      }
      return null;
    }finally{
      if(request.current===controller){request.current=null;setPending(null);}
    }
  };
  const previewGoalFix=()=>{
    const review=run?.goal_review;
    const id=review&&run?.purpose_trace?.steps[review.step]?.node;
    if(!review||!id||!current.current||!run||!samePause(run,current.current))return;
    if(change(workflow=>correctedStep(workflow,run.purpose_trace,review)))void inspect(undefined,id);
    else setFailure({code:'GOAL_REPAIR_UNAVAILABLE',title:'无法直接应用建议',message:'无法定位对应步骤。',
      next_step:'请核对这一步的处理参数和材料。'});
  };
  return {draft,preview,pending,failure,start,discard,change,movePositions,moveSubflow,moveViewport,moveHistory,closePreview,apply,previewGoalFix,
    check:()=>inspect(),suggest:(node_id:string,instruction:string,localOnly:boolean)=>
      inspect({node_id,instruction,local_only:localOnly?true:undefined}),
    canUndo:edits.current.canUndo,canRedo:edits.current.canRedo,
    finishGroup:()=>edits.current.finishGroup()};
}
