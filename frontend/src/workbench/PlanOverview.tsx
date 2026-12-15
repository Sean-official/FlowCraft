import {ClipboardCheck} from 'lucide-react';
import {isCompletedNodeStatus,STATUS,type Run} from '../runs/types';
import {resolveRunStep} from '../runs/runLabels';
import type {PurposeWorkflowSpec} from '../workflows/purpose/types';

type Props={
  workflow:PurposeWorkflowSpec;run:Run|null;status:string;action?:string;
  lockNotice?:string;detailsVisible:boolean;original:boolean;revision?:number;canSwitch:boolean;onSwitch:()=>void;
  onResults:()=>void;onDetails:()=>void;
};

export function runCounts(run:Run){
  const states=Object.values(run.nodes);
  return {completed:states.filter(isCompletedNodeStatus).length,total:states.length};
}

export default function PlanOverview({workflow,run,status,action,lockNotice,detailsVisible,original,revision,
  canSwitch,onSwitch,onResults,onDetails}:Props){
  if(!run){
    const unplanned=workflow.nodes.filter(node=>node.kind==='purpose'&&!node.subflow?.nodes.length).length;
    return unplanned?<div className="journey-strip" role="status">有 {unplanned} 个目标还需要添加执行步骤。</div>:null;
  }
  const counts=runCounts(run);
  const current=resolveRunStep(run,run.current_action?.node??
    Object.entries(run.nodes).find(([,state])=>state==='RUNNING')?.[0]);
  const next=status==='PAUSED'&&resolveRunStep(run,run.paused_before??run.next_nodes?.[0]);
  const review=!!action&&['NEEDS_REVIEW','UNKNOWN'].includes(status);
  return <section className="journey-strip run-progress" aria-label="画布计划与进度" data-status={status}>
    {original?<strong>调整前的计划</strong>:<>
      {!review&&<strong className="journey-state">{STATUS[status]||'查看运行情况'}</strong>}
      {!!counts.total&&<span className="journey-count">
        <progress aria-hidden="true" value={counts.completed} max={counts.total}/>
        {status==='SUCCEEDED'?'':'已完成 '}{counts.completed}/{counts.total} 步
      </span>}
      {current&&['RUNNING','PAUSING'].includes(status)&&<span>当前步骤 · {current.label}</span>}
      {next&&<span>下一步 · {next.label}</span>}
      {status==='CANCELLED'&&<span>已完成的操作不会撤销。</span>}
    </>}
    {lockNotice&&<span role="status">{lockNotice}</span>}
    {status==='SUCCEEDED'&&!run.format_retired
      ?<button type="button" className="button secondary" onClick={onResults}>查看结果</button>
      :(!detailsVisible||review)&&<button type="button" className="button secondary" aria-controls="workbench-panel-run"
          onClick={onDetails}>{review&&<><ClipboardCheck size={15} aria-hidden="true"/>{STATUS[status]} · </>}{action||'查看运行详情'}</button>}
    {canSwitch&&<button type="button" className="button secondary" onClick={onSwitch}>
      {original?'查看执行计划':revision?`修订 ${revision} · 查看原计划`:'查看原计划'}
    </button>}
  </section>;
}
