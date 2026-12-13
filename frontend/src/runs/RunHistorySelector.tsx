import {RotateCcw} from 'lucide-react';
import {STATUS} from './types';
import type {RunSummary} from './types';
import {displayRunStatus} from './failures';
import {runDate,runHistoryLabels} from './runLabels';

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
      <label><span>范围</span><select aria-label="运行范围" value={project ? 'project' : 'workflow'} onChange={event=>onScope(event.target.value)}>
        <option value="workflow" disabled={!workflowId}>当前工作流</option>
        <option value="project">项目全部运行</option>
      </select></label>
      <button type="button" className="icon-button" title="刷新运行记录" aria-label="刷新执行记录" disabled={disabled} onClick={onRefresh}><RotateCcw size={15}/></button>
    </div>
    <label><span>选择运行</span><select aria-label="选择运行" disabled={disabled||!visible.length}
      value={visible.some(run=>run.run_id===selected) ? selected : ''} onChange={event=>onSelect(event.target.value)}>
      <option value="" disabled>{visible.length ? '选择一条运行' : '尚无运行记录'}</option>
      {[...groups].map(([date,items])=>{
        const labels=runHistoryLabels(items,false);
        return <optgroup key={date} label={date}>
          {items.map(run=>{
            const status=displayRunStatus(run.status,run.model_failure_kind);
            return <option key={run.run_id} value={run.run_id}>{labels.get(run.run_id)} · {STATUS[status]||'状态未记录'}</option>;
          })}
        </optgroup>;
      })}
    </select></label>
  </section>;
}
