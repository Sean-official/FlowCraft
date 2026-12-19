import {ArrowRight, ClipboardCheck, ScanLine, ShieldAlert} from 'lucide-react';
import type {PurposeWorkflowSpec} from '../../workflows/purpose/types';
import type {GoalReview, PausedPlanPreview, Run} from '../types';
import {purposeExecutionLabel, resolveRunStep} from '../runLabels';
import './goal-review.css';

function RuleComparison({review}:{review:GoalReview}){
  const comparable=review.before&&review.after&&review.before!==review.after;
  return <div className="goal-contrast">
    <div><span>当前计划</span><strong>{review.actual}</strong>{comparable&&<b>{review.before}</b>}</div>
    <ArrowRight size={15} aria-hidden="true"/>
    <div><span>{review.patch?'按要求调整':'核对要求'}</span><strong>{review.expected}</strong>
      {comparable&&<b>{review.after}</b>}</div>
  </div>;
}

export function GoalReviewPanel({run,review,busy,canEdit,onLocate,onEdit}:{
  run:Run;review:GoalReview;busy:boolean;canEdit:boolean;onLocate?:()=>void;onEdit:(fix:boolean)=>void;
}){
  const step=resolveRunStep(run,review.step)?.label||'当前步骤';
  return <section className="goal-review-panel" aria-label="核对业务要求">
    <div role="status">
      <strong className="goal-review-heading"><ShieldAlert size={17} aria-hidden="true"/>已暂停 · {step}</strong>
      <RuleComparison review={review}/>
      {review.kind==='match_once'
        ?<p>左表共 {review.total} 行。{review.missing_ids||review.repeated_ids
          ?'请检查左表的记录编号，避免同一条记录重复计入。':'请检查两侧的匹配列，或选用补全后的材料。'}</p>
        :review.patch?<p>已在本地试算，这一步尚未写入。确认修改范围后再继续。</p>
        :<p>暂时无法给出可靠的替换建议，请核对处理规则和输入材料。</p>}
    </div>
    <div className="goal-review-actions">
      {canEdit&&review.patch&&<button type="button" className="button primary" disabled={busy}
        onClick={()=>onEdit(true)}>预览建议修改</button>}
      {canEdit&&<button type="button" className={`button ${review.patch?'secondary':'primary'}`}
        disabled={busy} onClick={()=>onEdit(false)}>手动调整计划</button>}
      {onLocate&&<button type="button" className="button secondary" onClick={onLocate}>
        <ScanLine size={14} aria-hidden="true"/>定位步骤</button>}
    </div>
  </section>;
}

export function GoalPreviewNotice({workflow,preview,original,goalFix}:{
  workflow:PurposeWorkflowSpec;preview:PausedPlanPreview;original?:GoalReview;goalFix?:boolean;
}){
  const issues=preview.goal_reviews??[],waiting=preview.pending_goal_steps??[];
  const first=issues[0];
  if(!first&&!waiting.length&&!preview.goals_changed&&!original)return null;
  const label=first?purposeExecutionLabel(workflow,preview.purpose_trace,first.step):null;
  const deferred=!!original&&waiting.includes(original.step);
  return <div className="goal-preview-notice" role="status" data-warning={!!first||!!preview.goals_changed}>
    {first?<><ShieldAlert size={15} aria-hidden="true"/><span>
      <strong>{label||'当前步骤'}仍需核对</strong> · {first.actual}。要求为{first.expected}。请关闭预览后调整。
      {issues.length>1&&`另有 ${issues.length-1} 步需核对。`}</span></>
      :preview.goals_changed?<><ShieldAlert size={15} aria-hidden="true"/><strong>本次修改会改变核对要求，请在下方确认差异。</strong></>
      :original&&!deferred?<><ClipboardCheck size={15} aria-hidden="true"/><strong>原有冲突已解决</strong>
        <span>{original.expected}</span>
        {goalFix&&original.before&&original.after&&original.before!==original.after&&
          <span className="goal-preview-values">{original.before} → {original.after}</span>}</>:null}
    {waiting.length>0&&<span>{waiting.length} 步将在材料就绪后核对。</span>}
  </div>;
}
