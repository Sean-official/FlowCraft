import type {WorkspaceFileInput} from '../../workspace/fileReference';
import type {ContentKind} from '../content';
import type {OutputRef, WorkflowDeliverable, WorkflowEdge} from '../types';
import type {ToolName} from '../tools';

export type PurposeCapability = {id:string;name?:string;output_kind:ContentKind;format:string;terminal_only:boolean;
  choiceLabel?:string;
  input_format?:string;visual?:boolean;local_visual?:boolean;screenshot_only?:boolean;working_copy?:boolean;
  video_content_check?:boolean;video_reference_ms?:number};
export type ChooseDesktopApplication = (onSelected?: (capability: PurposeCapability, source?: WorkspaceFileInput, replaceFile?:boolean) => void) => void;
export type PurposePortOptions = {historical?: boolean; capabilities?: readonly PurposeCapability[];chooseApplication?:ChooseDesktopApplication};
export type PurposeTrace = {steps:Record<string,{node:string;step?:string}>;purposes:Record<string,{steps:string[];outputs:Record<string,OutputRef>;evidence:Record<string,OutputRef>}>};

export type PurposePortKind = ContentKind | 'path' | 'sha256' | 'integer' | 'directory' | 'url' | 'filename_pattern';
export type PurposeTool = Exclude<ToolName, 'app.background_artifact' | 'app.save_text' | 'text.summarize'>;
export type PurposeValue = string | WorkspaceFileInput;
export type BusinessGoal =
  | {kind:'sum';column:string}
  | {kind:'filter_eq';column:string;value:string}
  | {kind:'match_once';row_id?:string}
  | {kind:'selection';path:(string|number)[]};
export type PurposeFixedNode = {id: string; name?:string|null; goal?:string|null; goal_checks?:BusinessGoal[]; suggest_pause_before?:boolean;
  tool: PurposeTool; inputs: Record<string, PurposeValue>; kind?: never};
export type PurposeComputerNode = {
  id: string;
  kind: 'computer';
  capability: string;
  task: string;
  verify_observation?: 'video_content';
  inputs: Record<string, PurposeValue>;
  output: {kind: ContentKind; format?: string};
};
export type MaterialKind = 'text' | 'json' | 'table' | 'image';
export type ContentMaterial = {kind: MaterialKind; label?: string; value?: WorkspaceFileInput};
export type AgentTool = 'data.transform' | 'json.select' | 'text.search' | 'artifact.read_slice';
export type MaterialDispatch = Extract<BusinessGoal,{kind:'filter_eq'|'selection'}>;
export type AgentOptions = {version?:1;tools:AgentTool[];initial_tools?:AgentTool[];
  max_model_calls?:number;max_tool_calls?:number;max_tokens?:number;dispatch?:MaterialDispatch};
export type PurposeContentNode = {
  id: string;
  kind: 'content';
  instruction: string;
  agent?: AgentOptions | null;
  inputs: Record<string, ContentMaterial>;
  output: {kind: 'text' | 'json'; required_fields?: string[]};
};
export type PurposeOperation = PurposeFixedNode | PurposeComputerNode | PurposeContentNode;
export type PurposeInput = {kind: PurposePortKind; label?: string; value?: PurposeValue};
export type PurposeOutput = {kind: PurposePortKind; label?: string};
export type PurposeReview = {
  purpose: string;
  inputs: Record<string, PurposePortKind>;
  outputs: Record<string, PurposePortKind>;
  completion: Record<string, string>;
};
export type PurposeNode = {
  id: string;
  kind: 'purpose';
  name: string;
  purpose: string;
  inputs: Record<string, PurposeInput>;
  outputs: Record<string, PurposeOutput>;
  completion: Record<string, string>;
  subflow?: PurposeSubflow | null;
  review?: PurposeReview | null;
};
export type PurposeGraphNode = PurposeOperation | PurposeNode;
export type PurposeTarget = {node: string; input: string};
export type PurposeBinding = {source: OutputRef; target: PurposeTarget};
export type PurposeInputChoice = {binding: PurposeBinding} | {port: string} | null;
export type PurposeGraph<T extends PurposeGraphNode = PurposeGraphNode> = {nodes: T[]; bindings: PurposeBinding[]; order: WorkflowEdge[]};
export type PurposeSubflow = PurposeGraph<PurposeOperation> & {
  source_positions?: Record<string, number>;
  input_map: (PurposeTarget & {port: string})[];
  output_map: Record<string, OutputRef>;
  evidence: Record<string, OutputRef>;
};
export type PurposeWorkflowSpec = PurposeGraph & {
  schema_version: 4 | 5;
  name: string;
  deliverables: WorkflowDeliverable[];
};

export type PurposePlanningIssue = {
  code: 'invalid_candidate' | 'unsupported_capability' | 'no_plan' | 'missing_material' | 'planning_gap';
  stage?: 'response' | 'parameters' | 'ports' | 'dependencies' | 'planning';
  rule?: string;
  label?: string;
  input?: string;
  kind?: PurposePortKind;
  location?: (string | number)[];
  message?: string;
  step?: string;
  needed?: string;
  downstream?: string[];
  action?: 'add_source' | 'configure_application';
  application_id?: string;
};
export type PurposeCanvasPreview = {nodeId: string; candidate: PurposeNode | null; issue: PurposePlanningIssue | null; suggestionId: string | null};

export type PurposeRunProgress = {
  nodes?: Record<string, string>;
  purposes?: Record<string, {status: string; steps: Record<string, string>; failure?: string | null}>;
};

export type PurposePort = {name: string; label: string; kind: PurposePortKind; connectable?: boolean; alternates?: PurposePortKind[]};
