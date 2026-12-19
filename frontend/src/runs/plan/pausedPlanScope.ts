import {stable} from '../../shared/stable';
import {compareNodes, type PreviewChange} from '../../workflows/purpose/graphDiff';
import type {PurposeGraph, PurposeNode, PurposeTrace, PurposeWorkflowSpec} from '../../workflows/purpose/types';
import {isCompletedNodeStatus,type PausedPlanPreview,type Run} from '../types';

export const PAUSED_PLAN_MARKS = {
  changed:'有修改',
  recalculate:'重新计算',
  retained:'保留结果',
  pending:'待执行',
  affected:'受修改影响',
};
export type PausedPlanMark = keyof typeof PAUSED_PLAN_MARKS;
export type PausedPlanMarks = ReadonlyMap<string, ReadonlySet<PausedPlanMark>>;
export type PausedCanvasMarks = {nodes:PausedPlanMarks;subflows:ReadonlyMap<string, PausedPlanMarks>};
type ChangeTargets = Record<PreviewChange,{nodeId:string;stepId?:string}[]>;
export type PausedSuggestionSource = {nodeId:string;local:boolean;previousChanges?:PausedPlanPreview['changes']};

type Origin = PurposeTrace['steps'][string];
const originKey = ({node,step}:Origin) => JSON.stringify([node,step??null]);

function changeTargets(before:PurposeWorkflowSpec|undefined, workflow:PurposeWorkflowSpec, canvas:PausedCanvasMarks){
  const targets:ChangeTargets={added:[],removed:[],changed:[]};
  if(!before)return targets;
  for(const {spec,diff} of compareNodes(workflow,before,id=>!!canvas.nodes.get(id)?.has('changed'))){
    const nodeId=spec.id;
    if(diff)targets[diff].push({nodeId});
    if(spec.kind!=='purpose'||diff==='removed')continue;
    const old=before.nodes.find(node=>node.id===nodeId);
    const empty={nodes:[],order:[],bindings:[]};
    const previous=old?.kind==='purpose'&&old.subflow||empty;
    const marks=canvas.subflows.get(nodeId);
    for(const step of compareNodes(spec.subflow||empty,previous,id=>!!marks?.get(id)?.has('changed'))){
      if(step.diff)targets[step.diff].push({nodeId,stepId:step.spec.id});
    }
  }
  return targets;
}

function incoming(graph:PurposeGraph,id:string){
  return stable({bindings:(graph.bindings??[]).filter(edge=>edge.target.node===id).map(stable).sort(),
    order:(graph.order??[]).filter(edge=>edge.target===id).map(stable).sort()});
}

function mappedInputs(workflow:PurposeWorkflowSpec,card:PurposeNode,id:string){
  return stable((card.subflow?.input_map??[]).filter(mapping=>mapping.node===id).map(mapping=>{
    const binding=(workflow.bindings??[]).find(edge=>edge.target.node===card.id&&edge.target.input===mapping.port);
    return stable([mapping,binding?.source??card.inputs[mapping.port]]);
  }).sort());
}

export function pausedPlanScope(run:Run,workflow:PurposeWorkflowSpec,preview:PausedPlanPreview){
  const nextByOrigin=new Map(Object.entries(preview.purpose_trace.steps).map(([id,origin])=>[originKey(origin),id]));
  const pending=new Set(preview.pending_steps);
  const nextIds=new Set([...preview.retained_steps,...pending]);
  const stepOrder=new Set<string>();
  for(const node of workflow.nodes){
    const origins=node.kind==='purpose'?node.subflow?.nodes.map(step=>({node:node.id,step:step.id}))??[]:[{node:node.id}];
    for(const origin of origins){
      const id=nextByOrigin.get(originKey(origin))??origin.node;
      if(nextIds.has(id))stepOrder.add(id);
    }
  }
  for(const id of nextIds)stepOrder.add(id);
  // Compilation can rename authored execution steps. Runtime-inserted steps have only an execution ID.
  const nextStep=(id:string)=>{
    const origin=run.purpose_trace?.steps[id];
    const next=origin?nextByOrigin.get(originKey(origin)):id;
    return next&&nextIds.has(next)?next:undefined;
  };
  const repeated=new Set<string>();
  const removed:string[]=[];
  for(const id of preview.invalidated_steps){
    const next=nextStep(id);
    if(next&&pending.has(next))repeated.add(next);
    else removed.push(id);
  }
  const previousIds=run.schedule??Object.keys(run.nodes);
  const removedPending=previousIds.filter(id=>!nextStep(id)&&!removed.includes(id)&&!isCompletedNodeStatus(run.nodes[id]));
  const upcoming=preview.pending_steps.filter(id=>!repeated.has(id));
  const affected=new Set(preview.affected_steps);
  const changed=new Set((preview.changes??[]).map(change=>change.node_id).filter(Boolean));

  const nodes=new Map<string,Set<PausedPlanMark>>();
  const subflows=new Map<string,Map<string,Set<PausedPlanMark>>>();
  const mark=(origin:Origin,state:PausedPlanMark)=>{
    const {node,step}=origin;
    if(!nodes.has(node))nodes.set(node,new Set());
    nodes.get(node)!.add(state);
    if(!step)return;
    if(!subflows.has(node))subflows.set(node,new Map());
    const steps=subflows.get(node)!;
    if(!steps.has(step))steps.set(step,new Set());
    steps.get(step)!.add(state);
  };
  const originOf=(id:string)=>preview.purpose_trace.steps[id]??{node:id};
  for(const node of workflow.nodes){
    if(!changed.has(node.id))continue;
    mark({node:node.id},'changed');
    if(node.kind!=='purpose'||!node.subflow)continue;
    const oldWorkflow=run.purpose_document;
    const before=oldWorkflow?.nodes.find(previous=>previous.id===node.id);
    const oldFlow=before?.kind==='purpose'?before.subflow:undefined;
    for(const step of node.subflow.nodes){
      if(stable(oldFlow?.nodes.find(previous=>previous.id===step.id))!==stable(step)
        ||(oldFlow&&incoming(oldFlow,step.id)!==incoming(node.subflow,step.id))
        ||(before?.kind==='purpose'&&oldWorkflow&&mappedInputs(oldWorkflow,before,step.id)!==mappedInputs(workflow,node,step.id))){
        mark({node:node.id,step:step.id},'changed');
      }
    }
  }
  for(const id of repeated)mark(originOf(id),'recalculate');
  for(const id of preview.retained_steps)mark(originOf(id),'retained');
  for(const id of upcoming){
    const origin=originOf(id);
    mark(origin,'pending');
    const marks=origin.step?subflows.get(origin.node)?.get(origin.step):nodes.get(origin.node);
    if(affected.has(id)&&!marks?.has('changed'))mark(origin,'affected');
  }
  const canvas:PausedCanvasMarks={nodes,subflows};
  return {repeated:[...repeated],removed,removedPending,upcoming,affected,stepOrder:[...stepOrder],canvas,
    targets:changeTargets(run.purpose_document,workflow,canvas)};
}
