import {useState, type Ref} from 'react';
import {AlertTriangle, LoaderCircle, Play, ScanLine} from 'lucide-react';
import {isGoalNode} from '../../workflows/legacy/types';
import {EXTRACTION_LABEL} from '../../workflows/purpose/nodeLabels';
import {PlanEvidence} from './PlanEvidence';
import {modelRunFailure} from '../failures';
import {formatRecordGroupName, resolveRunStep} from '../runLabels';
import type {PlanDecision, Run} from '../types';
import './run-review.css';

function reviewStep(run: Run) {
  return resolveRunStep(run, run.plan_decision?.node_id || modelRunFailure(run)?.node_id || run.failure?.node_id
    || Object.keys(run.nodes).find(node => run.nodes[node] === 'NEEDS_REVIEW'));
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

export default function RunReviewPanel({run, heading, hasResults, busy, continuing, onContinue, onChoose, retryUnknown, onLocateStep}: {
  run: Run;
  heading: Ref<HTMLHeadingElement>;
  hasResults: boolean;
  busy: boolean;
  continuing: boolean;
  onContinue?: () => void;
  onChoose?: (choice:string)=>void;
  retryUnknown?: boolean;
  onLocateStep?: (id: string) => void;
}) {
  const step = reviewStep(run);
  const model = modelRunFailure(run);
  const compiled = run.workflow?.nodes.find(node => node.id === step?.id);
  const target = compiled && !isGoalNode(compiled) ? compiled.inputs.target : undefined;
  const decision = run.plan_decision;

  return <section className="run-review" aria-labelledby="run-review-title"
    data-model-failed={model && model.kind !== 'outcome_unknown' ? '' : undefined}>
    <AlertTriangle size={18} aria-hidden="true"/>
    <div className="run-review-content">
      <h3 id="run-review-title" ref={heading} tabIndex={-1}>{decision?'运行计划需要你的决定':model?.title || '本次运行需要核对'}</h3>
      {step && <p className="run-review-step">{step.label}</p>}
      {decision ? <>
        <p>{decision.reason}</p>
        <PlanEvidence run={run} step={decision.node_id} digest={decision.evidence_sha256}/>
        {decision.kind === 'browser_archive' && !!decision.options?.length && onChoose && <>
          <p>归档入口 <strong>{decision.archive_label}</strong> · {decision.archive_scope}</p>
          <p>使用归档后将核验统计范围和总数，再从暂停处补齐。停止时仍可下载已核验记录。</p>
          <div className="run-review-actions">
            <button className="button primary" type="button" disabled={busy}
              onClick={() => onChoose(decision.options![0])}><Play size={14} aria-hidden="true"/>确认使用归档并继续</button>
            {decision.decline_option && <button className="button secondary" type="button" disabled={busy}
              onClick={() => onChoose(decision.decline_option!)}>拒绝归档并停止</button>}
          </div>
        </>}
        {decision.kind !== 'browser_archive' && !!decision.options?.length && onChoose && <>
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
        <p>系统无法确认操作结果，已暂停后续步骤。</p>
        {typeof target === 'string' && target && <p>核对目标 <strong>{target}</strong></p>}
        <p>{typeof target === 'string' && target ? '请打开目标文件，核对实际内容是否已发生预期变化。' : '请对照当次运行的步骤和能找到的结果，核对操作是否已经产生效果。'}若仍无法确认，请保留本次记录并联系项目维护者。</p>
      </>}
      {(onContinue || (step && onLocateStep)) && <div className="run-review-actions">
        {onContinue && <button type="button" className="button primary" disabled={busy} aria-describedby="model-continue-description"
          aria-haspopup={retryUnknown ? 'dialog' : undefined} onClick={onContinue}>
          {continuing ? <LoaderCircle size={14} className="spin" aria-hidden="true"/> : <Play size={14} aria-hidden="true"/>}
          {retryUnknown ? '重新生成并继续' : '继续此运行'}
        </button>}
        {step && onLocateStep && <button type="button" className="button secondary" onClick={() => onLocateStep(step.id)}>
          <ScanLine size={14} aria-hidden="true"/>在画布中定位步骤
        </button>}
      </div>}
    </div>
  </section>;
}
