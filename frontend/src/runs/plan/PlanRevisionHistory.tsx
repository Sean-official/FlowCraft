import {PlanEvidence} from './PlanEvidence';
import {formatRecordGroupName, resolveRunStep, runToolLabel} from '../runLabels';
import type {Run} from '../types';

export default function PlanRevisionHistory({run}: {run:Run}) {
  if (!run.plan_revisions?.length) return null;
  return <section className="studio-run-outputs" aria-label="运行中的计划调整">
    <h3>运行中的计划调整</h3>
    {run.plan_revisions.map((change,index)=>{
      if(change.method==='manual_edit')return <details key={change.revision} className="node-verification">
        <summary>第 {index+1} 次调整 · 暂停后编辑</summary>
        <p>{change.reason}</p>
      </details>;
      const step = resolveRunStep(run,change.node_id);
      return <details key={change.revision} className="node-verification">
        <summary>第 {index+1} 次调整{step&&` · ${step.label}`}</summary>
        {change.superseded&&<p>已由后续调整替换。</p>}
        <p>{change.reason}</p>
        {change.selected!==undefined&&!['browser.archive','browser.pagination','chart.bar','column_binding','material_dispatch'].includes(change.method)&&
          <p>本次选择 · {formatRecordGroupName(change.selected)}</p>}
        <PlanEvidence run={run} step={change.node_id} digest={change.evidence_sha256}/>
        {change.method==='material_dispatch'
          ? <p>已确认处理依据，保留原有执行步骤。</p>
          : change.method==='column_binding'
          ? <p>只调整列名，保留原有步骤和交付位置。</p>
          : change.previous_tool && change.replacement_tool
          ? <p>操作调整 · {runToolLabel(change.previous_tool)} → {runToolLabel(change.replacement_tool)}</p>
          : <p>采用方式 · {runToolLabel(change.method)}</p>}
        {!!change.added_steps.length && <p>补充步骤 · {change.added_steps.map(id=>resolveRunStep(run,id)?.label||runToolLabel(change.method)).join('、')}</p>}
      </details>;
    })}
  </section>;
}
