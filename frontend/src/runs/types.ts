import type {Failure} from '../shared/failures';
import type {ContentKind} from '../workflows/content';
import type {CanvasLayout,OutputRef,WorkflowDeliverable} from '../workflows/types';
import type {BrowserCollectionAuthorization,BrowserCollectionMode,EditingProvenance,FrozenWorkflowFile} from '../workflows/editor/types';
import type {GoalAuthorization,GoalEvidence,V3WorkflowSpec} from '../workflows/legacy/types';
import type {AgentTool, PurposeRunProgress, PurposeTrace, PurposeWorkflowSpec} from '../workflows/purpose/types';

export type RunAuthorization = {goal_authorization?:GoalAuthorization;browser_authorized?:true;computer_authorized?:true;review_plan_changes?:true;
  pause_before?:string[];
  allow_model_content?:true;content_model?:string;content_scope?:string;browser_collection_model?:string;browser_site_policy?:string;
  browser_collection_mode?:BrowserCollectionMode;browser_collection_policy?:string};
export type BrowserNetwork = {accepted?:Record<string,number>;refused?:Record<string,number>;bytes?:number};
export type PendingApproval = {action_id:string;digest:string;source:string;target:string;source_hash:string;target_hash:string;capability?:string;
  calendar?:{account:string;host:string;summary:string;start:string;end:string;uid:string;location:string;description:string}|null};
export type LiveBackgroundApproval = {
  version:string;node_id:string;child_run_id:string;action_digest:string;frame_id:string;
  action:{action:string;key?:string;shortcut?:'select_all'|'undo';x?:number;y?:number;characters?:number;mode?:'insert'|'replace';direction?:'up'|'down'|'left'|'right';amount?:number;mouse_button?:'left'|'right';effect_region?:[number,number,number,number];frame_sha256?:string};
  pointer_path?:{start:[number,number];end:[number,number];width:number;height:number};
};
export type DesktopPreview = {status:'ready';frame_id:string;node:string;stage:string;application:string;captured_utc:string;width:number;height:number;image_sha256:string;execution:'isolated'|'browser'|'office';kind?:'application'|'artifact'};
export type RunEvent = {kind:string;node?:string;backend?:string;reason?:string;previous_backend?:string|null};
export type TablePreview = {columns:string[];rows:(string|number|boolean|null)[][]};
export type ArtifactFile = {sha256:string;size:number;format?:string;preview?:TablePreview};
export type NodeArtifact = ArtifactFile & {path:string;
  provenance?:{inputs:Record<string,{label?:string;path:string;url?:string;upstream?:OutputRef}>}};
export function nodeArtifact(value:unknown):value is NodeArtifact {
  return !!value&&typeof value==='object'&&'path' in value&&typeof value.path==='string'&&
    'size' in value&&typeof value.size==='number'&&'sha256' in value&&typeof value.sha256==='string';
}
type PurposeCardProgress = NonNullable<PurposeRunProgress['purposes']>[string] & {
  completed?:number;total?:number;unverified_completion?:string[];outputs?:Record<string,unknown>;
};
export type RunReview = {kind:'content_request_unconfirmed';node_id:string};
export type ModelFailureKind = 'not_sent'|'rejected'|'response_unusable'|'outcome_unknown';
type RunModelFailure = {kind:ModelFailureKind;stage:'connect'|'request'|'response';code:string;duration_ms:number;
  http_status?:number;request_id?:string;attempt:number;node_id:string};
type ReusedOutput = {source_run_id:string;source_node_id:string};
export type LocalToolCall = {number:number;tool:AgentTool;tool_version:number;material:string;status:string;
  source:{path:string;sha256:string};parameters:Record<string,string>;sha256?:string;code?:string};
export type DispatchReceipt = {route:'local'|'agent'|'human';reason:string;choice?:string;confirmed?:boolean};
export type StepReceipt = {tool:string;status:string;calls:number;model_calls:number;unconfirmed_requests?:number;reused_from?:ReusedOutput;
  decision?:{status:string;stop_code?:string;selected_call?:number;output?:{sha256:string};tool_calls:LocalToolCall[];
    dispatch?:DispatchReceipt;
    reads?:{material:string;sha256:string;segments:number[];next:number|null}[];
    discoveries:{available:string[];authorization_required:string[]}[]}|null};
