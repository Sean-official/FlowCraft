import type {Edge,Node,XYPosition} from '@xyflow/react';
import {stable} from '../../shared/stable';
import {CONTENT_TYPES} from '../content';
import {isGoalNode,workflowNodeTitle} from './types';
import {TOOLS} from '../tools';
import type {AuthoringScope,GoalNodeSpec,GoalOutputRef,GoalOutputSpec,NodeSpec,V3WorkflowSpec} from './types';
import type {CanvasLayout,WorkflowEdge} from '../types';
import type {ContentKind} from '../content';
import type {ToolName} from '../tools';
import type {WorkflowFileRef} from '../editor/types';
import type {Failure} from '../../shared/failures';
import {outputContent,outputsFor} from './outputs';

type FieldChange = {label:string;before:string;after:string};
type NodeChange = {kind:'added'|'removed'}|{kind:'changed';fields:FieldChange[]};
export type FlowNode = Node<{spec:NodeSpec;state?:string;failure?:Failure;change?:NodeChange},'task'>;
export type FlowEdge = Edge<{change?:'added'|'removed';problem?:string}>;
export type AuthoringReply = {spec:V3WorkflowSpec;base_version:string;workflow_file:WorkflowFileRef|null;suggestion_id:string};
export type Suggestion = {
  spec:V3WorkflowSpec;
  base:V3WorkflowSpec;
  baseVersion:string;
  file:WorkflowFileRef|null;
  id:string;
  scope:AuthoringScope;
  canvasVersion:number;
};

export const workflowScope:AuthoringScope={kind:'workflow'};
export const edgeKey=(edge:WorkflowEdge)=>`${edge.source}-${edge.target}`;
export const canvasEdge=(edge:WorkflowEdge):FlowEdge=>({...edge,id:`e-${edgeKey(edge)}`,type:'smoothstep'});
export const canvasNode=(spec:NodeSpec,position:XYPosition):FlowNode=>({id:spec.id,type:'task',position,data:{spec}});
export const initialPosition=(i:number)=>({x:24+(i%3)*285,y:24+Math.floor(i/3)*240});
export function scopeLabel(scope:AuthoringScope,workflow:V3WorkflowSpec) {
  function title(id:string) {
    const node=workflow.nodes.find(n=>n.id===id);
    const name=node?workflowNodeTitle(node):id;
    return name.length>32?name.slice(0,32)+'…':name;
  }
  switch(scope.kind) {
    case 'workflow':return '整份工作流';
    case 'node':return title(scope.node);
    case 'edge':return `${title(scope.source)} → ${title(scope.target)}`;
    case 'append':return `${title(scope.source)} 之后`;
  }
}

export function scopeExists(scope:AuthoringScope,spec:V3WorkflowSpec) {
  switch(scope.kind) {
    case 'workflow':return true;
    case 'node':return spec.nodes.some(node=>node.id===scope.node);
    case 'edge':return spec.edges.some(edge=>edge.source===scope.source&&edge.target===scope.target);
    case 'append':return spec.nodes.some(node=>node.id===scope.source)&&!spec.edges.some(edge=>edge.source===scope.source);
  }
}

const fixedSource:Partial<Record<ToolName,ContentKind>>={
  'excel.summarize':'table','excel.orders_summary':'table','excel.export_csv':'table','word.report':'table',
  'text.index':'json','text.summarize':'text','app.save_text':'text',
};

export function referenceProblem(workflow:V3WorkflowSpec,target:NodeSpec,input:string,ref:GoalOutputRef){
  if(ref.run_id)return '';
  const producer=workflow.nodes.find(node=>node.id===ref.node);
  const actual=producer&&outputContent(producer,ref.output);
  if(!actual)return `${input} 的输出来源已不可用`;
  if(isGoalNode(target)){
    const expected=target.input_types?.[input];
    if(expected&&actual!==expected)return `${input} 需要${CONTENT_TYPES[expected]}，来源是${CONTENT_TYPES[actual]}`;
    if(ref.columns?.length&&(actual!=='table'||ref.output.includes('.')))return `${input} 的选列需要表格输出`;
  }else if(producer){
    const type=TOOLS[target.tool].fields[input]?.type;
    if((type==='path'||type==='sha256')&&!outputsFor(producer,type).some(value=>value.output===ref.output)){
      return `${input} 需要${type==='path'?'文件路径':'内容指纹'}来源`;
    }
    const expected=input==='source'&&fixedSource[target.tool];
    const content=isGoalNode(producer)?producer.outputs[ref.output.split('.')[0]]?.kind:actual;
    if(expected&&content&&content!=='file'&&content!==expected)return `${input} 需要${CONTENT_TYPES[expected]}，来源是${CONTENT_TYPES[content]}`;
  }
  return '';
}

export function edgeProblems(workflow:V3WorkflowSpec){
  const problems=new Map<string,Set<string>>();
  for(const node of workflow.nodes){
    for(const [input,ref] of Object.entries(node.inputs)){
      if(typeof ref==='string'||ref.run_id)continue;
      const message=referenceProblem(workflow,node,input,ref);
      if(!message)continue;
      const descendants=downstreamOf(ref.node,workflow.edges);
      for(const edge of workflow.edges){
        if(edge.target!==node.id||(edge.source!==ref.node&&!descendants.has(edge.source)))continue;
        const key=edgeKey(edge);
        if(!problems.has(key))problems.set(key,new Set());
        problems.get(key)!.add(message);
      }
    }
  }
  return new Map([...problems].map(([key,messages])=>[key,[...messages].join('；')]));
}

