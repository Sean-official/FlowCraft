import {purposeExecutionLabel,resolveRunStep} from '../runLabels';
import type {PausedPlanPreview,Run} from '../types';
import type {PurposeWorkflowSpec} from '../../workflows/purpose/types';

export default function PausedPlanImpact({run,workflow,preview}:{
  run:Run;workflow:PurposeWorkflowSpec;preview:PausedPlanPreview;
}){
  const nextByOrigin=new Map(Object.entries(preview.purpose_trace.steps).map(([id,origin])=>
    [JSON.stringify([origin.node,origin.step]),id]));
  const pending=new Set(preview.pending_steps);
  const repeated=new Set<string>();
  const removed:string[]=[];
  for(const id of preview.invalidated_steps){
    const origin=run.purpose_trace?.steps[id];
    const next=origin?nextByOrigin.get(JSON.stringify([origin.node,origin.step])):id;
    if(next&&pending.has(next))repeated.add(next);
    else removed.push(id);
  }
  const currentLabel=(id:string)=>resolveRunStep(run,id)?.label;
  const nextLabel=(id:string)=>purposeExecutionLabel(workflow,preview.purpose_trace,id)??currentLabel(id);
  const groups=[
    {title:'重新计算',steps:[...repeated],label:nextLabel},
    {title:'保留结果',steps:preview.retained_steps,label:nextLabel},
    {title:'待执行',steps:preview.pending_steps.filter(id=>!repeated.has(id)),label:nextLabel},
    {title:'移除的已完成步骤',steps:removed,label:currentLabel},
  ];
  return <div className="paused-plan-impact" role="region" aria-label="修改影响">
    {!repeated.size&&<p>已完成的步骤无需重算。</p>}
    <div className="paused-plan-impact-groups">
      {groups.map(({title,steps,label})=>steps.length>0&&<section key={title} aria-label={title}>
        <strong>{title} · {steps.length} 步</strong>
        <ul>{steps.map(id=><li key={id}>{label(id)??'计划中的步骤'}</li>)}</ul>
      </section>)}
    </div>
  </div>;
}
