import {purposeInputs} from '../workflows/purpose/operationCatalog';
import {purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import type {PurposeGraphNode, PurposeWorkflowSpec} from '../workflows/purpose/types';
import {fixedRecipe} from '../workflows/purpose/fixedRecipe';
import {dispatchRouteLabel,isManagedArtifactPath,purposeExecutionLabel,resolveExecutionStep,purposeSourceLabel,runToolLabel} from './runLabels';
import {STATUS,type BusinessAgent,type Run} from './types';

export default function BusinessAgentDetails({run,node,agent,editable,onAdopt}:{
  run:Run;node:PurposeGraphNode;agent:BusinessAgent;editable?:PurposeWorkflowSpec|null;
  onAdopt:(graph:PurposeWorkflowSpec,stepId:string)=>void;
}) {
  const ports=purposeInputs(node);
  return <>
    {Object.entries(agent.ready_inputs??{}).map(([name,ref],index)=>{
      const {operation}=resolveExecutionStep(run.purpose_document,run.purpose_trace,ref.node);
      const task=operation?.kind==='content'?operation.instruction.trim().split(/[。！？\n]/,1)[0]:undefined;
      const source=task&&task.length<=38?`「${task}」`:purposeSourceLabel(run.purpose_document,run.purpose_trace,ref);
      const label=ports.find(port=>port.name===name)?.label||`材料 ${index+1}`;
      return source?<p key={name}>「{label}」已就绪 · 来自{source}</p>:null;
    })}
    {Object.entries(agent.waiting_inputs).map(([name,ref],index)=>{
      const label=ports.find(port=>port.name===name)?.label;
      const source=purposeSourceLabel(run.purpose_document,run.purpose_trace,ref);
      return <p key={name}>正在等待「{label||`材料 ${index+1}`}」
        {source&&<small>（来自{source}）</small>}</p>;
    })}
    {agent.waiting_for.length>0&&<p>正在等待这些步骤完成 · {agent.waiting_for.map((id,index)=>{
      return purposeExecutionLabel(run.purpose_document,run.purpose_trace,id)||`前序步骤 ${index+1}`;
    }).join('、')}</p>}
    <ul aria-label="实际执行的步骤">{Object.entries(agent.steps).map(([id,step])=>{
      const {operation}=resolveExecutionStep(run.purpose_document,run.purpose_trace,id);
      const title=operation&&(operation.kind!==undefined||operation.tool===step.tool)
        ?purposeNodeTitle(operation):runToolLabel(step.tool);
      const recipe=editable&&fixedRecipe(editable,run,node.id,id);
      const materials=operation?.kind==='content'?Object.entries(operation.inputs):[];
      const materialLabel=(name:string)=>{
        const index=materials.findIndex(([id])=>id===name);
        return index<0?'本次绑定的材料':materials[index][1].label?.trim()||`材料 ${index+1}`;
      };
      return <li key={id}>{title} · {step.reused_from?'使用上次保存的结果':STATUS[step.status]||'状态未记录'}
        {step.decision?.dispatch?<p>执行分工 · {dispatchRouteLabel[step.decision.dispatch.route]} · {step.decision.dispatch.reason}
          {step.decision.dispatch.choice&&<> · {step.decision.dispatch.choice}</>}
          {step.decision.dispatch.confirmed&&<> · 已人工确认</>}
        </p>:step.decision?.status==='SUCCEEDED'&&<p>AI 在授权范围内选择工具，输出格式已通过检查。</p>}
        {!!step.unconfirmed_requests&&<small> · 有 {step.unconfirmed_requests} 次请求的结果需核对</small>}
        {!!step.decision?.tool_calls?.length&&<details className="intermediate-files"><summary>查看材料处理记录</summary>
          <ol>{step.decision.tool_calls.map(call=><li key={call.number}>
            {runToolLabel(call.tool)} · {call.status==='VERIFIED'?'结果已核验':STATUS[call.status]||'结果未确认'}
            <small> · {isManagedArtifactPath(call.source.path)?materialLabel(call.material):call.source.path}</small>
          </li>)}</ol>
        </details>}
        {recipe&&<button className="button secondary" type="button" onClick={()=>onAdopt(recipe,id)}>将这次做法保存为可编辑步骤</button>}
        <details className="intermediate-files"><summary>技术详情</summary>
          <p>执行步骤 <code>{id}</code> · 状态 <code>{step.status}</code></p>
          <p>执行 {step.calls} 次 · 模型请求 {step.model_calls} 次</p>
          {step.decision?.discoveries?.map((entry,index)=><p key={index}>查询可用工具 · {entry.available.map(runToolLabel).join('、')||'无匹配项'}
            {!!entry.authorization_required.length&&` · 需授权 ${entry.authorization_required.map(runToolLabel).join('、')}`}</p>)}
          {step.decision?.reads?.map((entry,index)=><p key={index}>读取材料 · {materialLabel(entry.material)} ·
            {entry.segments.length?`片段 ${entry.segments.join('、')}`:'无匹配片段'}</p>)}
        </details>
      </li>;
    })}</ul>
  </>;
}
