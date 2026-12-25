import type {V3WorkflowSpec} from '../legacy/types';
import type {AgentOptions,PurposeTrace,PurposeWorkflowSpec} from '../purpose/types';
import type {CanvasLayout} from '../types';

export type EditorWorkflow = V3WorkflowSpec | PurposeWorkflowSpec;
export type ContentRequest = {node:string;instruction:string;agent?:AgentOptions;materials:{
  name:string;label:string;kind:string;filename?:string;workspace_path?:string;producer?:{node:string;output:string};mime_types?:string[];
}[]};
export type ContentAuthorization = {model:string;steps:string[];requests?:ContentRequest[];scope?:string;optional?:boolean;configured?:boolean};
export type BrowserCollectionMode = 'public_snapshot'|'public_interactive'|'isolated_fixture';
export type BrowserCollectionAuthorization = {model:string;steps:string[];mode:BrowserCollectionMode;reasoning_effort:string;
  policy?:string;available_modes?:BrowserCollectionMode[];search_steps?:{step:string;query:string}[]};
export type WebModelConsent = {collection:boolean;content:boolean};
export type BrowserSiteGrant = {url:string;scope:{kind:'site'|'origin';value:string;version:string}};
export type Validation = {version:string;schedule:string[];execution_version?:string;purpose_trace?:PurposeTrace;ai_planned?:true;browser_urls?:string[];
  browser_sites?:BrowserSiteGrant[];
  computer_steps?:{task:string;capability:string;name?:string;visual?:boolean}[];content_processing?:ContentAuthorization|null;
  browser_collection?:BrowserCollectionAuthorization|null;web_model_consent?:WebModelConsent};
export type WorkflowFileRef = {path:string;workflow_id:string;revision:string};
export type FrozenWorkflowFile = WorkflowFileRef & {filename:string};
export type ActiveFileRun = {run_id:string;status:string};
export type WorkspaceWorkflow<T extends EditorWorkflow=EditorWorkflow> = FrozenWorkflowFile & {version:string;workflow:T;layout:CanvasLayout;active_run?:ActiveFileRun|null};
export type EditMetrics = {semantic_actions:number;semantic_changes:number;layout_actions:number;viewport_actions:number;active_edit_ms:number;event_count:number};
export type EditingProvenance = {version:string;candidate_version?:string;source:string;suggestion_id?:string;metrics:EditMetrics&{timing_source:string}};
