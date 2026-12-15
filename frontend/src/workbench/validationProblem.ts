import type {Failure} from '../shared/failures';
import {isFilePortKind, purposeInputs} from '../workflows/purpose/operationCatalog';
import {purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import type {PurposeWorkflowSpec} from '../workflows/purpose/types';

export function describeValidationProblem(workflow: PurposeWorkflowSpec, failure: Failure, deliverable?: string) {
  const location = failure.location || [];
  const [scope, , fieldInList] = location;
  const node = workflow.nodes.find(item => item.id === failure.node_id);
  const step = node?.kind === 'purpose' ? node.subflow?.nodes.find(item => item.id === failure.step_id) : undefined;
  const name = node?.kind === 'purpose'
    ? (node.name.trim() && node.name.trim() !== '目的节点' ? node.name.trim() : node.purpose.trim().slice(0, 52)) || '任务目标'
    : node ? purposeNodeTitle(node) : undefined;
  const binding = scope === 'bindings' || location[3] === 'bindings';
  const field = failure.input_id || (!binding ? failure.field : undefined);
  const steps = node?.kind === 'purpose' && (failure.purpose_code === 'PURPOSE_UNEXPANDED' ||
    failure.purpose_code === 'PURPOSE_REVIEW_REQUIRED' || (!step && location[2] === 'subflow'));
  if (scope === 'deliverables') {
    const index = workflow.deliverables.findIndex(item => item.name === deliverable);
    const message = deliverable && fieldInList === 'source' && failure.purpose_code === 'REFERENCE'
      ? `『${deliverable}』的来源已失效，请重新选择节点输出。`
      : deliverable ? `『${deliverable}』 · ${failure.message}` : failure.message;
    return {message, inlineMessage: message, failure, location: index >= 0 ? ['deliverables', index, ...location.slice(2)] : ['deliverables']};
  }
  const affected = step || node;
  const input = affected && purposeInputs(affected).find(item => item.name === field);
  let inlineMessage = failure.message;
  if (failure.purpose_code === 'INPUT_MISSING') {
    if (input?.kind === 'table' && input.connectable !== false) inlineMessage = `请为「${input.label}」选择要处理的表格。`;
    else if (input && input.connectable !== false && isFilePortKind(input.kind)) inlineMessage = `请为「${input.label}」选择项目文件或前面步骤的结果。`;
    else if (input) inlineMessage = `请配置「${input.label}」。`;
    else if (field === 'capability') inlineMessage = '请选择后台应用能力。';
    else if (field === 'task') inlineMessage = '请填写要在应用中完成的操作。';
  }
  const target = name && (step ? `${name} · ${purposeNodeTitle(step)}` : name);
  const message = target && failure.purpose_code === 'PURPOSE_UNEXPANDED'
    ? `「${target}」还没有执行步骤。请添加步骤或让 AI 规划。`
    : target ? `『${target}』 · ${inlineMessage}` : inlineMessage;
  return {nodeId: node?.id, stepId: step?.id, steps, field, message, inlineMessage, failure, location};
}