export type BusinessAgent = {status:string;waiting_inputs:Record<string,OutputRef>;waiting_for:string[];
  ready_inputs?:Record<string,OutputRef>;
  outputs:Record<string,{node:string;output:string;kind:string;sha256:string}>;steps:Record<string,StepReceipt>};
export type RepairScope = {retained:number;dependents:string[];independent:number};
export type PlanRevision = {revision:number;node_id:string;reason:string;added_steps:string[];method:string;
  repair_scope?:RepairScope;requested_column?:string;
  parameter_patch?:Partial<Record<'rules'|'label_column'|'value_column',string>>;
  previous_tool?:string;replacement_tool?:string;
  evidence_sha256?:string;selected?:string;superseded?:boolean};
export type TaskProgress = {
  state:'UNDECLARED'|'IN_PROGRESS'|'NEEDS_REVIEW'|'VERIFIED'; verified:number; total:number;
  items:{kind:'completion'|'deliverable'|'business'; label:string;step?:string;
    state:'PENDING'|'VERIFIED'|'MISSING'|'UNAVAILABLE'|'NEEDS_REVIEW'}[];
};
export type GoalReview = {
  step:string;kind:'sum'|'filter_eq'|'match_once'|'selection';expected:string;actual:string;
  kinds?:('sum'|'filter_eq')[];
  input_port?:string;
  before?:string;after?:string;missing?:number;multiple?:number;total?:number;missing_ids?:number;repeated_ids?:number;
  patch?:Partial<Record<'rules'|'selection',string>>;
};
export type PlanDecision = {node_id:string;reason:string;options?:string[];evidence_sha256?:string;
  revision:number;checkpoint_id:string;
  kind?:'browser_archive'|'browser_page'|'chart_type'|'column_binding'|'material_dispatch';
  archive_label?:string;archive_scope?:string;decline_option?:string;
  option_labels?:Record<string,string>;option_summaries?:Record<string,string>;recommended?:string;
  page_number?:number;page_count?:number;collected?:number;total?:number;
  requested_column?:string;column_usage?:string;repair_scope?:RepairScope;
  checked_steps?:string[];downstream_rejections?:number;
  option_counts?:Record<string,number>;
  option_methods?:Record<string,'field_mapping'|'extract_table'|'merge_tables'|'select_table'>};
