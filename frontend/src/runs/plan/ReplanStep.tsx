import {useState} from 'react';
import {Pencil, Sparkles} from 'lucide-react';
import {purposeNodeTitle} from '../../workflows/purpose/nodeLabels';
import type {Run} from '../types';

type Props = {
  run: Run;
  configured: boolean;
  onEdit: (node: string, step?: string) => void;
  onPlan: (node: string, instruction: string) => void;
};

export default function ReplanStep({run, configured, onEdit, onPlan}: Props) {
  const [guidance, setGuidance] = useState('');
  const id = run.plan_decision?.node_id ?? run.failure?.node_id;
  const reviewing = run.status === 'NEEDS_REVIEW' && run.plan_decision;
  if (!id || (!reviewing && run.status !== 'FAILED') || run.review || run.model_failure?.kind === 'outcome_unknown'
      || run.error_type === 'ReplayBlocked' || run.failure?.code === 'NEEDS_REVIEW') return null;
  const origin = run.purpose_trace?.steps[id];
  const owner = run.purpose_document?.nodes.find(node => node.id === (origin?.node ?? id));
  if (!owner) return null;
  const canPlan = owner.kind === 'purpose' && !!origin?.step && configured;
  const propose = () => {
    // Only authoring IDs and a stable code cross into the planner. Keep observations, raw
    // errors, outputs and evidence in the run and preserve the caller's existing file binding.
    const code = run.failure?.code ?? '';
    const reason = /^[A-Z][A-Z_0-9]{0,79}$/.test(code) ? '，错误码为 ' + code : '';
    const completed = Object.entries(run.purpose_trace?.steps ?? {}).flatMap(([key, entry]) =>
      entry.node === owner.id && entry.step && run.nodes[key] === 'SUCCEEDED' ? [entry.step] : []);
    const instruction = [
      '本次运行在步骤 ' + origin?.step + ' 停止' + reason + '。请针对这个问题重新规划此目的卡。',
      completed.length ? '本卡已完成 ' + completed.join('、') + '。尽量保留这些步骤及已有交接。' : '',
      '保持原有目标与交付要求，不假设上次运行的产物可直接使用。',
      guidance.trim(),
    ].filter(Boolean).join('\n');
    onPlan(owner.id, instruction);
  };
  return <details className="step-replan">
    <summary>重新规划 · {purposeNodeTitle(owner)}</summary>
    <p>本次运行保持停止。修改工作流后须重新执行，已完成的步骤可能再次运行。</p>
    {canPlan && <label>补充要求（可选）
      <textarea rows={2} maxLength={1000} value={guidance} onChange={event=>setGuidance(event.target.value)}
        placeholder="例如，改用另一种表格读取方式"/>
    </label>}
    <div className="run-review-actions">
      {canPlan && <button type="button" className="button primary" onClick={propose}>
        <Sparkles size={14}/>让 AI 重新规划</button>}
      <button type="button" className="button secondary" onClick={()=>onEdit(owner.id, origin?.step)}>
        <Pencil size={14}/>手动修改步骤</button>
    </div>
    {canPlan && <p>规划模型将收到目的卡、停止位置、系统记录的错误类别和补充要求。新方案先在画布上预览。</p>}
  </details>;
}
