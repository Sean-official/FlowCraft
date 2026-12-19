import {useEffect,useId,useRef,useState,type ReactNode} from 'react';
import {stable} from '../../shared/stable';
import {purposeExecutionLabel,resolveExecutionStep,resolveRunStep} from '../runLabels';
import type {PausedPlanPreview,Run} from '../types';
import {purposeNodeLabel} from '../../workflows/purpose/nodeLabels';
import {CHANGE_LABELS} from '../../workflows/purpose/graphDiff';
import type {PurposeWorkflowSpec} from '../../workflows/purpose/types';
import {pausedPlanScope} from './pausedPlanScope';
import type {PausedSuggestionSource} from './pausedPlanScope';
import PausedImpactGraph,{type ImpactGroup,type ImpactStep} from './PausedImpactGraph';
import './paused-plan.css';

export default function PausedPlanImpact({run,workflow,preview,scope,suggestion,onLocate,children}:{
  run:Run;workflow:PurposeWorkflowSpec;preview:PausedPlanPreview;scope:ReturnType<typeof pausedPlanScope>;
  onLocate:(nodeId:string,stepId?:string)=>void;
  suggestion?:PausedSuggestionSource;
  children?:ReactNode;
}){
  const summary=useRef<HTMLHeadingElement>(null);
  const detailsId=useId();
  const [expanded,setExpanded]=useState(!!preview.goals_changed);
  const cursor=useRef({added:0,removed:0,changed:0});
  useEffect(()=>{
    setExpanded(!!preview.goals_changed);
    cursor.current={added:0,removed:0,changed:0};
    summary.current?.focus({preventScroll:true});
  },[preview.preview_digest,preview.goals_changed]);
  const {repeated,removed,removedPending,upcoming,affected,stepOrder,targets}=scope;
  const source=suggestion?.local?'本地修改':'AI 建议';
  const previousChanges=new Set(suggestion?.previousChanges?.map(change=>stable(change)));
  const currentLabel=(id:string)=>resolveRunStep(run,id)?.label;
  const nextLabel=(id:string)=>purposeExecutionLabel(workflow,preview.purpose_trace,id)??currentLabel(id);
  const nextStep=(id:string):ImpactStep=>{
    const {owner,operation,index}=resolveExecutionStep(workflow,preview.purpose_trace,id);
    const origin=preview.purpose_trace.steps[id]??{node:id};
    const marks=origin.step?scope.canvas.subflows.get(origin.node)?.get(origin.step):scope.canvas.nodes.get(origin.node);
    return {id,label:nextLabel(id)??`计划中的第 ${stepOrder.indexOf(id)+1} 步`,
      changed:!!marks?.has('changed'),affected:affected.has(id),
      location:owner?{nodeId:owner.id,stepId:index>=0?operation?.id:undefined}:undefined};
  };
  const removedStep=(id:string):ImpactStep=>{
    const origin=run.purpose_trace?.steps[id]??{node:id};
    const location=targets.removed.find(item=>item.nodeId===origin.node&&(!item.stepId||item.stepId===origin.step));
    return {id,label:currentLabel(id)??'计划中的步骤',changed:false,affected:false,location};
  };
  const nodeLabel=(id:string)=>{
    const current=workflow.nodes.find(item=>item.id===id);
    if(current)return purposeNodeLabel(workflow,current);
    const previous=run.purpose_document?.nodes.find(item=>item.id===id);
    return previous&&run.purpose_document?purposeNodeLabel(run.purpose_document,previous):'工作流';
  };
  const groups:ImpactGroup[]=[
    {mark:'recalculate',title:'重新计算',steps:repeated.map(nextStep)},
    {mark:'retained',title:'保留结果',steps:preview.retained_steps.map(nextStep)},
    {mark:'pending',title:'待执行',steps:upcoming.map(nextStep)},
    {mark:'removed',title:'移除的已完成步骤',steps:removed.map(removedStep)},
    {mark:'removed',title:'已移除 · 尚未执行',steps:removedPending.map(removedStep)},
  ];
  const first=preview.changes?.find(change=>change.kind==='modified'&&
    (!change.node_id||targets.changed.some(item=>item.nodeId===change.node_id)));
  const more=(preview.changes?.length??0)-1;
  return <div className="paused-plan-impact" role="region" aria-label="修改影响">
    <div className="paused-plan-impact-heading">
      <h3 tabIndex={-1} ref={summary}>{suggestion?`${source} · ${nodeLabel(suggestion.nodeId)}`:'手动编辑预览'}</h3>
      <p>保留 {preview.retained_steps.length} 步 · 重算 {repeated.length} 步 · 待执行 {upcoming.length} 步</p>
      <div className="impact-change-key" role="group" aria-label="在原画布中定位变动">
        {(['added','removed','changed'] as const).map(kind=>{
          const items=targets[kind];
          if(!items.length)return null;
          const label=CHANGE_LABELS[kind];
          const action=items.length>1?`逐个定位${label}的节点`:`定位${label}的节点`;
          return <button type="button" className="impact-change-link" key={kind} data-change={kind}
            title={action} aria-label={`${action}，共 ${items.length} 个`} onClick={()=>{
              const {nodeId,stepId}=items[cursor.current[kind]++%items.length];
              onLocate(nodeId,stepId);
            }}>{label} {items.length}</button>;
        })}
      </div>
      <button type="button" className="button secondary" aria-expanded={expanded} aria-controls={detailsId}
        onClick={()=>setExpanded(open=>!open)}>{expanded?'收起明细':'展开明细'}</button>
    </div>
    {!expanded&&first&&<p className="impact-field-summary">
      <strong>{nodeLabel(first.node_id)} · {first.field}</strong>
      <span>{first.before||'未设置'} → {first.after||'未设置'}</span>
      {more>0&&<small>另有 {more} 项变更</small>}
    </p>}
    {children}
    {!!preview.invalidated_breakpoints?.length&&<section className="paused-invalidated-stops" aria-label="将移除的停点">
      <strong>确认后移除以下停点</strong>
      <ul>{preview.invalidated_breakpoints.map(id=><li key={id}>{currentLabel(id)??'计划中的停点'}</li>)}</ul>
    </section>}
    <div hidden={!expanded} id={detailsId} className="paused-plan-impact-scroll" tabIndex={0} role="region" aria-label="变更和执行步骤">
      {!!preview.changes?.length&&<table className="paused-plan-diff">
        <caption>与暂停时的计划比较</caption>
        <thead><tr><th scope="col">修改项</th><th scope="col">修改前</th><th scope="col">修改后</th></tr></thead>
        <tbody>{preview.changes.map((change,index)=>{
          const {node_id,field,before,after}=change;
          const editedBy=suggestion&&(node_id!==suggestion.nodeId||previousChanges.has(stable(change))?'手动编辑':source);
          return <tr key={`${node_id}/${field}/${index}`}>
            <th scope="row"><span>{nodeLabel(node_id)}</span><small>{field}{editedBy&&` · ${editedBy}`}</small></th>
            <td>{before||'未设置'}</td><td>{after||'未设置'}</td>
          </tr>;
        })}</tbody>
      </table>}
      {expanded&&<PausedImpactGraph key={preview.preview_digest} groups={groups} order={stepOrder} edges={preview.execution_edges} onLocate={onLocate}/>}
    </div>
  </div>;
}
