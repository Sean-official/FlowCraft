import {stable} from '../../shared/stable';
import {isGoalNode} from '../legacy/types';
import type {CanvasLayout,SubflowLayout,WorkflowEdge} from '../types';
import type {PurposeWorkflowSpec} from '../purpose/types';
import type {EditorWorkflow,EditMetrics,WorkflowFileRef,WorkspaceWorkflow} from './types';

export const emptyLayout=():CanvasLayout=>({positions:{},viewport:null});
export function workflowFileRef(file:WorkflowFileRef|null):WorkflowFileRef|null {
  return file&&{path:file.path,workflow_id:file.workflow_id,revision:file.revision};
}

export function retainedPositions(workflow:PurposeWorkflowSpec,positions:CanvasLayout['positions']){
  const ids=new Set(workflow.nodes.map(node=>node.id));
  return Object.fromEntries(Object.entries(positions).filter(([id])=>ids.has(id)));
}

export function retainedSubflows(workflow:PurposeWorkflowSpec,layouts:Record<string,SubflowLayout>){
  const entries:[string,SubflowLayout][]=[];
  for(const node of workflow.nodes){
    if(node.kind!=='purpose'||!node.subflow||!Object.hasOwn(layouts,node.id))continue;
    const layout=layouts[node.id],steps=new Set(node.subflow.nodes.map(step=>step.id));
    const positions=Object.fromEntries(Object.entries(layout.positions).filter(([step])=>steps.has(step)));
    entries.push([node.id,{origin:layout.origin,positions}]);
  }
  return Object.fromEntries(entries);
}

type Snapshot<T extends EditorWorkflow> = {workflow:T;layout:CanvasLayout};
type SaveFields<T extends EditorWorkflow> = Snapshot<T> & {request_id:string;suggestion_id?:string};
type FileWrite<T extends EditorWorkflow> = {sequence:number;endpoint:string;body:SaveFields<T>&(WorkflowFileRef|{directory:string;name:string})};

const different=(before:unknown,after:unknown)=>stable(before)!==stable(after);
const emptyMetrics=():EditMetrics=>({semantic_actions:0,semantic_changes:0,layout_actions:0,viewport_actions:0,active_edit_ms:0,event_count:0});

function changedEntries(before:Record<string,unknown>,after:Record<string,unknown>) {
  return [...new Set([...Object.keys(before),...Object.keys(after)])]
    .filter(key=>different(before[key],after[key])).length;
}

function semanticChanges(before:EditorWorkflow,after:EditorWorkflow) {
  if(before.schema_version!==3&&after.schema_version!==3){
    const asRecord=(nodes:typeof before.nodes)=>Object.fromEntries(nodes.map(node=>[node.id,node]));
    return Number(before.name!==after.name)+changedEntries(asRecord(before.nodes),asRecord(after.nodes))+
      Number(different(before.order,after.order))+Number(different(before.bindings,after.bindings))+
      Number(different(before.deliverables||[],after.deliverables||[]));
  }
  if(before.schema_version!==3||after.schema_version!==3)return 1;
  const oldNodes=new Map(before.nodes.map(node=>[node.id,node]));
  const newNodes=new Map(after.nodes.map(node=>[node.id,node]));
  let count=Number(before.name!==after.name);
  for(const id of new Set([...oldNodes.keys(),...newNodes.keys()])){
    const previous=oldNodes.get(id),next=newNodes.get(id);
    if(!previous||!next||previous.kind!==next.kind){count++;continue;}
    count+=changedEntries(previous.inputs,next.inputs);
    if(isGoalNode(previous)&&isGoalNode(next)){
      count+=Number(previous.goal!==next.goal)+Number(previous.completion!==next.completion);
      count+=changedEntries(previous.outputs,next.outputs)+changedEntries(previous.input_types||{},next.input_types||{});
    }else if(previous.tool!==next.tool)count++;
  }
  const oldIds=[...oldNodes.keys()],newIds=[...newNodes.keys()];
  if(oldIds.length===newIds.length&&oldIds.every(id=>newNodes.has(id))&&different(oldIds,newIds))count++;
  const edgeSet=(edges:WorkflowEdge[])=>Object.fromEntries(edges.map(edge=>[`${edge.source}/${edge.target}`,true]));
  count+=changedEntries(edgeSet(before.edges),edgeSet(after.edges));
  return count+Number(different(before.deliverables||[],after.deliverables||[]));
}

