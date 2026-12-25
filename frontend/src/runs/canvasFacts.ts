import {canvasNodeId} from '../workflows/purpose/canvas/graphLayout';
import {visibleFilename,type NodeFact} from '../workflows/purpose/nodeFacts';
import {displayNodeStatus,runFailure} from './failures';
import {dispatchRouteLabel,formatRecordGroupName,projectResultPath,resolveExecutionStep,stepDispatch} from './runLabels';
import {isCompletedNodeStatus,nodeArtifact,type Run} from './types';
import type {BackgroundSummary} from './BackgroundActivity';

type Inserted=Record<string,{id:string;parent?:string}>;

/** Use execution identities only for lookup. Preview rows are never total row counts. */
export function canvasRunFacts(run:Run|null,workspace?:string,inserted?:Inserted,background?:Map<string,BackgroundSummary>){
  const facts=new Map<string,NodeFact>();
  if(!run||run.format_retired)return facts;
  const failure=runFailure(run);
  for(const id of Object.keys(run.nodes)){
    const origin=run.purpose_trace?.steps[id];
    const added=inserted?.[id];
    const key=added?canvasNodeId(added.id,added.parent)
      :origin?.step?canvasNodeId(origin.step,origin.node):origin?.node??id;
    const state=displayNodeStatus(run,id);
    const step=background?.get(id);
    if(step?.runId===run.run_id && step.version===run.version && (step.app||step.phase)){
      facts.set(key,{label:'应用',value:step.app||'后台应用',applicationStep:step});
    }
    const decision=run.plan_decision;
    const collection=run.browser_collection_progress?.[id];
    const dispatch=stepDispatch(run,id);
    const badge=dispatch&&{route:dispatch.route,label:decision?.node_id===id&&decision.recommended
      ?'AI 建议':dispatchRouteLabel[dispatch.route]};
    const output=run.outputs[id];
    const asset=nodeArtifact(output)?output:output?.path;
    if(decision?.node_id===id){
      facts.set(key,{dispatch:badge,label:'需确认',value:decision.kind==='browser_archive'?'是否使用归档资料'
        :decision.kind==='browser_page'?'是否从第 '+decision.page_number+' 页继续'
        :decision.kind==='chart_type'?'是否改用条形图'
        :decision.kind==='column_binding'?'确认'+(decision.column_usage||'使用')+'列'
        :decision.kind==='material_dispatch'?(decision.option_labels?.[decision.recommended??'']||'选择处理依据')
        :decision.options?.length?'请选择要处理的数据':'请核对计划调整'});
    }else if(state==='UNKNOWN'||state==='MODEL_UNCONFIRMED'){
      facts.set(key,{label:'待核对',value:'先检查上次操作是否生效'});
    }else if(state==='WAITING_APPROVAL'){
      facts.set(key,{label:'待审批',value:'确认后才会继续操作'});
    }else if(failure?.node_id===id&&failure.title){
      facts.set(key,{label:'问题',value:failure.title});
    }else if(state==='PAUSED'){
      facts.set(key,{label:'停点',value:run.paused_before===id?'继续后执行这一步':'等待继续运行'});
    }else if(dispatch){
      facts.set(key,{dispatch:badge,label:dispatch.confirmed?'已确认':'依据',value:dispatch.choice??dispatch.reason,
        detail:dispatch.reason+(dispatch.choice?' · '+dispatch.choice:'')});
    }else if(collection){
      const {operation}=resolveExecutionStep(run.purpose_document,run.purpose_trace,id);
      const pages=operation&&!operation.kind&&operation.tool==='browser.collect_pages';
      const missing=collection.missing?' · '+collection.missing+' 处未公开':'';
      facts.set(key,{label:'已核实',value:collection.collected+(pages?' 页':' 条记录')+missing});
    }else if(run.current_action?.node===id&&run.current_action.total>0&&state==='RUNNING'){
      facts.set(key,{label:'应用操作',value:'第 '+run.current_action.step+' / '+run.current_action.total+' 步'});
    }else if(state&&isCompletedNodeStatus(state)&&nodeArtifact(asset)){
      const {operation}=resolveExecutionStep(run.purpose_document,run.purpose_trace,id);
      const target=operation&&!operation.kind?operation.inputs.target:undefined;
      const relative=projectResultPath(asset.path,workspace);
      const name=visibleFilename(relative);
      if(name&&typeof target==='string'&&relative===target.replaceAll('\\','/')){
        facts.set(key,{label:state==='REUSED'?'复用':'已保存',value:name,detail:relative});
      }
    }
  }
  for(const change of run.plan_revisions??[]){
    if(change.superseded||!change.selected)continue;
    if(change.method==='column_binding'){
      const origin=run.purpose_trace?.steps[change.node_id];
      const key=origin?.step?canvasNodeId(origin.step,origin.node):origin?.node??change.node_id;
      if(!facts.has(key))facts.set(key,{label:'已调整',value:change.selected,detail:change.reason});
      continue;
    }
    if(change.replacement_tool==='json.select'){
      const origin=run.purpose_trace?.steps[change.node_id];
      const key=origin?.step?canvasNodeId(origin.step,origin.node):origin?.node??change.node_id;
      if(!facts.has(key))facts.set(key,{label:'提取',value:formatRecordGroupName(change.selected)});
    }
    if(change.method!=='json.select')continue;
    for(const step of change.added_steps){
      const entry=inserted?.[step];
      if(!entry)continue;
      const key=canvasNodeId(entry.id,entry.parent);
      if(!facts.has(key))facts.set(key,{label:'提取',value:formatRecordGroupName(change.selected)});
    }
  }
  return facts;
}
