import {legacyFailure,structuredFailure} from '../shared/failures';
import type {Failure} from '../shared/failures';
import type {ModelFailureKind,Run} from './types';

const modelMessages:Record<ModelFailureKind,string> = {
  not_sent: '系统未能向模型服务发送请求，已停止后续步骤。',
  rejected: '模型服务拒绝了本次请求，系统已停止后续步骤。',
  response_unusable: '系统收到了模型回复，但无法生成这一步所需的结果，已停止后续步骤。',
  outcome_unknown: '系统无法确认本次模型请求的结果，已停止后续步骤。',
};

const rejectionReasons = new Map([
  ['MODEL_AUTH', '当前模型服务拒绝访问，本次处理已停止。'],
  ['MODEL_QUOTA', '模型服务的用量额度不足，本次处理已停止。'],
  ['MODEL_RATE_LIMIT', '模型服务限制了本次请求频率，后续步骤已停止。'],
]);

export function modelRunFailure(run:Run|null|undefined) {
  if (!run || run.format_retired) return null;
  const diagnostic = run.model_failure;
  const legacyNode = run.review?.kind === 'content_request_unconfirmed' ? run.review.node_id : undefined;
  const node_id = diagnostic?.node_id || legacyNode;
  if (!node_id) return null;
  const kind = diagnostic?.kind || 'outcome_unknown';
  let message = modelMessages[kind];
  if (kind === 'outcome_unknown' && diagnostic?.code === 'MODEL_TIMEOUT') {
    message = '模型调用超时，系统无法确认本次请求的结果，已停止后续步骤。';
  } else if (kind === 'rejected' && diagnostic) {
    message = rejectionReasons.get(diagnostic.code) || message;
  }
  return {kind, node_id, title: kind === 'outcome_unknown' ? 'AI 处理已停止' : 'AI 处理失败', message};
}

export function displayRunStatus(status:string, kind?:ModelFailureKind) {
  if (kind === 'outcome_unknown') return 'MODEL_UNCONFIRMED';
  return kind ? 'MODEL_FAILED' : status;
}

export function displayNodeStatus(run:Run|null, node:string) {
  if (!run) return undefined;
  const model = modelRunFailure(run);
  const status = run.nodes[node];
  if (model?.node_id === node) return displayRunStatus(status, model.kind);
  return status === 'SUCCEEDED' && Object.hasOwn(run.reused_outputs ?? {}, node) ? 'REUSED' : status;
}

export function displayPurposeProgress(run:Run|null) {
  if (!run) return undefined;
  const waiting = !!run.plan_decision || ['QUEUED', 'RUNNING', 'PAUSING', 'PAUSED', 'WAITING_APPROVAL'].includes(run.status);
  const visibleState = (status:string) => waiting && status === 'BLOCKED' ? 'PENDING' : status;
  const nodes = Object.fromEntries(Object.entries(run.nodes).map(([id, status]) => [id, visibleState(status)]));
  const purposes = Object.fromEntries(Object.entries(run.purpose_progress ?? {}).map(([id, card]) => [id, {
    ...card, status: visibleState(card.status),
    steps: Object.fromEntries(Object.entries(card.steps).map(([step, status]) => [step, visibleState(status)])),
  }]));
  for (const [id, agent] of Object.entries(run.business_agents??{})) {
    if(purposes[id])purposes[id]={...purposes[id],status:visibleState(agent.status)};
    else nodes[id]=visibleState(agent.status);
  }
  for (const id of Object.keys(run.reused_outputs ?? {})) {
    if (run.nodes[id] !== 'SUCCEEDED') continue;
    const origin = run.purpose_trace?.steps[id];
    if (!origin?.step) {
      nodes[origin?.node ?? id] = 'REUSED';
      continue;
    }
    const card = purposes[origin.node];
    if (card?.steps[origin.step] === 'SUCCEEDED') {
      purposes[origin.node] = {...card, steps: {...card.steps, [origin.step]: 'REUSED'}};
    }
  }
  const model = modelRunFailure(run);
  if (model) {
    const status = displayRunStatus(run.status, model.kind);
    const origin = run.purpose_trace?.steps[model.node_id];
    const card = origin && purposes[origin.node];
    if (origin?.step && card) purposes[origin.node] = {
      ...card, status, steps: {...card.steps, [origin.step]: status}, failure: undefined,
    };
    else nodes[origin?.node ?? model.node_id] = status;
  }
  return {nodes, purposes};
}

export function runFailure(run:Run|null):Failure|null{
  if(!run)return null;
  if(run.format_retired)return structuredFailure(run.failure);
  const model = modelRunFailure(run);
  if (model) return {code: 'MODEL_EXECUTION_FAILED', title: model.title, message: model.message, node_id: model.node_id, next_step: ''};
  if(!['FAILED','NEEDS_REVIEW','CONFLICT','BUDGET_EXCEEDED','REJECTED'].includes(run.status))return null;
  if(run.status==='REJECTED'&&!run.failure)return null;
  const failure=structuredFailure(run.failure)||legacyFailure(run.error_type||(run.status==='NEEDS_REVIEW'?'ReplayBlocked':run.status==='BUDGET_EXCEEDED'?'BudgetExceeded':run.status==='CONFLICT'?'Conflict':'UnknownError'));
  return {...failure,node_id:failure.node_id||Object.entries(run.nodes).find(([,state])=>state==='FAILED')?.[0]};
}