/** Pending file content and browser activity belong to the current editor session. */
export class EditingSession<T extends EditorWorkflow> {
  snapshot:Snapshot<T>;
  savedWorkflow:T;
  sequence=0;
  savedSequence=0;
  started:boolean;
  suggestionId?:string;
  request:FileWrite<T>|null=null;
  failure:unknown=null;
  private group:{key:string;before:Snapshot<T>}|null=null;
  private counts=emptyMetrics();
  private lastActivity:number|null=null;

  constructor(workflow:T,layout:CanvasLayout,public file:WorkspaceWorkflow<T>|null=null){
    this.snapshot={workflow,layout};
    this.savedWorkflow=workflow;
    this.started=!!file;
  }

  get dirty(){return this.started&&(!this.file||this.sequence!==this.savedSequence);}

  get hasBusinessEdits(){
    return different(this.savedWorkflow,this.snapshot.workflow)||
      !!this.request&&different(this.savedWorkflow,this.request.body.workflow);
  }

  activity(eligible=true,now=performance.now()){
    if(eligible&&this.lastActivity!==null){
      const delta=now-this.lastActivity;
      if(delta>=0&&delta<=30000)this.counts.active_edit_ms+=delta;
    }
    this.lastActivity=eligible?now:null;
  }

  private measure(before:Snapshot<T>,after:Snapshot<T>){
    const changes=different(before.workflow,after.workflow)?semanticChanges(before.workflow,after.workflow):0;
    const moved=Object.keys(before.layout.positions).some(id=>after.layout.positions[id]&&
      different(before.layout.positions[id],after.layout.positions[id]))||
      (!changes&&different(before.layout.subflows??{},after.layout.subflows??{}));
    const viewport=different(before.layout.viewport,after.layout.viewport);
    this.counts.semantic_actions+=Number(changes>0);
    this.counts.semantic_changes+=changes;
    this.counts.layout_actions+=Number(moved);
    this.counts.viewport_actions+=Number(viewport);
    this.counts.event_count+=Number(!!changes||moved||viewport);
  }

  finishGroup(){
    if(this.group)this.measure(this.group.before,this.snapshot);
    this.group=null;
  }

  metrics():EditMetrics {
    this.finishGroup();
    return {...this.counts,active_edit_ms:Math.floor(this.counts.active_edit_ms)};
  }

  capture(workflow:T,layout:CanvasLayout,group?:string,suggestionId?:string){
    const before=this.snapshot,after={workflow,layout};
    const graphChanged=different(before.workflow,workflow)||different(before.layout.positions,layout.positions)||
      different(before.layout.subflows??{},layout.subflows??{});
    if(!graphChanged){
      // Keep the camera in the session without scheduling a file write or closing an edit group.
      if(different(before.layout.viewport,layout.viewport)){
        this.measure(before,after);
        this.snapshot=after;
        if(this.group)this.group.before={...this.group.before,layout:{...this.group.before.layout,viewport:layout.viewport}};
      }
      return false;
    }
    if(!group||this.group?.key!==group)this.finishGroup();
    if(suggestionId)this.suggestionId=suggestionId;
    else if(group)this.group??={key:group,before};
    else this.measure(before,after);
    this.snapshot=after;
    this.started ||= workflow.nodes.length>0;
    this.sequence++;
    return true;
  }

  nextWrite(directory:string):FileWrite<T> {
    if(this.request)return this.request;
    const reference=workflowFileRef(this.file);
    const snapshot=structuredClone(this.snapshot);
    if(this.file)snapshot.layout.viewport=this.file.layout.viewport;
    const body={...snapshot,request_id:crypto.randomUUID(),suggestion_id:this.suggestionId};
    this.request={sequence:this.sequence,endpoint:reference?'workspace/workflows/update':'workspace/workflows/create',
      body:{...body,...(reference||{directory,name:'新建工作流'})}};
    return this.request;
  }

  accept(file:WorkspaceWorkflow<T>,sequence:number,workflow:T,suggestionId?:string){
    this.file=file;
    this.savedWorkflow=workflow;
    this.started=true;
    this.savedSequence=sequence;
    this.request=null;
    this.failure=null;
    if(suggestionId===this.suggestionId)this.suggestionId=undefined;
  }
}
