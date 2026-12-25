import {useState, type Ref} from 'react';
import {AlertTriangle, LoaderCircle, Play, ScanLine} from 'lucide-react';
import {EXTRACTION_LABEL} from '../../workflows/purpose/nodeLabels';
import {PlanEvidence} from './PlanEvidence';
import {modelRunFailure,runReviewNode} from '../failures';
import {formatRecordGroupName, resolveRunStep, runWriteTarget, stepDispatch} from '../runLabels';
import type {PlanDecision, Run} from '../types';
import './run-review.css';

function RepairImpact({run,decision}:{run:Run;decision:PlanDecision}) {
  const scope=decision.repair_scope;
  if(!scope)return null;
  const names=scope.dependents.map(id=>resolveRunStep(run,id)?.label).filter(Boolean);
  const retainedAI=Object.values(run.business_agents??{}).flatMap(agent=>Object.values(agent.steps))
    .filter(step=>step.status==='SUCCEEDED'&&step.model_calls>0&&!step.unconfirmed_requests).length;
  return <div className="plan-repair-scope" aria-label="调整范围">
    {scope.retained>0&&<span>保留已完成的 {scope.retained} 步</span>}
    {retainedAI>0&&retainedAI<=scope.retained&&<span>其中 {retainedAI} 个已调用 AI 的步骤无需重跑</span>}
    {scope.independent>0&&<span>另有 {scope.independent} 步不受影响</span>}
    {scope.dependents.length>0&&<span>将影响
      <strong>{names.length===scope.dependents.length&&names.length<=3
        ?names.join('、'):`后续 ${scope.dependents.length} 步`}</strong>
    </span>}
  </div>;
}

function AlternativeChoice({decision,busy,onChoose}:{
  decision:PlanDecision;busy:boolean;onChoose:(choice:string)=>void;
}) {
  const option=decision.options?.[0];
  if(!option)return null;
  const chart=decision.kind==='chart_type';
  const page=decision.kind==='browser_page';
  const accept=chart?'改用条形图并继续':page?'从第 '+decision.page_number+' 页继续':'确认使用归档并继续';
  return <>
    {chart?<><p className="run-plan-preview">饼图 → <strong>条形图</strong></p>
      <p>保留原有分类、数值和保存位置。条形图展示数值大小，不再标注占比。</p></>
      :page?<><p className="run-plan-preview">已采集 <strong>{decision.collected} / {decision.total}</strong> 条记录</p>
        <p>将通过原列表上的页码继续采集。打开后先核对页码和记录总数，完整性通过核验后才会导出。</p></>
      :<><p>归档入口 <strong>{decision.archive_label}</strong> · {decision.archive_scope}</p>
        <p>使用归档后将核验统计范围和总数，再从暂停处补齐。停止时仍可下载已核验记录。</p></>}
    <div className="run-review-actions">
      <button className="button primary" type="button" disabled={busy}
        onClick={()=>onChoose(option)}><Play size={14} aria-hidden="true"/>{accept}</button>
      {decision.decline_option&&<button className="button secondary" type="button" disabled={busy}
        onClick={()=>onChoose(decision.decline_option!)}>{chart?'保留原计划并停止':page?'停止采集':'拒绝归档并停止'}</button>}
    </div>
  </>;
}

function ColumnChoice({decision,busy,onChoose}:{
  decision:PlanDecision;busy:boolean;onChoose:(choice:string)=>void;
}) {
  const options=decision.options??[];
  const [choice,setChoice]=useState(options.length===1?options[0]:'');
  return <form onSubmit={e=>{e.preventDefault();if(!busy&&options.includes(choice))onChoose(choice);}}>
    <p>已在本机试算{decision.checked_steps?.length?`，并核对后续 ${decision.checked_steps.length} 步的数据要求`:''}。
      {!!decision.downstream_rejections&&<>已排除 {decision.downstream_rejections} 个不符合要求的选项。</>}
      请确认列的业务含义。</p>
    {options.length<=6
      ? <fieldset className="plan-data-choices"><legend>选择{decision.column_usage}列</legend>
        {options.map(name=><label key={name}>
          <input type="radio" name="source-column" checked={choice===name} value={name}
            disabled={busy} onChange={()=>setChoice(name)}/><span>{name}</span>
        </label>)}
      </fieldset>
      : <label className="parameter"><span>选择{decision.column_usage}列</span>
        <select value={choice} disabled={busy} required onChange={e=>setChoice(e.target.value)}>
          <option value="">请选择</option>
          {options.map(name=><option key={name} value={name}>{name}</option>)}
        </select>
      </label>}
    <div aria-live="polite">{choice&&<p className="run-plan-preview">
      本次调整　{decision.requested_column} → <strong>{choice}</strong>
    </p>}</div>
    <button className="button primary" type="submit" disabled={busy||!options.includes(choice)}>
      <Play size={14} aria-hidden="true"/>确认列名并继续
    </button>
  </form>;
}

