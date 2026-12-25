import {businessGoalLabel} from '../../workflows/purpose/settings/GoalCheckSettings';
import {Check, CircleAlert, LoaderCircle, Pause, X} from 'lucide-react';
import {purposeInputs} from '../../workflows/purpose/operationCatalog';
import {joinResultLabel,nodeFacts} from '../../workflows/purpose/nodeFacts';
import {EXTRACTION_LABEL, purposeNodeDetail, purposeNodeTitle} from '../../workflows/purpose/nodeLabels';
import type {
  PurposeGraph, PurposeGraphNode, PurposeOperation, PurposeTrace, PurposeWorkflowSpec,
} from '../../workflows/purpose/types';
import {
  formatJsonPath, parseJsonSelection,
} from '../../workflows/purpose/extractionRules';
import {displayNodeStatus} from '../failures';
import {dispatchRouteLabel,stepDispatch,resolveExecutionStep, purposeSourceLabel, formatRecordGroupName, runToolLabel, runWriteTarget, isManagedArtifactPath} from '../runLabels';
import {isCompletedNodeStatus, STATUS, type Run, type TaskProgress} from '../types';
import './execution-plan.css';

type Props = {
  workflow: PurposeWorkflowSpec;
  schedule: string[];
  trace?: PurposeTrace;
  run?: Run;
  canLocate?: (id: string) => boolean;
  onLocate?: (id: string) => void;
  breakpoints?: {selected: ReadonlySet<string>; onChange: (id: string, checked: boolean) => void};
};

function indicator(state: string, index: number) {
  if (isCompletedNodeStatus(state)) return <Check size={14}/>;
  if (state === 'RUNNING') return <LoaderCircle size={14} className="spin"/>;
  if (['PAUSED', 'WAITING_APPROVAL', 'NEEDS_REVIEW', 'INTERRUPTED'].includes(state)) return <Pause size={13}/>;
  if (state === 'CANCELLED' || state === 'REJECTED') return <X size={14}/>;
  if (!['PENDING', 'BLOCKED', 'QUEUED'].includes(state)) return <CircleAlert size={14}/>;
  return index + 1;
}

function stepMaterials(workflow:PurposeWorkflowSpec,owner:PurposeGraphNode|undefined,operation:PurposeOperation) {
  const card=owner?.kind==='purpose'?owner:undefined;
  const graph=card?.subflow??workflow;
  return purposeInputs(operation).flatMap(port=>{
    const authoredBinding=graph.bindings.find(({target})=>target.node===operation.id&&target.input===port.name);
    const cardInput=card?.subflow?.input_map.find(input=>input.node===operation.id&&input.input===port.name)?.port;
    const outerBinding=cardInput&&workflow.bindings.find(({target})=>target.node===card?.id&&target.input===cardInput);
    const linked=authoredBinding?purposeSourceLabel(graph,undefined,authoredBinding.source)
      : outerBinding?purposeSourceLabel(workflow,undefined,outerBinding.source):undefined;
    const direct=operation.kind==='content'?operation.inputs[port.name]?.value:operation.inputs[port.name];
    const value=(cardInput&&card?.inputs[cardInput]?.value)||direct;
    const path=value&&typeof value==='object'&&'path' in value&&typeof value.path==='string'?value.path
      : typeof value==='string'&&(port.connectable||['directory','url','filename_pattern'].includes(port.kind))?value:undefined;
    const material=linked||path;
    const label=port.kind==='filename_pattern'?'文件名':port.label;
    return material?[linked?`来自${linked}`:`${label} · ${material}`]:[];
  });
}

function extractionParameters(operation:PurposeOperation|undefined,graph:PurposeGraph) {
  if(!operation||operation.kind!==undefined)return undefined;
  if(operation.tool==='data.transform'){
    return nodeFacts(operation).map(item=>item.label+' · '+(item.detail||item.value)).join('。');
  }
  if(operation.tool==='json.select'){
    const group=joinResultLabel(graph,operation);
    if(group)return '提取 · '+group;
    const selection=parseJsonSelection(operation.inputs.selection);
    return selection?`字段路径 · ${formatJsonPath(selection)}`:undefined;
  }
  return undefined;
}