export function downstreamOf(id:string,edges:WorkflowEdge[]) {
  const descendants=new Set<string>();
  const pending=[id];
  while(pending.length) {
    const source=pending.pop();
    for(const edge of edges) {
      if(edge.source===source&&!descendants.has(edge.target)) {
        descendants.add(edge.target);
        pending.push(edge.target);
      }
    }
  }
  return descendants;
}

function unoccupied(point:XYPosition,positions:Record<string,XYPosition>) {
  let y=point.y;
  while(Object.values(positions).some(position=>Math.abs(position.x-point.x)<263&&Math.abs(position.y-y)<168))y+=195;
  return {x:point.x,y};
}

export function suggestionPositions(spec:V3WorkflowSpec,layout:CanvasLayout,scope:AuthoringScope) {
  const positions:Record<string,XYPosition>=Object.assign(Object.create(null),layout.positions);
  const source=scope.kind==='append'||scope.kind==='edge'?positions[scope.source]:null;
  const target=scope.kind==='edge'?positions[scope.target]:null;
  let count=0;
  spec.nodes.forEach((node,index)=>{
    if(positions[node.id])return;
    const parent=spec.edges.find(edge=>edge.target===node.id&&positions[edge.source]);
    const from=parent?positions[parent.source]:null;
    const point=source&&target?{x:Math.round((source.x+target.x)/2),y:Math.max(source.y,target.y)+195+count*195}:
      scope.kind==='append'&&source?{x:source.x+302*(count+1),y:source.y}:
      from?{x:from.x+302,y:from.y}:initialPosition(index);
    positions[node.id]=unoccupied(point,positions);
    count++;
  });
  return positions;
}

function describeValue(value:unknown) {
  if(value===undefined||value==='')return '—';
  if(typeof value==='string')return value;
  if(value&&typeof value==='object'&&'node' in value&&'output' in value){
    const ref=value as GoalOutputRef;
    return [ref.run_id?.slice(0,8),`${ref.node} → ${ref.output}`,ref.columns?.join('、')].filter(Boolean).join(' · ');
  }
  if(value&&typeof value==='object'&&'kind' in value){
    const output=value as GoalOutputSpec;
    return [CONTENT_TYPES[output.kind],output.format,output.publish_path].filter(Boolean).join(' · ');
  }
  return String(value);
}

function changedFields(before:NodeSpec,after:NodeSpec):FieldChange[] {
  const fields:FieldChange[]=[];
  const compare=(label:string,prior:unknown,next:unknown)=>{
    if(stable(prior)!==stable(next))fields.push({label,before:describeValue(prior),after:describeValue(next)});
  };
  if(isGoalNode(before)&&isGoalNode(after)){
    compare('目标',before.goal,after.goal);
    compare('完成条件',before.completion,after.completion);
    new Set([...Object.keys(before.outputs),...Object.keys(after.outputs)]).forEach(name=>compare(`输出 ${name}`,before.outputs[name],after.outputs[name]));
  }else{
    compare('节点',isGoalNode(before)?'目标节点':TOOLS[before.tool].title,isGoalNode(after)?'目标节点':TOOLS[after.tool].title);
    if(isGoalNode(before))compare('目标',before.goal,undefined);
    if(isGoalNode(after))compare('目标',undefined,after.goal);
  }
  new Set([...Object.keys(before.inputs),...Object.keys(after.inputs)]).forEach(name=>{
    compare(isGoalNode(after)?`输入 ${name}`:TOOLS[after.tool].fields[name]?.label||name,before.inputs[name],after.inputs[name]);
    if(isGoalNode(before)&&isGoalNode(after))compare(`输入 ${name} 的类型`,before.input_types?.[name],after.input_types?.[name]);
  });
  return fields;
}

export function suggestionGraph(suggestion:Suggestion,nodes:FlowNode[],edges:FlowEdge[]) {
  const {spec,scope}=suggestion;
  const previous=new Map(nodes.map(node=>[node.id,node]));
  const next=new Map(spec.nodes.map(node=>[node.id,node]));
  const positions=suggestionPositions(spec,{positions:Object.fromEntries(nodes.map(node=>[node.id,node.position])),viewport:null},scope);
  const previewNodes:FlowNode[]=spec.nodes.map(node=>{
    const old=previous.get(node.id);
    if(!old)return {...canvasNode(node,positions[node.id]),data:{spec:node,change:{kind:'added'}}};
    if(stable(old.data.spec)===stable(node))return old;
    return {...old,data:{spec:node,change:{kind:'changed',fields:changedFields(old.data.spec,node)}}};
  });
  for(const node of nodes){
    if(!next.has(node.id))previewNodes.push({...node,data:{...node.data,change:{kind:'removed'}}});
  }
  const oldEdges=new Map(edges.map(edge=>[edgeKey(edge),edge]));
  const newEdges=new Set(spec.edges.map(edgeKey));
  const previewEdges:FlowEdge[]=spec.edges.map(edge=>oldEdges.get(edgeKey(edge))||{...canvasEdge(edge),data:{change:'added'}});
  for(const edge of edges) {
    if(!newEdges.has(edgeKey(edge)))previewEdges.push({...edge,data:{change:'removed'}});
  }
  return {nodes:previewNodes,edges:previewEdges};
}

export function emptyGoal(id:string,inputs:GoalNodeSpec['inputs']={}):GoalNodeSpec {
  return {id,kind:'goal',goal:'',completion:'',inputs,outputs:{result:{kind:'text'}}};
}
