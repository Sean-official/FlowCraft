import type {ReactNode} from 'react';
import {ArrowUpRight, Flag, Play, X} from 'lucide-react';
import type {DeliverySnapshot, Run} from '../runs/types';
import {nodeFacts, publicSite, visibleFilename} from '../workflows/purpose/nodeFacts';
import {purposeNodeLabel} from '../workflows/purpose/nodeLabels';
import {purposeInputs, requiresWorkspaceFile} from '../workflows/purpose/operationCatalog';
import type {BoundaryKind} from '../workflows/purpose/canvas/graphModel';
import type {PurposeWorkflowSpec} from '../workflows/purpose/types';
import './boundary-inspector.css';

export function endCaption(count:number, run:Run|null, snapshot:DeliverySnapshot|null){
  if(run?.status==='SUCCEEDED'){
    if(!count)return '运行完成';
    if(snapshot?.run_id===run.run_id){
      if(snapshot.state==='available')return '已保存 '+snapshot.items.length+' 项';
      if(snapshot.state==='failed')return '交付保存失败';
      if(snapshot.state==='cleaned')return '成果已清理';
      if(snapshot.state==='unavailable')return '成果不可用';
      if(snapshot.state==='pending')return '尚未保存';
    }
    return '查看本次结果';
  }
  if(run)return '尚未完成';
  return count?'计划交付 '+count+' 项':'选择交付结果';
}

function workflowInputs(workflow:PurposeWorkflowSpec){
  return workflow.nodes.flatMap(node=>{
    const title=purposeNodeLabel(workflow,node);
    if(!node.kind&&node.tool.startsWith('browser.')){
      return [{id:node.id,title,detail:nodeFacts(node).map(fact=>fact.value).join(' · ')}];
    }
    const inputs=purposeInputs(node).flatMap(port=>{
      if(port.connectable===false&&(node.kind==='purpose'||!requiresWorkspaceFile(node,port.name)))return [];
      if(port.kind==='sha256'||workflow.bindings.some(binding=>
        binding.target.node===node.id&&binding.target.input===port.name))return [];
      const value=node.kind==='purpose'||node.kind==='content'?node.inputs[port.name]?.value:node.inputs[port.name];
      const name=port.kind==='url'?publicSite(value):visibleFilename(value);
      return name?[name]:[];
    });
    return inputs.length?[{id:node.id,title,detail:inputs.join('、')}]:[];
  });
}

export default function BoundaryInspector({kind,workflow,docked,close,configure,action,children}:{
  kind:BoundaryKind;workflow:PurposeWorkflowSpec;docked:boolean;close:()=>void;
  configure?:(id:string)=>void;action?:ReactNode;children?:ReactNode;
}){
  const start=kind==='start';
  const inputs=start?workflowInputs(workflow):[];
  const label=start?'开始 · 任务和材料':'结束 · 交付清单';
  return <section className="boundary-inspector" id="workflow-boundary-details" data-docked={docked} aria-label={label} tabIndex={-1}>
    <header>
      {start?<Play size={16}/>:<Flag size={16}/>}<h2>{label}</h2>
      {!start&&action}
      <button type="button" className="icon-button" aria-label={start?'收起任务和材料':'收起交付清单'} onClick={close}><X size={16}/></button>
    </header>
    <div className="boundary-body" data-edit-area>
      {start?<div className="workflow-inputs">
        <h3>{workflow.name}</h3>
        {inputs.length?inputs.map(({id,title,detail})=><div className="workflow-input" key={id}>
          <div><strong>{title}</strong><p>{detail}</p></div>
          {configure&&<button type="button" className="button secondary" aria-label={'配置'+title}
            onClick={()=>configure(id)}>配置<ArrowUpRight size={13}/></button>}
        </div>):<p>当前没有单独指定的输入材料。</p>}
      </div>:children}
    </div>
  </section>;
}
