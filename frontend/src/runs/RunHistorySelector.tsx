import {RotateCcw} from 'lucide-react';
import type {RunSummary} from './types';
import {runDate,runHistoryLabels,runHistoryStatus} from './runLabels';

export default function RunHistorySelector({history, workflowId, scope, selected, disabled, onScope, onSelect, onRefresh}: {
  history: RunSummary[];
  workflowId?: string | null;
  scope: string;
  selected?: string;
  disabled: boolean;
  onScope: (scope: string) => void;
  onSelect: (runId: string) => void;
  onRefresh: () => void;
}) {
  const project = scope === 'project' || !workflowId;
  const groups = new Map<string, RunSummary[]>();
  for (const run of history) {
    if (!project && (run.workflow_id ?? run.workflow_file?.workflow_id) !== workflowId) continue;
    const date=runDate(run.started_utc);
    const items = groups.get(date) || [];
    items.push(run);
    groups.set(date, items);
  }
  const visible = [...groups.values()].flat();
  return <section className="run-history-picker" aria-label="运行记录" data-testid="run-history">
    <div className="run-history-scope">
      {workflowId&&history.length>0?<label><span>范围</span><select aria-label="运行范围" value={project ? 'project' : 'workflow'} disabled={disabled} onChange={event=>onScope(event.target.value)}>
        <option value="workflow">当前工作流</option>
        <option value="project">项目全部运行</option>
      </select></label>:<strong>项目运行记录</strong>}
      <button type="button" className="icon-button" title="刷新运行记录" aria-label="刷新执行记录" disabled={disabled} onClick={onRefresh}><RotateCcw size={15} aria-hidden="true"/></button>
    </div>
    {!!visible.length&&<label><span>选择运行</span><select id="run-history-select" aria-label="选择运行" disabled={disabled}
      value={visible.some(run=>run.run_id===selected) ? selected : ''} onChange={event=>onSelect(event.target.value)}>
      <option value="" disabled>选择一条运行</option>
      {[...groups].map(([date,items])=>{
        const labels=runHistoryLabels(items,false);
        return <optgroup key={date} label={date}>
          {items.map(run=><option key={run.run_id} value={run.run_id}>{labels.get(run.run_id)} · {runHistoryStatus(run)}</option>)}
        </optgroup>;
      })}
    </select></label>}
    {!visible.length&&!!history.length&&<p>当前工作流还没有运行记录。</p>}
  </section>;
}