function GoalChecklist({progress}: {progress:TaskProgress}) {
  if (!progress.total) return null;
  const states = {PENDING:'待核对', VERIFIED:'已核对', MISSING:'缺少结果', UNAVAILABLE:'归档不可用',NEEDS_REVIEW:'需核对'};
  return <footer aria-label="目标与交付核对">
    <header><h3>目标与交付</h3><span>已核对 {progress.verified}/{progress.total}</span></header>
    {progress.items.map((item,index) => <div className="goal-check" key={index} data-state={item.state}>
      <span>{item.kind==='business'?'要求':item.kind==='completion'?'条件':'交付'}</span>
      <span>{item.label}</span>
      <strong>{states[item.state]}</strong>
    </div>)}
    {progress.state==='NEEDS_REVIEW' && <p>{progress.items.some(item=>item.state==='NEEDS_REVIEW')
      ?'有步骤不符合核对要求，请查看差异并调整计划。':'请检查未完成的步骤和交付记录。'}</p>}
    {progress.state==='VERIFIED' && <p>已找到计划要求的证据和交付记录，内容是否符合预期请查看结果。</p>}
  </footer>;
}

// A card may span several scheduled operations. Keep the execution IDs for progress and
// resolve descriptions against the frozen authoring graph, including after a revision.
export default function ExecutionPlan({workflow, schedule, trace, run, canLocate, onLocate, breakpoints}: Props) {
  const steps = schedule.map((id,index) => {
    const added = run?.plan_revisions?.find(change => !change.superseded && change.added_steps.includes(id));
    const swapped = run?.plan_revisions?.find(change => !change.superseded && change.node_id === id && change.replacement_tool);
    const rebound = run?.plan_revisions?.filter(change => !change.superseded && change.node_id === id &&
      ['column_binding','chart.bar','browser.pagination','browser.archive','material_dispatch'].includes(change.method)).at(-1);
    const {owner,operation}=resolveExecutionStep(workflow,trace,added?.node_id??id);
    const label = swapped?.replacement_tool === 'json.select' ? EXTRACTION_LABEL
      : added?.method === 'json.select' ? EXTRACTION_LABEL
      : added ? runToolLabel(added.method)
      : operation ? purposeNodeTitle(operation) : `第 ${index+1} 步`;
    const description=rebound?.reason ?? swapped?.reason ?? (added ? (added.method==='json.select'&&added.selected ? `从「${formatRecordGroupName(added.selected)}」取出表格` : '')
      : operation ? purposeNodeDetail(operation) : '');
    const materials=operation&&!added&&!run?stepMaterials(workflow,owner,operation):[];
    const detail=materials.some(material=>material.endsWith(' · '+description)||material.endsWith('/'+description))?'':description;
    const graph=owner?.kind==='purpose'&&owner.subflow?owner.subflow:workflow;
    const parameters=!added&&!swapped&&!rebound&&extractionParameters(operation,graph);
    const authoredTarget = !added&&operation?.kind !== 'content' && operation?.inputs.target;
    const projectTarget=typeof authoredTarget==='string'&&!isManagedArtifactPath(authoredTarget)?authoredTarget:undefined;
    const target = run ? runWriteTarget(run,id)??projectTarget : projectTarget;
    const checks = owner?.kind === 'purpose' && !added
      ? Object.entries(trace?.purposes[owner.id]?.evidence ?? {})
        .filter(([, ref]) => ref.node === id).map(([key]) => owner.completion[key]) : [];
    if(!run&&!added&&operation&&!operation.kind&&operation.goal_checks){
      checks.push(...operation.goal_checks.map(businessGoalLabel));
    }
    let status = displayNodeStatus(run ?? null, id) ?? 'PENDING';
    if (status === 'BLOCKED' && (run?.plan_decision || ['RUNNING', 'QUEUED', 'PAUSING', 'PAUSED', 'WAITING_APPROVAL'].includes(run?.status ?? ''))) {
      status = 'PENDING';
    }
    const dispatch=stepDispatch(run,id);
    const dispatchDetail=dispatch
      ?[dispatchRouteLabel[dispatch.route],dispatch.reason,dispatch.choice,dispatch.confirmed?'已人工确认':''].filter(Boolean).join(' · ')
      :operation?.kind==='content'&&operation.agent?.dispatch?'本地优先，按需委派':undefined;
    const review=operation&&!operation.kind&&operation.suggest_pause_before;
    return {id,label,detail,status,checks,target,materials,parameters,dispatchDetail,review,parent:owner?.kind==='purpose'?purposeNodeTitle(owner):null};
  });
  const completed = steps.filter(step => isCompletedNodeStatus(step.status)).length;
  const remainingStops=run&&!['SUCCEEDED','CANCELLED','REJECTED','BUDGET_EXCEEDED','CONFLICT'].includes(run.status)?run.pause_before:undefined;
  const title = run ? '步骤进度' : '执行计划';
  return <section className="execution-plan" aria-label={title}>
    <header><h3>{title}</h3><span>{run ? completed + '/' : ''}{steps.length} 步</span></header>
    {!run && <p>材料就绪的分支可能先执行。需要你决定时，系统会暂停并保留进度。</p>}
    <ol>
      {steps.map(({id,label,detail,parent,checks,target,materials,parameters,dispatchDetail,review,status}, index) => {
        const current = ['RUNNING', 'PAUSED', 'NEEDS_REVIEW', 'UNKNOWN', 'WAITING_APPROVAL', 'INTERRUPTED'].includes(status);
        const duplicate=steps.some(step=>step.id!==id&&step.label===label&&step.parent===parent);
        const stepName=[parent,duplicate?`第 ${index+1} 步`:null,label].filter(Boolean).join(' · ');
        return <li key={id} data-state={status} aria-current={current ? 'step' : undefined}>
          <span className="plan-marker" aria-hidden="true">{indicator(status, index)}</span>
          <div>
            {parent && <small>{parent}</small>}
            {onLocate && (!canLocate || canLocate(id)) ? <button type="button" onClick={() => onLocate(id)} title="在画布中定位">{label}</button> : <strong>{label}</strong>}
            {duplicate&&<small>第 {index+1} 步</small>}
            {detail&&detail!==label&&<p>{detail}</p>}
            {dispatchDetail&&<small>{dispatchDetail}</small>}
            {materials.map((material,index)=><small key={index}>{material}</small>)}
            {parameters&&<small>{parameters}</small>}
            {typeof target === 'string' && target && <small>保存到 · <code>{target}</code></small>}
            {!run && checks.map((check,i) => <small key={i}>核验 · {check}</small>)}
            {breakpoints&&<label className="plan-breakpoint">
              <input type="checkbox" checked={breakpoints.selected.has(id)} aria-label={`执行此步前暂停 · ${stepName}`}
                onChange={event => breakpoints.onChange(id,event.target.checked)}/>
              {review?'执行此步前暂停，供你核对结果':'执行此步前暂停'}
            </label>}
            {remainingStops?.includes(id)&&!isCompletedNodeStatus(status)&&<small className="planned-breakpoint">
              <Pause size={12} aria-hidden="true"/>执行此步前暂停
            </small>}
          </div>
          {run && <span className="plan-step-state">{STATUS[status] ?? '状态未记录'}</span>}
        </li>;
      })}
    </ol>
    {run?.task_progress && <GoalChecklist progress={run.task_progress}/>}
  </section>;
}
