import type {ContentKind} from '../content';
import type {OutputRef,WorkflowDeliverable,WorkflowEdge} from '../types';
import {TOOLS} from '../tools';
import type {ToolName} from '../tools';

export type GoalOutputRef = OutputRef & {columns?:string[];run_id?:string};
export type InputValue = string | GoalOutputRef;
export type ToolNodeSpec = {id: string; tool: ToolName; inputs: Record<string, InputValue>; kind?:never};
export type GoalOutputSpec = {kind:ContentKind;format?:string;publish_path?:string};
export type GoalNodeSpec = {id:string;kind:'goal';goal:string;inputs:Record<string,InputValue>;input_types?:Record<string,ContentKind>;outputs:Record<string,GoalOutputSpec>;completion:string;tool?:never};
export type NodeSpec = ToolNodeSpec | GoalNodeSpec;
export type V3WorkflowSpec = {schema_version: 3; name: string; nodes: NodeSpec[]; edges: WorkflowEdge[];deliverables?:WorkflowDeliverable[]};
export function isGoalNode(node:NodeSpec):node is GoalNodeSpec {return node.kind==='goal';}
export function workflowNodeTitle(node:NodeSpec) {return isGoalNode(node)?node.goal.trim()||'目标节点':TOOLS[node.tool].title;}
export type AuthoringScope = {kind:'workflow'} | {kind:'node';node:string} | {kind:'edge';source:string;target:string} | {kind:'append';source:string};
export type GoalAuthorization = {model:boolean;workspace:string[];browser:boolean};
export type Source = {kind:string;locator:string;title?:string|null;anchor?:string|null};
export type OutputEvidence = {sources:string[];limitations:string[];verification:string};
export type GoalEvidence = {
  observations:{id:number;operation:string;environment:string;backend?:string;status:string;route_reason?:string}[];
  sources:Record<string,Source>;
  outputs:Record<string,OutputEvidence>;
};

export const emptyV3Workflow=():V3WorkflowSpec=>({schema_version:3,name:'未命名工作流',nodes:[],edges:[]});