function DispatchChoice({decision,busy,onChoose}:{
  decision:PlanDecision;busy:boolean;onChoose:(choice:string)=>void;
}) {
  const options=decision.options??[];
  const [choice,setChoice]=useState(decision.recommended&&options.includes(decision.recommended)?decision.recommended:'');
  const label=(option:string,index:number)=>decision.option_labels?.[option]??'选项 '+(index+1);
  return <form onSubmit={event=>{event.preventDefault();if(!busy&&options.includes(choice))onChoose(choice);}}>
    {!!options.length&&<fieldset className="plan-data-choices"><legend>选择处理依据</legend>
      {options.map((option,index)=><label key={option}>
        <input type="radio" name="dispatch-option" checked={choice===option} disabled={busy}
          onChange={()=>setChoice(option)}/><span>{label(option,index)}{decision.recommended===option&&<strong className="dispatch-suggestion">AI 建议</strong>}
            {decision.option_summaries?.[option]&&<span className="dispatch-summary">{decision.option_summaries[option]}</span>}</span>
      </label>)}
    </fieldset>}
    <p>选择仅用于本次运行，原工作流保持不变。</p>
    <div className="run-review-actions">
      <button className="button primary" type="submit" disabled={busy||!options.includes(choice)}><Play size={14}/>确认选择并继续</button>
      {decision.decline_option&&<button className="button secondary" type="button" disabled={busy}
        onClick={()=>onChoose(decision.decline_option!)}>拒绝并停止运行</button>}
    </div>
  </form>;
}

function PlanChoice({options, methods, counts, step, busy, onChoose}: {
  options:string[]; methods:PlanDecision['option_methods']; counts:PlanDecision['option_counts'];
  step?:string; busy:boolean; onChoose:(choice:string)=>void;
}) {
  const single = options.length === 1;
  const [choice, setChoice] = useState(single ? options[0] : '');
  const method = methods?.[choice];
  const rows=counts?.[choice];
  const describe = (option:string) => {
    const name = formatRecordGroupName(option);
    const title = methods?.[option]==='merge_tables' ? '合并全部' : '「'+name+'」';
    const count=counts?.[option];
    return count===undefined ? title : title+' · '+count.toLocaleString()+' 条';
  };
  return <form onSubmit={event => {event.preventDefault(); if (!busy && options.includes(choice)) onChoose(choice);}}>
    {!single && (counts && options.length<=6 ?
      <fieldset className="plan-data-choices"><legend>选择要处理的数据</legend>
        {options.map(option=><label key={option}>
          <input type="radio" name="selected-table" value={option} disabled={busy} checked={choice===option}
            onChange={()=>setChoice(option)}/><span>{describe(option)}</span>
        </label>)}
      </fieldset> : <label className="parameter"><span>继续方式</span>
      <select value={choice} onChange={event=>setChoice(event.target.value)} disabled={busy} required>
        <option value="">请选择</option>
        {options.map(option=><option key={option} value={option}>{describe(option)}</option>)}
      </select>
    </label>)}
    <div aria-live="polite">
      {method==='select_table' ? <p className="run-plan-preview">
        将「{step || '当前步骤'}」改为「{EXTRACTION_LABEL}」，直接从「{formatRecordGroupName(choice)}」读取表格。后续步骤沿用这份结果。
      </p> : method && <p className="run-plan-preview">
        {method === 'merge_tables' ? '按文件中的顺序合并所有分组，保留重复记录'
          : method === 'extract_table' ? <>添加「{EXTRACTION_LABEL}」，从「{formatRecordGroupName(choice)}」取出表格</>
          : <>读取「{formatRecordGroupName(choice)}」中的{rows!==undefined?` ${rows.toLocaleString()} 条`:''}记录</>}
        {step ? <>，然后继续「{step}」。</> : '，然后继续执行。'}
      </p>}
    </div>
    <button className="button primary" disabled={busy || !options.includes(choice)} type="submit">
      <Play size={14} aria-hidden="true"/>{single ? '确认调整并继续' : '按此选择继续'}
    </button>
  </form>;
}

