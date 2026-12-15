import {ChevronRight} from 'lucide-react';
import {displayRunStatus} from './failures';
import {runHistoryLabels,runHistoryStatus} from './runLabels';
import type {RunSummary} from './types';
import './run-state-details.css';

const pendingStatuses=['PAUSING','PAUSED','WAITING_APPROVAL','INTERRUPTED','NEEDS_REVIEW','UNKNOWN','MODEL_UNCONFIRMED'];

export default function RecoverableRuns({history,selected,busy,onSelect,onShowAll}:{
  history:RunSummary[];selected?:string;busy:boolean;onSelect:(id:string)=>void;onShowAll:()=>void;
}){
  const runs=history.filter(run=>run.run_id!==selected&&!run.format_retired
    && pendingStatuses.includes(displayRunStatus(run.status,run.model_failure_kind,run.review_kind)));
  if(!runs.length)return null;
  const labels=runHistoryLabels(runs);
  return <section className="recoverable-runs" aria-label="待处理的运行">
    <h2>待处理的运行</h2>
    <ul>{runs.slice(0,4).map(run=><li key={run.run_id}>
      <button type="button" className="button secondary" disabled={busy} onClick={()=>onSelect(run.run_id)}>
        <span className="pending-run-name" title={labels.get(run.run_id)}>{labels.get(run.run_id)}</span>
        <strong>{runHistoryStatus(run)}</strong><ChevronRight size={14} aria-hidden="true"/>
      </button>
    </li>)}</ul>
    {runs.length>4&&<button type="button" className="button secondary" disabled={busy} onClick={onShowAll}>查看项目全部运行</button>}
  </section>;
}