export type RunCheckpoint = {version:string;checkpoint_id:string};
export type PausedPlanChange = {
  node_id:string;kind:'added'|'removed'|'modified';field:string;before:string;after:string;
};
export type PausedPlanPreview = {
  preview_digest:string;
  execution_edges?:{source:string;target:string;kind:'data'|'order'}[];
  goal_reviews?:GoalReview[];
  pending_goal_steps?:string[];
  goals_changed?:boolean;
  changes?:PausedPlanChange[];
  affected_steps?:string[];
  invalidated_breakpoints?:string[];
  invalidated_steps:string[];
  retained_steps:string[];
  pending_steps:string[];
  purpose_trace:PurposeTrace;
};
export type Run = {run_id:string;workflow_id?:string;workflow_file?:FrozenWorkflowFile;started_utc?:string;format_retired?:boolean;version:string;status:string;nodes:Record<string,string>;outputs:Record<string,Record<string,unknown>>;goal_evidence?:Record<string,GoalEvidence>;error_type?:string;failure?:Failure|null;events?:RunEvent[];workflow?:V3WorkflowSpec;checkpoint_id?:string;pending_approval?:PendingApproval|null;live_approval?:LiveBackgroundApproval|null;schedule?:string[];editing?:EditingProvenance;editing_layout?:CanvasLayout;options?:{execution?:'background'};desktop_preview?:DesktopPreview|null;current_action?:{node:string;action:string;application:string;step:number;total:number};runtime?:{model_calls:number;tokens_charged:number;actions:number;execution?:'background'|'legacy';cancel_requested:boolean};
  reused_outputs?:Record<string,ReusedOutput>;purpose_document?:PurposeWorkflowSpec;purpose_progress?:Record<string,PurposeCardProgress>;purpose_trace?:PurposeTrace;authored_version?:string;review?:RunReview;model_failure?:RunModelFailure;can_continue_model?:true;can_retry_unknown_model?:true;
  business_agents?:Record<string,BusinessAgent>;
  goal_review?:GoalReview;
  pause_before?:string[];
  paused_before?:string|null;
  edit_waits_for_review?:boolean;
  next_nodes?:string[];
  invalidated_breakpoints?:string[];
  task_progress?:TaskProgress;
  plan_revisions?:PlanRevision[];plan_decision?:PlanDecision;review_plan_changes?:true;partial_sample_nodes?:string[];archive_declined?:string;
  repair_declined?:'browser_page'|'chart_type';
  content_model_progress?:'accepted'|'generating';
  browser_collection?:BrowserCollectionAuthorization;
  browser_collection_progress?:Record<string,{collected:number;limit:number;missing?:number;end?:'limit'|'exhausted'|'ordered_prefix'|null;stop?:string;
    landed_url?:string;last_observed?:{url:string;title:string};search_offered?:boolean;search_submitted_url?:string;search_result_url?:string;
    search_filled?:boolean;search_detail?:{url:string;title:string;href:string;label:string};browser_closed?:boolean;network?:BrowserNetwork;
    completion?:{url:string;evidence?:string;rank_by?:string;rank_count?:number;rank_direction?:'asc'|'desc'};
    records?:{url:string;collected_at:string;values:Record<string,string|null>}[]}>};
export type RunReviewKind = 'plan_choice'|'column_choice'|'chart_choice'|'page_choice'|'plan_review'|'result_review'|'goal_review';
export type RunSummary = {run_id:string;workflow_id?:string|null;workflow_file?:FrozenWorkflowFile|null;workflow_name?:string|null;version:string;status:string;started_utc:string;format_retired?:boolean|null;model_failure_kind?:ModelFailureKind;review_kind?:RunReviewKind};
export type DeliveryItem = WorkflowDeliverable & {kind:ContentKind;author_source?:OutputRef;value?:unknown;file?:ArtifactFile&{name:string}};
export type DeliverySnapshot = {run_id:string;workflow_id:string|null;state:'pending'|'available'|'failed'|'cleaned'|'unavailable'|'none';pinned:boolean;is_latest:boolean;can_retry:boolean;items:DeliveryItem[]};
export type WorkflowDeliveries = {workflow_id:string;latest:DeliverySnapshot|null;history:DeliverySnapshot[]};
export type CleanupDelivery = {files:number;bytes:number;candidates:{run_id:string;files:number;bytes:number}[]};

export function isCompletedNodeStatus(status:string) {
  return status==='SUCCEEDED'||status==='REUSED';
}

export const STATUS:Record<string,string> = {
  DRAFT:'待校验',PENDING:'待执行',QUEUED:'排队中',RUNNING:'执行中',SUCCEEDED:'已完成',REUSED:'已复用',FAILED:'执行失败',
  WAITING_CHOICE:'等待核对',
  BLOCKED:'已阻断',WAITING_APPROVAL:'等待审批',PAUSING:'正在暂停',PAUSED:'已暂停',REJECTED:'已拒绝',INTERRUPTED:'已中断',NEEDS_REVIEW:'需人工核对',
  CONFLICT:'资源冲突',CANCELLING:'正在取消',CANCELLED:'已取消',BUDGET_EXCEEDED:'预算已用尽',
  UNKNOWN:'结果未知',MODEL_UNCONFIRMED:'AI 处理已停止',MODEL_FAILED:'AI 处理失败',
};

export function activeBackgroundApproval(run:Run) {
  return ['RUNNING','PAUSING'].includes(run.status) && run.live_approval?.version === run.version
    && run.workflow?.nodes.some(node => node.id === run.live_approval?.node_id && node.tool === 'app.background_artifact')
    ? run.live_approval : undefined;
}
