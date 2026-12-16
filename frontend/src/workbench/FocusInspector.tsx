import {Boxes, Settings2, Workflow} from 'lucide-react';
import {STATUS} from '../runs/types';
import {purposeNodeLabel,purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import {nodeFacts,publicSite,visibleFilename,type NodeFact} from '../workflows/purpose/nodeFacts';
import {canvasNodeId} from '../workflows/purpose/canvas/graphLayout';
import {purposeInputs,purposeOutputs} from '../workflows/purpose/operationCatalog';
import type {PurposeCapability,PurposeRunProgress,PurposeWorkflowSpec} from '../workflows/purpose/types';

type Props={
  workflow:PurposeWorkflowSpec;
  selected?:string|null;
  step?:string;
  progress?:PurposeRunProgress;
  runFacts:ReadonlyMap<string,NodeFact>;
  capabilities?:readonly PurposeCapability[];
  inspect?:()=>void;
};

function Field({name,value}:{name:string;value:string}){
  return <div><dt>{name}</dt><dd title={value}>{value}</dd></div>;
}

export default function FocusInspector({workflow,selected,step,progress,runFacts,capabilities,inspect}:Props){
  const owner=workflow.nodes.find(node=>node.id===selected);
  const subflow=owner?.kind==='purpose'?owner.subflow:null;
  const child=step&&subflow?.nodes.find(node=>node.id===step);
  const node=child||owner;
  if(!node||!owner)return <section className="focus-inspector" aria-label="工作流概览">
    <h2><Workflow size={18}/>工作流概览</h2>
    <dl>
      <Field name="节点" value={workflow.nodes.length+' 个'}/>
      <Field name="计划交付" value={workflow.deliverables.map(item=>item.name).join('、')||'尚未设置'}/>
      <Field name="查看详情" value="选择画布中的节点，查看输入和去向"/>
    </dl>
  </section>;

  const graph=child&&subflow?subflow:workflow;
  const sources=new Set<string>(),destinations=new Set<string>();
  const lookup=(id:string)=>graph.nodes.find(entry=>entry.id===id);
  for(const {source,target} of graph.bindings){
    const before=lookup(source.node),after=lookup(target.node);
    if(target.node===node.id&&before)sources.add(purposeNodeLabel(graph,before));
    if(source.node===node.id&&after)destinations.add(purposeNodeLabel(graph,after));
  }
  for(const port of purposeInputs(node,workflow.schema_version===4)){
    if(graph.bindings.some(binding=>binding.target.node===node.id&&binding.target.input===port.name))continue;
    const value=node.kind==='purpose'||node.kind==='content'?node.inputs[port.name]?.value:node.inputs[port.name];
    const isPath=(port.kind==='path'&&port.connectable!==false)||typeof value==='object';
    const path=isPath?visibleFilename(value):null;
    if(path)sources.add(path);
    else if(port.kind==='url'&&value)sources.add(publicSite(value)||'指定网页');
  }
  if(child&&subflow){
    if(subflow.input_map.some(input=>input.node===node.id))sources.add('目标输入');
    if(Object.values(subflow.output_map).some(output=>output.node===node.id))destinations.add('目标输出');
  }else{
    for(const item of workflow.deliverables)if(item.source.node===node.id)destinations.add('交付 · '+item.name);
  }
  const group=progress?.purposes?.[owner.id];
  const state=child?group?.steps[child.id]:group?.status??progress?.nodes?.[node.id];
  const outputs=purposeOutputs(node,{capabilities,historical:workflow.schema_version===4})
    .filter(port=>port.kind!=='sha256').map(port=>port.label);
  const file=!node.kind?visibleFilename(node.inputs.target):undefined;
  const output=file||outputs.join('、')||'未设置输出';
  const receipt=runFacts.get(canvasNodeId(node.id,child?owner.id:undefined));
  const rules=!node.kind&&node.tool==='data.transform'?nodeFacts(node).map(item=>item.detail||item.value).join(' · '):'';
  const summary=state?[STATUS[state]||'状态待确认',file,receipt?.value!==file?receipt?.value:undefined,
    !file&&!receipt?rules||output:undefined].filter(Boolean).join(' · '):rules||output;
  const title=purposeNodeTitle(node);
  return <section className="focus-inspector" aria-label="所选节点概览">
    <h2 title={title}><Boxes size={18}/><span>{title}</span></h2>
    <dl>
      <Field name="输入来源" value={[...sources].join('、')||'节点配置'}/>
      <Field name={state?'当前状态':rules?'处理规则':'输出内容'} value={summary}/>
      <Field name="输出去向" value={[...destinations].join('、')||(file?'项目文件':'尚未连接')}/>
    </dl>
    {inspect&&<button className="button secondary" type="button" onClick={inspect}><Settings2 size={15}/>配置节点</button>}
  </section>;
}