export default function RunReviewPanel({run, heading, hasResults, busy, continuing, onContinue, onChoose, retryUnknown, canLocate, onLocateStep}: {
  run: Run;
  heading: Ref<HTMLHeadingElement>;
  hasResults: boolean;
  busy: boolean;
  continuing: boolean;
  onContinue?: () => void;
  onChoose?: (choice:string)=>void;
  retryUnknown?: boolean;
  canLocate: (id: string) => boolean;
  onLocateStep: (id: string) => void;
}) {
  const step = resolveRunStep(run,runReviewNode(run));
  const locate = step && canLocate(step.id) ? step : null;
  const model = modelRunFailure(run);
  const target = runWriteTarget(run,step?.id);
  const decision = run.plan_decision;
  const dispatch=decision?.kind==='material_dispatch'?stepDispatch(run,decision.node_id):undefined;

  return <section className="run-review" aria-labelledby="run-review-title"
    data-model-failed={model && model.kind !== 'outcome_unknown' ? '' : undefined}>
    <AlertTriangle size={18} aria-hidden="true"/>
    <div className="run-review-content">
      <h3 id="run-review-title" ref={heading} tabIndex={-1}>{decision?'运行计划需要你的决定':model?.title || '核对操作结果'}</h3>
      {step && <p className="run-review-step">{step.label}</p>}
      {decision ? <>
        <p>{decision.reason}</p>
        {dispatch&&!decision.recommended&&<p>{dispatch.route==='agent'?'AI 未给出明确建议，请手动选择。':dispatch.reason}</p>}
        <PlanEvidence run={run} step={decision.node_id} digest={decision.evidence_sha256}/>
        <RepairImpact run={run} decision={decision}/>
        {decision.kind && !['column_binding','material_dispatch'].includes(decision.kind) && onChoose &&
          <AlternativeChoice decision={decision} busy={busy} onChoose={onChoose}/>}
        {decision.kind==='material_dispatch'&&onChoose&&
          <DispatchChoice key={JSON.stringify([run.run_id,decision.checkpoint_id,decision.revision])}
            decision={decision} busy={busy} onChoose={onChoose}/>}
        {decision.kind === 'column_binding' && !!decision.options?.length && onChoose &&
          <ColumnChoice key={JSON.stringify([run.run_id,decision.checkpoint_id,decision.revision,decision.options])}
            decision={decision} busy={busy} onChoose={onChoose}/>}
        {!decision.kind && !!decision.options?.length && onChoose && <>
          <p>确认后从暂停处继续，已完成的步骤和结果会保留。</p>
          <PlanChoice key={JSON.stringify([run.run_id,run.checkpoint_id,run.plan_revisions?.at(-1)?.revision,decision])}
            options={decision.options} methods={decision.option_methods} counts={decision.option_counts}
            step={step?.label} busy={busy} onChoose={onChoose}/>
        </>}
      </> : model ? <>
        <p>{model.message}</p>
        {model.kind==='outcome_unknown' && !retryUnknown && <p>这次运行暂时没有可用的继续操作。</p>}
        {onContinue ? <p id="model-continue-description">{retryUnknown
          ? '可重新生成这一步的结果。已完成的步骤和结果会保留。'
          : '保留已完成的步骤和结果，从失败的步骤继续。'}</p>
          : hasResults && <p>可以使用下方已完成的步骤结果。</p>}
      </> : <>
        <p>此操作可能已产生效果，后续步骤已停止。</p>
        {target && <p>核对目标 <strong>{target}</strong></p>}
        <p>{target ? '请先打开目标文件，核对实际内容是否已有预期变化。' : '请对照当次运行的步骤和现有结果，核对操作是否已产生效果。'}保留本次运行记录和相关文件。</p>
        <p>确认前不要重试或另开运行。结果仍不明确时，请联系项目维护者核对。</p>
      </>}
      {(onContinue || locate) && <div className="run-review-actions">
        {onContinue && <button type="button" className="button primary" disabled={busy} aria-describedby="model-continue-description"
          aria-haspopup={retryUnknown ? 'dialog' : undefined} onClick={onContinue}>
          {continuing ? <LoaderCircle size={14} className="spin" aria-hidden="true"/> : <Play size={14} aria-hidden="true"/>}
          {retryUnknown ? '重新生成并继续' : '继续此运行'}
        </button>}
        {locate && <button type="button" className={`button ${decision||model?'secondary':'primary'}`} onClick={() => onLocateStep(locate.id)}>
          <ScanLine size={14} aria-hidden="true"/>在画布中定位步骤
        </button>}
      </div>}
    </div>
  </section>;
}
