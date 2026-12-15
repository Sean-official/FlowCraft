import type {PurposeCapability} from '../workflows/purpose/types';

export type ProjectSummary = {id:string;name:string};
export type Bootstrap = {workspace:string;workspace_key:string;model:string;model_configured:boolean;session_token:string;project_id?:string;projects?:ProjectSummary[];workspace_entry_actions?:boolean;project_creation_available?:boolean;
  planner_configured?:boolean;planner_provider?:'deepseek'|'openai';
  workflow_schema_version?:4|5;purpose_operations?:{tools:Record<string,unknown>;computer:PurposeCapability[];content?:unknown}};
export type WorkspaceEntry = {name:string;path:string;kind:'directory'|'file';size:number|null};
export type WorkspaceView = {root:string;path:string;parent:string|null;entries:WorkspaceEntry[];truncated:boolean;limit:number;next_cursor?:string};
export type WorkspaceEntryAction = {kind:'rename';path:string;name:string}|{kind:'delete';path:string};
export type WorkspaceEntryChange = {path:string;new_path:string|null;recovery_path?:string};

export function workspacePathAfterChange(path:string,change:WorkspaceEntryChange){
  if(path!==change.path&&!path.startsWith(change.path+'/'))return path;
  return change.new_path===null?null:change.new_path+path.slice(change.path.length);
}
export const workspaceDragType='application/x-flowcraft-workspace-file';
