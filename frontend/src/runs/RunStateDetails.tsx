import {ScanLine} from 'lucide-react';
import {requiresResultReview} from './failures';
import {approvalKind, approvalStep, resolveRunStep, runWriteTarget} from './runLabels';
import {activeBackgroundApproval, isCompletedNodeStatus, type Run} from './types';
import './run-state-details.css';

export default function RunStateDetails({run,canResume,canLocate,onLocate}:{
  run:Run;canResume:boolean;canLocate:(id:string)=>boolean;onLocate:(id:string)=>void;
}){
  const liveApproval=activeBackgroundApproval(run);
  const running=run.status==='PAUSING'
    ?liveApproval?.node_id??run.current_action?.node??Object.entries(run.nodes).find(([,state])=>state==='RUNNING')?.[0]:undefined;
  const current=resolveRunStep(run,running);
  const reviewing=!!run.plan_decision||requiresResultReview(run);
  const paused=run.status==='PAUSED'&&!reviewing;
  const interrupted=run.status==='INTERRUPTED'&&!reviewing;
  const next=paused||interrupted?resolveRunStep(run,run.paused_before??run.next_nodes?.[0]):null;
  const target=runWriteTarget(run,next?.id);
  const finished=Object.keys(run.outputs).filter(id=>isCompletedNodeStatus(run.nodes[id]));
  const last=interrupted?resolveRunStep(run,finished.at(-1)):null;
  const completed=Object.values(run.nodes).filter(isCompletedNodeStatus).length;
  const approval=run.status==='WAITING_APPROVAL'?run.pending_approval:null;
  const pendingStep=approval?approvalStep(run,approval):null;
  const pendingKind=approval&&approvalKind(approval);
  const invalidated=run.invalidated_breakpoints??[];
  const names=[...new Set(invalidated.flatMap(id=>{
    const step=resolveRunStep(run,id);
    return step?[`「${step.label}」`]:[];
  }))];
  const locate=[current,pendingStep,next,last].find(step=>step&&canLocate(step.id));
  if(!paused&&!interrupted&&run.status!=='PAUSING'&&!approval&&!invalidated.length)return null;
  return <section className="run-state-details" aria-label="运行状态说明">
    <div role="status">
      {run.status==='PAUSING'&&<p>{current
        ?<>「{current.label}」{liveApproval?'等待界面审批':'正在执行'}，完成后将暂停并保存进度。</>
        :'已请求暂停，正在等待执行器保存进度。'}</p>}
      {paused&&<>
        <p>{run.paused_before?'已到达预设停点。':'运行进度已保存。'}已完成 {completed}/{Object.keys(run.nodes).length} 步。</p>
        {next&&<p>下一步 <strong>{next.label}</strong>{run.paused_before&&!run.failure?'，将在继续后开始执行。':'。'}</p>}
        {run.edit_waits_for_review&&<p>已有分支等待核对。请先继续运行并处理该选择。</p>}
      </>}
      {interrupted&&<>
        <p>{last?<>上次已确认完成「{last.label}」。</>:'目前没有已核验的步骤结果。'}
          {canResume?'输入和已完成结果通过核验后，将从检查点继续。':'可查看已确认的步骤和结果。'}</p>
        {next&&<p>{canResume?'待恢复步骤':'停止时的下一步'} <strong>{next.label}</strong></p>}
      </>}
      {target&&<p>{interrupted&&!canResume?'目标文件':'预计写入'} <code>{target}</code></p>}
      {pendingStep&&<p>待审批步骤 <strong>{pendingStep.label}</strong></p>}
      {approval&&(pendingKind==='calendar'
        ?<p>请核对日历草稿和目标日历。</p>
        :pendingKind==='move'
          ?<p>移动文件需要审批。请核对新路径 <code>{approval.target}</code>。</p>
          :<p>目标文件已存在。请核对 <code>{approval.target}</code>，批准后将替换原有内容。</p>)}
      {!!invalidated.length&&<p>{invalidated.length} 个预设停点因计划调整而失效。{names.length>0&&<>涉及{names.join('、')}。</>}</p>}
    </div>
    {locate&&<button className="button secondary" type="button" onClick={()=>onLocate(locate.id)}>
      <ScanLine size={14} aria-hidden="true"/>{locate===current?'在画布中查看当前步骤':locate===next?'在画布中查看下一步'
        :locate===pendingStep?'在画布中查看待审批步骤':'在画布中查看已确认步骤'}
    </button>}
    {!!invalidated.length&&<details>
      <summary>技术详情</summary>
      <p>失效停点编号 <code>{invalidated.join('、')}</code></p>
    </details>}
  </section>;
}
