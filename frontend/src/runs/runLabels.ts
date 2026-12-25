import {isGoalNode,workflowNodeTitle} from '../workflows/legacy/types';
import {EXTRACTION_LABEL, purposeNodeLabel, purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import {purposeOutputs} from '../workflows/purpose/operationCatalog';
import type {PurposeGraph, PurposeTrace} from '../workflows/purpose/types';
import {TOOLS,type ToolName} from '../workflows/tools';
import type {OutputRef} from '../workflows/types';
import {displayRunStatus} from './failures';
import {STATUS,type DispatchReceipt,type PendingApproval,type Run,type RunReviewKind,type RunSummary} from './types';

const OTHER_TOOL_LABELS:Record<string,string>={'ai.process_content':'AI 内容处理','text.search':'查找正文',
  'artifact.read_slice':'读取材料片段','browser.archive':'使用备用归档',
  'browser.pagination':'通过页码继续采集','chart.bar':'改用条形图','material_dispatch':'确认处理依据'};

export const dispatchRouteLabel:Record<DispatchReceipt['route'],string>={local:'本地工具',agent:'AI 委派',human:'人工确认'};

export function stepDispatch(run:Run|undefined,id:string) {
  return Object.values(run?.business_agents??{}).find(agent=>agent.steps[id])?.steps[id].decision?.dispatch;
}

export function resolveExecutionStep(workflow:PurposeGraph|undefined,trace:PurposeTrace|undefined,id:string) {
  const origin=trace?.steps[id];
  const owner=workflow?.nodes.find(node=>node.id===(origin?.node??id));
  const steps=owner?.kind==='purpose'?owner.subflow?.nodes:undefined;
  const index=steps?.findIndex(step=>step.id===origin?.step)??-1;
  const operation=index>=0?steps?.[index]:owner?.kind==='purpose'?undefined:owner;
  return {owner,operation,index};
}

export function purposeExecutionLabel(workflow:PurposeGraph|undefined,trace:PurposeTrace|undefined,id:string) {
  const {owner,operation,index}=resolveExecutionStep(workflow,trace,id);
  if(!workflow||!owner)return undefined;
  const title=purposeNodeLabel(workflow,owner);
  return index>=0&&operation?`${title} · 第 ${index+1} 步 · ${purposeNodeTitle(operation)}`:title;
}

export function purposeSourceLabel(workflow:PurposeGraph|undefined,trace:PurposeTrace|undefined,source:OutputRef) {
  const step=purposeExecutionLabel(workflow,trace,source.node);
  if(!step)return undefined;
  const {owner,operation}=resolveExecutionStep(workflow,trace,source.node);
  const producer=operation??owner;
  const output=producer&&purposeOutputs(producer).find(entry=>entry.name===source.output)?.label;
  return output?`${step} · ${output}`:step;
}

export function resolveRunStep(run:Run,id?:string) {
  if(!id)return null;
  const added=run.plan_revisions?.find(item=>!item.superseded&&item.added_steps.includes(id));
  const authored=purposeExecutionLabel(run.purpose_document,run.purpose_trace,id);
  const legacy=run.workflow?.nodes.find(node=>node.id===id);
  const index=run.schedule?.indexOf(id)??-1;
  const label=added?.method==='json.select'?EXTRACTION_LABEL
    : added?runToolLabel(added.method)
    : authored??(legacy?(legacy.tool&&!TOOLS[legacy.tool]?runToolLabel(legacy.tool):workflowNodeTitle(legacy)):undefined);
  if(label)return {id,label};
  return index>=0?{id,label:`第 ${index+1} 步`}:null;
}

export function approvalKind(action:PendingApproval) {
  if(action.capability==='calendar.submit')return 'calendar';
  return action.capability==='file.move'&&action.action_id.includes('/move/')?'move':'overwrite';
}

export function approvalStep(run:Run,action:PendingApproval) {
  const waiting=Object.keys(run.nodes).find(id=>run.nodes[id]==='WAITING_APPROVAL');
  return resolveRunStep(run,waiting??run.next_nodes?.[0]??action.action_id.split('/move/')[0]);
}

const statusActions:Record<string,string>={PAUSING:'查看当前步骤',PAUSED:'查看下一步',WAITING_APPROVAL:'查看待审批操作',
  INTERRUPTED:'查看恢复选项',NEEDS_REVIEW:'查看调整',UNKNOWN:'查看核对说明',MODEL_UNCONFIRMED:'查看运行结果',MODEL_FAILED:'查看运行结果'};

export function runStatusAction(status:string,review?:RunReviewKind) {
  if(review==='goal_review')return '查看要求差异';
  if(review==='chart_choice')return '确认图表类型';
  if(review==='page_choice')return '确认翻页方式';
  return review==='column_choice'?'确认列名':review==='plan_choice'?'选择数据':statusActions[status];
}

export function runHistoryStatus(run:RunSummary) {
  const status=displayRunStatus(run.status,run.model_failure_kind,run.review_kind);
  const label=STATUS[status]||'状态未记录';
  return run.review_kind && status==='NEEDS_REVIEW' ? `${label} · ${runStatusAction(status,run.review_kind)}` : label;
}

const runTime=new Intl.DateTimeFormat('zh-CN',{hour:'2-digit',minute:'2-digit',second:'2-digit'});
const runDay=new Intl.DateTimeFormat('zh-CN',{dateStyle:'medium'});

export function runDateTime(utc?:string,includeDate=true) {
  const started=Date.parse(utc??'');
  if(!Number.isFinite(started))return undefined;
  const time=runTime.format(started);
  return includeDate?`${runDay.format(started)} ${time}`:time;
}

export function runDate(utc:string) {
  const started=Date.parse(utc);
  return Number.isFinite(started)?runDay.format(started):'时间未记录';
}

export function runWorkflowName(run:Pick<RunSummary,'workflow_name'|'workflow_file'>) {
  return run.workflow_name?.trim()||run.workflow_file?.filename||'工作流';
}

export function runHistoryLabels(history:RunSummary[],includeDate=true) {
  const entries=history.map(run=>{
    const timestamp=runDateTime(run.started_utc,includeDate);
    const name=runWorkflowName(run);
    return {id:run.run_id,label:timestamp?`${name} · ${timestamp}`:name};
  });
  const totals=new Map<string,number>();
  for(const {label} of entries)totals.set(label,(totals.get(label)??0)+1);
  const numbers=new Map<string,number>();
  return new Map(entries.map(({id,label})=>{
    const number=(numbers.get(label)??0)+1;
    numbers.set(label,number);
    return [id,(totals.get(label)??0)>1?`${label} · 第 ${number} 条`:label];
  }));
}

export function runToolLabel(name:string) {
  return TOOLS[name as ToolName]?.title??OTHER_TOOL_LABELS[name]??'本地工具';
}

export function formatRecordGroupName(value:string) {
  if (!value.startsWith('/')) return value === '文档根数组' ? '整份文件' : value;
  return value.slice(1).split('/').map(part=>part.replace(/~1/g,'/').replace(/~0/g,'~') || '未命名分组').join(' › ');
}

export function artifactFilename(path:string) {
  return path.split(/[\\/]/).at(-1)||'结果文件';
}

export function isManagedArtifactPath(path:string) {
  return path.toLowerCase().split(/[\\/]/).includes('.flowcraft-artifacts');
}

/** Only shorten paths for display. The original route is still used for downloads and verification. */
export function projectResultPath(path:string,workspace?:string) {
  const value=path.replaceAll('\\','/');
  const root=workspace?.replaceAll('\\','/').replace(/\/+$/,'');
  const windows=/^(?:[a-z]:\/|\/\/)/i.test(value);
  if(!windows&&!value.startsWith('/'))return value;
  if(root){
    const prefix=root+'/';
    const inside=windows?value.toLowerCase().startsWith(prefix.toLowerCase()):value.startsWith(prefix);
    if(inside)return value.slice(prefix.length);
  }
  return undefined;
}

export function resultLocation(path:string,workspace?:string) {
  return projectResultPath(path,workspace)??(isManagedArtifactPath(path)?path:artifactFilename(path));
}

export function runWriteTarget(run:Run,id?:string) {
  const node=id&&run.workflow?.nodes.find(node=>node.id===id);
  const target=node&&!isGoalNode(node)?node.inputs.target:undefined;
  return typeof target==='string'&&target&&!isManagedArtifactPath(target)?target:undefined;
}

export function artifactDownloadName(filename:string,label:string) {
  const suffix=/\.[a-z\d]{1,12}$/i.exec(filename)?.[0]??'';
  const name=label.replace(/[<>:"/\\|?*]/g,' ').trim().slice(0,100).replace(/[. ]+$/,'')||'结果文件';
  const basename=/^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)/i.test(name)?`结果 ${name}`:name;
  return !suffix||basename.toLowerCase().endsWith(suffix.toLowerCase())?basename:`${basename}${suffix}`;
}
