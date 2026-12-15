import {stable} from '../../shared/stable';
import type {PurposeTrace, PurposeWorkflowSpec} from '../../workflows/purpose/types';
import type {PausedPlanPreview, Run} from '../types';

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
export type PausedSuggestionSource = {nodeId:string;local:boolean;previousChanges?:PausedPlanPreview['changes']};

type Origin = PurposeTrace['steps'][string];
const originKey = ({node,step}:Origin) => JSON.stringify([node,step??null]);

export function pausedPlanScope(run:Run,workflow:PurposeWorkflowSpec,preview:PausedPlanPreview){
  const nextByOrigin=new Map(Object.entries(preview.purpose_trace.steps).map(([id,origin])=>[originKey(origin),id]));
  const pending=new Set(preview.pending_steps);
  const repeated=new Set<string>();
  const removed:string[]=[];
  for(const id of preview.invalidated_steps){
    const origin=run.purpose_trace?.steps[id];
    const next=origin?nextByOrigin.get(originKey(origin)):id;
    if(next&&pending.has(next))repeated.add(next);
    else removed.push(id);
  }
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
    const before=run.purpose_document?.nodes.find(previous=>previous.id===node.id);
    const oldSteps=before?.kind==='purpose'?before.subflow?.nodes:undefined;
    for(const step of node.subflow.nodes){
      if(stable(oldSteps?.find(previous=>previous.id===step.id))!==stable(step)){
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
  return {repeated:[...repeated],removed,upcoming,affected,canvas};
}
