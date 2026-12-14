import {RotateCcw} from 'lucide-react';
import {runHistoryLabels} from './runLabels';
import {STATUS} from './types';
import type {RunSummary} from './types';

export default function RecoverableRuns({history,busy,onSelect,onShowAll}:{
  history:RunSummary[];busy:boolean;onSelect:(id:string)=>void;onShowAll:()=>void;
}){
  const runs=history.filter(run=>!run.format_retired&&['PAUSING','PAUSED','INTERRUPTED'].includes(run.status));
  if(!runs.length)return null;
  const labels=runHistoryLabels(runs);
  return <section className="recoverable-runs" aria-label="待处理的运行">
    <h2>待处理的运行</h2>
    <ul>{runs.slice(0,4).map(run=><li key={run.run_id}>
      <button type="button" className="button secondary" disabled={busy} onClick={()=>onSelect(run.run_id)}>
        <RotateCcw size={14} aria-hidden="true"/><span>{labels.get(run.run_id)}</span>
        <strong>{STATUS[run.status]}</strong>
      </button>
    </li>)}</ul>
    {runs.length>4&&<button type="button" className="button secondary" disabled={busy} onClick={onShowAll}>查看项目全部运行</button>}
  </section>;
}
