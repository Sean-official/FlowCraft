import { AlertTriangle, ShieldCheck, X } from 'lucide-react';
import { useEffect, useRef } from 'react';
import type {Run} from './types';
import {approvalKind,approvalStep,artifactFilename,isManagedArtifactPath} from './runLabels';

export default function ApprovalDialog({run,busy,onDecide,onClose}:{run:Run;busy:boolean;onDecide:(allowed:boolean)=>void;onClose:()=>void}){
  const action=run.pending_approval;
  const dialog=useRef<HTMLDialogElement>(null);
  const heading=useRef<HTMLHeadingElement>(null);
  useEffect(()=>{
    const element=dialog.current;
    element?.showModal();
    heading.current?.focus({preventScroll:true});
    return ()=>element?.close();
  },[action?.digest]);
  if(!action)return null;
  const kind=approvalKind(action);
  const move=kind==='move';
  const calendar=kind==='calendar';
  const effect=calendar?'创建日历事件':move?'移动':'覆盖';
  const step=approvalStep(run,action);
  const managed=isManagedArtifactPath(action.source);
  const source=managed?(calendar?'本次运行中的日历草稿':'本次运行中的文件'):action.source;
  return <dialog ref={dialog} className="approval-dialog" aria-labelledby="approval-title" onCancel={event=>{event.preventDefault();if(!busy)onClose();}}>
    <div className="approval-dialog-heading"><span className="warning-symbol"><ShieldCheck size={22}/></span><button className="icon-button" aria-label="稍后处理审批" onClick={onClose} disabled={busy}><X size={18}/></button></div>
    <h2 id="approval-title" ref={heading} tabIndex={-1}>{calendar?'确认创建外部日历事件':move?'确认移动文件':'确认覆盖已有文件'}</h2>
    <div className="approval-warning"><AlertTriangle size={16}/><span>{calendar?'批准后，将向项目绑定的日历提交此草稿。':move?'批准后，源文件将移至下方的新路径。':'写入已暂停。批准后，源文件内容将替换目标文件。'}</span></div>
    {step&&<p>{step.label}</p>}
    {calendar ? action.calendar ? <dl className="approval-details">
      <dt>账号与服务</dt><dd>{action.calendar.account} · {action.calendar.host}</dd>
      <dt>事件</dt><dd>{action.calendar.summary}</dd><dt>UTC 时间</dt><dd>{action.calendar.start} – {action.calendar.end}</dd>
      {action.calendar.location&&<><dt>地点</dt><dd>{action.calendar.location}</dd></>}
      {action.calendar.description&&<><dt>说明</dt><dd>{action.calendar.description}</dd></>}
      <dt>草稿来源</dt><dd>{source}</dd>
    </dl> : <p>暂时无法核实日历审批摘要，请重新核对草稿。</p> :
    <dl className="approval-details"><dt>来源</dt><dd>{source}</dd><dt>目标文件</dt><dd>{action.target}</dd></dl>}
    <details className="approval-verification"><summary>技术详情</summary>
      <dl className="approval-details">
        {calendar&&action.calendar&&<><dt>事件 UID</dt><dd>{action.calendar.uid}</dd></>}
        {managed&&<><dt>暂存文件</dt><dd>{artifactFilename(action.source)}</dd></>}
        <dt>{calendar?'日历账号与目标指纹':'现有内容 SHA-256'}</dt><dd className="fingerprint">{action.target_hash}</dd>
        <dt>将写入的内容 SHA-256</dt><dd className="fingerprint">{action.source_hash}</dd>
        <dt>操作编号</dt><dd className="fingerprint">{action.action_id}</dd>
        <dt>执行版本</dt><dd className="fingerprint">{run.version}</dd>
        <dt>动作指纹</dt><dd className="fingerprint">{action.digest}</dd>
      </dl>
    </details>
    <p className="approval-scope">批准仅对本次{effect}有效。拒绝将停止此次运行。</p>
    <div className="approval-buttons"><button className="button secondary" onClick={()=>onDecide(false)} disabled={busy}>拒绝{effect}</button><button className="button primary" onClick={()=>onDecide(true)} disabled={busy||(calendar&&!action.calendar)}><ShieldCheck size={15}/>{busy?'正在处理…':`批准${effect}并继续`}</button></div>
  </dialog>;
}
