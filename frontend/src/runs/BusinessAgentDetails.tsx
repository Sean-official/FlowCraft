import {purposeInputs} from '../workflows/purpose/operationCatalog';
import {purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import type {PurposeGraphNode, PurposeWorkflowSpec} from '../workflows/purpose/types';
import {fixedRecipe} from '../workflows/purpose/fixedRecipe';
import {isManagedArtifactPath,purposeExecutionLabel,resolveExecutionStep,purposeSourceLabel,runToolLabel} from './runLabels';
import {STATUS,type BusinessAgent,type Run} from './types';

export default function BusinessAgentDetails({run,node,agent,editable,onAdopt}:{
  run:Run;node:PurposeGraphNode;agent:BusinessAgent;editable?:PurposeWorkflowSpec|null;
  onAdopt:(graph:PurposeWorkflowSpec,stepId:string)=>void;
}) {
  const ports=purposeInputs(node);
  return <>
    {Object.entries(agent.waiting_inputs).map(([name,ref],index)=>{
      const label=ports.find(port=>port.name===name)?.label;
      const source=purposeSourceLabel(run.purpose_document,run.purpose_trace,ref);
      return <p key={name}>等待材料 · {label||`材料 ${index+1}`}
        {source&&<small>（来自{source}）</small>}</p>;
    })}
    {agent.waiting_for.length>0&&<p>等待完成 · {agent.waiting_for.map((id,index)=>{
      return purposeExecutionLabel(run.purpose_document,run.purpose_trace,id)||`前序步骤 ${index+1}`;
    }).join('、')}</p>}
    <ul aria-label="实际执行的步骤">{Object.entries(agent.steps).map(([id,step])=>{
      const {operation}=resolveExecutionStep(run.purpose_document,run.purpose_trace,id);
      const title=operation?purposeNodeTitle(operation):runToolLabel(step.tool);
      const recipe=editable&&fixedRecipe(editable,run,node.id,id);
      const materials=operation?.kind==='content'?Object.entries(operation.inputs):[];
      const materialLabel=(name:string)=>{
        const index=materials.findIndex(([id])=>id===name);
        return index<0?'本次绑定的材料':materials[index][1].label?.trim()||`材料 ${index+1}`;
      };
      return <li key={id}>{title} · {step.reused_from?'已复用':STATUS[step.status]||(step.calls?'已执行':'待执行')}
        {!!step.unconfirmed_requests&&<small> · 另有 {step.unconfirmed_requests} 条请求等待核对</small>}
        {!!step.decision?.tool_calls.length&&<ol>{step.decision.tool_calls.map(call=><li key={call.number}>
          {runToolLabel(call.tool)} · {call.status==='VERIFIED'?'结果已核验':STATUS[call.status]||'结果未确认'}
          <small> · {isManagedArtifactPath(call.source.path)?materialLabel(call.material):call.source.path}</small>
        </li>)}</ol>}
        {recipe&&<button className="button secondary" type="button" onClick={()=>onAdopt(recipe,id)}>采用为可编辑固定步骤</button>}
        <details className="intermediate-files"><summary>技术详情</summary>
          <p>执行 {step.calls} 次 · 模型请求 {step.model_calls} 次</p>
          {step.decision?.discoveries.map((entry,index)=><p key={index}>查询可用工具 · {entry.available.map(runToolLabel).join('、')||'无匹配项'}
            {!!entry.authorization_required.length&&` · 需授权 ${entry.authorization_required.map(runToolLabel).join('、')}`}</p>)}
          {step.decision?.reads?.map((entry,index)=><p key={index}>读取材料 · {materialLabel(entry.material)} ·
            {entry.segments.length?`片段 ${entry.segments.join('、')}`:'无匹配片段'}</p>)}
        </details>
      </li>;
    })}</ul>
  </>;
}
