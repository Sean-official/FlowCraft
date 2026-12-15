import {useEffect,useId,useRef,useState} from 'react';
import {stable} from '../../shared/stable';
import {purposeExecutionLabel,resolveExecutionStep,resolveRunStep} from '../runLabels';
import type {PausedPlanPreview,Run} from '../types';
import {purposeNodeLabel} from '../../workflows/purpose/nodeLabels';
import type {PurposeWorkflowSpec} from '../../workflows/purpose/types';
import {pausedPlanScope} from './pausedPlanScope';
import type {PausedSuggestionSource} from './pausedPlanScope';
import './paused-plan.css';

export default function PausedPlanImpact({run,workflow,preview,scope,suggestion,onLocate}:{
  run:Run;workflow:PurposeWorkflowSpec;preview:PausedPlanPreview;scope:ReturnType<typeof pausedPlanScope>;
  onLocate:(nodeId:string,stepId?:string)=>void;
  suggestion?:PausedSuggestionSource;
}){
  const summary=useRef<HTMLHeadingElement>(null);
  const detailsId=useId();
  const [expanded,setExpanded]=useState(true);
  useEffect(()=>{setExpanded(true);summary.current?.focus({preventScroll:true});},[preview.preview_digest]);
  const {repeated,removed,upcoming,affected}=scope;
  const source=suggestion?.local?'本地修改':'AI 建议';
  const previousChanges=new Set(suggestion?.previousChanges?.map(change=>stable(change)));
  const currentLabel=(id:string)=>resolveRunStep(run,id)?.label;
  const nextLabel=(id:string)=>purposeExecutionLabel(workflow,preview.purpose_trace,id)??currentLabel(id);
  const stepLink=(id:string,title:string|undefined,removed:boolean)=>{
    const {owner,operation,index}=resolveExecutionStep(workflow,preview.purpose_trace,id);
    if(removed||!owner||!title)return title??'计划中的步骤';
    return <button type="button" className="impact-locate" aria-label={`在画布中定位 · ${title}`}
      onClick={()=>onLocate(owner.id,index>=0?operation?.id:undefined)}>{title}</button>;
  };
  const nodeLabel=(id:string)=>{
    const current=workflow.nodes.find(item=>item.id===id);
    if(current)return purposeNodeLabel(workflow,current);
    const previous=run.purpose_document?.nodes.find(item=>item.id===id);
    return previous&&run.purpose_document?purposeNodeLabel(run.purpose_document,previous):'工作流';
  };
  const groups=[
    {mark:'recalculate',title:'重新计算',steps:repeated,label:nextLabel},
    {mark:'retained',title:'保留结果',steps:preview.retained_steps,label:nextLabel},
    {mark:'pending',title:'待执行',steps:upcoming,label:nextLabel},
    {mark:'removed',title:'移除的已完成步骤',steps:removed,label:currentLabel},
  ] as const;
  return <div className="paused-plan-impact" role="region" aria-label="修改影响">
    <div className="paused-plan-impact-heading">
      <h3 tabIndex={-1} ref={summary}>{suggestion?`${source} · ${nodeLabel(suggestion.nodeId)}`:'手动编辑预览'}</h3>
      <p>保留 {preview.retained_steps.length} 步 · 重算 {repeated.length} 步 · 待执行 {upcoming.length} 步</p>
      <button type="button" className="button secondary" aria-expanded={expanded} aria-controls={detailsId}
        onClick={()=>setExpanded(open=>!open)}>{expanded?'收起明细':'展开明细'}</button>
    </div>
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
      <div className="paused-plan-impact-groups">
        {groups.map(({mark,title,steps,label})=>steps.length>0&&<section key={title} aria-label={title} data-plan-mark={mark}>
          <strong>{title} · {steps.length} 步</strong>
          <ul>{steps.map(id=><li key={id}>{stepLink(id,label(id),mark==='removed')}
            {mark==='pending'&&affected.has(id)&&<span className="paused-plan-mark" data-plan-mark="affected">受修改影响</span>}
          </li>)}</ul>
        </section>)}
      </div>
      {!!preview.invalidated_breakpoints?.length&&<section className="paused-invalidated-stops" aria-label="将移除的停点">
        <strong>确认后移除以下停点</strong>
        <ul>{preview.invalidated_breakpoints.map(id=><li key={id}>{currentLabel(id)??'计划中的停点'}</li>)}</ul>
      </section>}
    </div>
  </div>;
}
