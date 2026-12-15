import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {addEdge,applyNodeChanges,applyEdgeChanges,useEdgesState,useNodesState} from '@xyflow/react';
import type {Connection,NodeChange,EdgeChange,OnDelete,Viewport,XYPosition} from '@xyflow/react';
import {ApiError,api,setSessionToken} from '../../shared/api';
import {emptyLayout,retainedPositions,retainedSubflows,workflowFileRef} from './editing';
import {stable} from '../../shared/stable';
import {hasLayoutSaveConflict,readWorkspaceWorkflow,useWorkflowFile} from './useWorkflowFile';
import {CanvasHistory} from './canvasHistory';
import type {CanvasSnapshot} from './canvasHistory';
import {emptyV3Workflow,isGoalNode} from '../legacy/types';
import {nodeArtifact} from '../../runs/types';
import {TOOLS} from '../tools';
import {workspacePathAfterChange} from '../../workspace/types';
import {errorFailure} from '../../shared/failures';
import {displayNodeStatus,modelRunFailure,requiresResultReview,runFailure as describeRunFailure} from '../../runs/failures';
import type {ActiveFileRun,EditorWorkflow,Validation,WorkflowFileRef,WorkspaceWorkflow} from './types';
import type {AuthoringScope,GoalNodeSpec,InputValue,NodeSpec,V3WorkflowSpec} from '../legacy/types';
import type {Bootstrap,WorkspaceEntryAction,WorkspaceEntryChange} from '../../workspace/types';
import type {CanvasLayout,OutputRef,SubflowLayout,WorkflowDeliverable} from '../types';
import type {ContentKind} from '../content';
import type {Failure} from '../../shared/failures';
import type {Run,RunAuthorization,RunCheckpoint,RunSummary} from '../../runs/types';
import type {ToolName} from '../tools';
import {emptyPurposeWorkflow} from '../purpose/graph';
import {installPurposeCatalog} from '../purpose/operationCatalog';
import type {PurposePlanningIssue, PurposeWorkflowSpec} from '../purpose/types';
import {canvasEdge,canvasNode,downstreamOf,emptyGoal,initialPosition,referenceProblem,scopeExists,suggestionPositions,workflowScope} from '../legacy/authoring';
import type {AuthoringReply,FlowEdge,FlowNode,Suggestion} from '../legacy/authoring';
import {outputsFor} from '../legacy/outputs';
import {nextName} from '../names';
const liveStates=new Set(['QUEUED','RUNNING','PAUSING','CANCELLING']);
const editLockStates=new Set([...liveStates,'PAUSED','WAITING_APPROVAL','INTERRUPTED']);
type EditorOperation='document'|'validate'|'run'|'continue'|'pause';
type GoalSeed={goal?:string;completion?:string;kind?:ContentKind};
const staleSuggestion='工作流已改变，请按当前画布重新生成建议。';
export const PURPOSE_SUGGESTION_STALE='WORKFLOW_SUGGESTION_STALE';
const runWorkflowId=(run:Run|RunSummary)=>run.workflow_file?.workflow_id||run.workflow_id;
export type PurposeSuggestion={workflow:PurposeWorkflowSpec|null;workflow_file:WorkflowFileRef|null;suggestion_id:string|null;
  node_id:string|null;issue:PurposePlanningIssue|null;version:string|null;
  alternative?:{workflow:PurposeWorkflowSpec;suggestion_id:string;steps:string[]};includesOptionalSteps?:boolean};

function stalePurposeSuggestion(){
  return new ApiError({code:PURPOSE_SUGGESTION_STALE,title:'建议已过期',message:'生成建议后，工作流内容已修改',
    next_step:'核对当前工作流内容后，重新生成建议。'},409);
}

function sameWorkflowFile(left:WorkflowFileRef|null,right:WorkflowFileRef|null){
  return left?.workflow_id===right?.workflow_id;
}

function graphNodes(workflow:V3WorkflowSpec,layout:CanvasLayout){
  return workflow.nodes.map((node,index)=>{
    const point=layout.positions[node.id];
    const safe=point&&Number.isFinite(point.x)&&Number.isFinite(point.y)&&Math.abs(point.x)<=100000&&Math.abs(point.y)<=100000;
    return canvasNode(node,safe?point:initialPosition(index));
  });
}

type PurposeCanvasEdit = Partial<Pick<CanvasLayout,'positions'|'subflows'>>&{
  group?:string;
};

function beforePurposeAdoption(workflow:PurposeWorkflowSpec,local:CanvasLayout,saved:CanvasSnapshot<PurposeWorkflowSpec>,
  parent:string|null,preview?:SubflowLayout):CanvasSnapshot<PurposeWorkflowSpec>{
  const savedIds=new Set(saved.workflow.nodes.map(node=>node.id));
  const removedPositions=Object.entries(local.positions).filter(([id])=>!savedIds.has(id));
  const positions={...Object.fromEntries(removedPositions),...retainedPositions(workflow,saved.positions)};
  const subflows:Record<string,SubflowLayout>={};
  const original=retainedSubflows(workflow,local.subflows??{});
  const current=retainedSubflows(workflow,saved.subflows??{});
  for(const [id,layout] of Object.entries({...original,...current})){
    const next=saved.workflow.nodes.find(node=>node.id===id);
    const remaining=next?.kind==='purpose'&&next.subflow?.nodes;
    const merged=current[id];
    if(!remaining){subflows[id]=layout;continue;}
    if(!merged)continue;
    const moved=id===parent?preview?.positions??{}:{};
    const existing=new Set(remaining.map(step=>step.id));
    const undone=Object.entries(original[id]?.positions??{}).filter(([step])=>!existing.has(step)||Object.hasOwn(moved,step));
    const retained=Object.entries(merged.positions).filter(([step])=>!Object.hasOwn(moved,step));
    subflows[id]={origin:merged.origin,positions:Object.fromEntries([...retained,...undone])};
  }
  return {workflow,positions,subflows};
}

export function useWorkflowEditor(){
  const [boot,setBoot]=useState<Bootstrap|null>(null),[name,setName]=useState(emptyV3Workflow().name);
  const [nodes,setNodes]=useNodesState<FlowNode>([]),[edges,setEdges]=useEdgesState<FlowEdge>([]);
  const [deliverables,setDeliverables]=useState<WorkflowDeliverable[]>([]);
  const edits=useRef(new CanvasHistory());
  const purposeEdits=useRef(new CanvasHistory<PurposeWorkflowSpec>());
  const [purposeGraph,setPurposeGraph]=useState<PurposeWorkflowSpec|null>(null);
  const purposeRef=useRef<PurposeWorkflowSpec|null>(null);
  const purposePositions=useRef<CanvasLayout['positions']>({});
  const purposeSubflows=useRef<Record<string,SubflowLayout>>({});
  const [selected,setSelected]=useState<string|null>(null);
  const [validation,setValidation]=useState<Validation|null>(null);
  const [validationProblem,setValidationProblem]=useState<{canvas:number;failure:Failure;deliverable?:string}|null>(null);
  const [history,setHistory]=useState<RunSummary[]>([]);
  const [runs,setRuns]=useState<Record<string,Run>>({});
  const [selectedRunId,setSelectedRunId]=useState<string|null>(null);
  const [reviewRunId,setReviewRunId]=useState<string|null>(null);
  const [loading,setLoading]=useState(true);
  const [operation,setOperation]=useState<EditorOperation|null>(null);
  const operationRef=useRef<EditorOperation|null>(null);
  const [error,setErrorText]=useState(''),[issue,setIssue]=useState<Failure|null>(null),[notice,setNotice]=useState('');
  const setError=useCallback((value:unknown)=>{if(!value){setErrorText('');setIssue(null);return;}const failure=errorFailure(value);setErrorText(failure.message);setIssue(failure);},[]);
  const [fitKey,setFitKey]=useState(0);
  const [cancelPending,setCancelPending]=useState(false);
  const cancelPendingRef=useRef(false);
  const fileInput=useRef<HTMLInputElement>(null);
  const historyRequest=useRef(0),runSelection=useRef(0);
  const runReads=useRef(new Map<string,{issued:number;applied:number;preview?:{cursor:string;frame:NonNullable<Run['desktop_preview']>}}>());
  const lifetime=useRef<AbortSignal|null>(null);
  const polls=useRef(new Map<string,Promise<void>>());
  const createRequest=useRef<{key:string;requestId:string}|null>(null);
  const runRequest=useRef<{key:string;body:Record<string,unknown>}|null>(null);
  const pauseRequest=useRef<{key:string;requestId:string}|null>(null);
  const modelResumeRequest=useRef<{key:string;requestId:string}|null>(null);
  const planResumeRequest=useRef<{key:string;requestId:string}|null>(null);
  const [modelContinuation,setModelContinuation]=useState<{runId:string;failure?:Failure}|null>(null);
  const stateRef=useRef({name,nodes,edges,deliverables});stateRef.current={name,nodes,edges,deliverables};
  const canvasVersion=useRef(0);
  const viewportRef=useRef<Viewport|null>(null),viewportGesture=useRef<Viewport|null>(null);
  const documentBusy=loading||operation==='document',checking=operation==='validate';
  const running=operation==='run'||operation==='continue';
  const busy=!!operation||loading;
  const files=useWorkflowFile<EditorWorkflow>(!!boot&&!busy,emptyV3Workflow());
  const workflowId=files.saved?.workflow_id,workspaceFile=files.saved?.path||'';
  const fileHistory=workflowId?history.filter(item=>runWorkflowId(item)===workflowId):[];
  const savedLock=files.saved?.active_run;
  const savedLockReport=savedLock&&runs[savedLock.run_id];
  const activeFileRun:ActiveFileRun|null=(savedLock&&(!savedLockReport||editLockStates.has(savedLockReport.status))
    ?{run_id:savedLock.run_id,status:savedLockReport?.status||savedLock.status}
    :fileHistory.find(item=>editLockStates.has(item.status)))||null;
  const currentRunId=activeFileRun?.run_id||fileHistory[0]?.run_id;
  const currentRun=currentRunId?runs[currentRunId]||null:null;
  const viewingHistory=selectedRunId!==null;
  const run=selectedRunId?runs[selectedRunId]||null:currentRun;
  const modelContinuationKind=run?.checkpoint_id&&!run.format_retired
    ?run.status==='NEEDS_REVIEW'&&run.can_retry_unknown_model===true&&run.runtime?.model_calls?'unknown'
      :run.status==='FAILED'&&run.can_continue_model===true&&run.model_failure?.kind==='not_sent'?'unsent':undefined
    :undefined;
  const readOnly=loading||!!activeFileRun||viewingHistory||purposeGraph?.schema_version===4;
  const editingLocked=!!operation||readOnly;
  const lockedRef=useRef(readOnly);lockedRef.current=readOnly;
  const begin=(next:EditorOperation)=>{
    if(operationRef.current)throw new Error('请等待当前操作完成。');
    operationRef.current=next;setOperation(next);
    return ()=>{operationRef.current=null;setOperation(null);};
  };
  const editorSpec=():V3WorkflowSpec=>({schema_version:3,name:stateRef.current.name,
    nodes:stateRef.current.nodes.map(n=>n.data.spec),
    edges:stateRef.current.edges.map(e=>({source:e.source,target:e.target})),
    ...(stateRef.current.deliverables.length?{deliverables:stateRef.current.deliverables}:{})});
  const editableWorkflow=():EditorWorkflow=>purposeRef.current||editorSpec();
  const editorPositions=():CanvasLayout['positions']=>purposeRef.current?purposePositions.current:
    Object.fromEntries(stateRef.current.nodes.map(n=>[n.id,n.position]));
  const editorLayout=():CanvasLayout=>({positions:editorPositions(),viewport:viewportRef.current,
    ...(purposeRef.current&&Object.keys(purposeSubflows.current).length?{subflows:purposeSubflows.current}:{})});
  const editorSnapshot=():CanvasSnapshot=>({workflow:editorSpec(),positions:editorPositions()});
  const spec=useMemo<V3WorkflowSpec>(()=>editorSpec(),[name,nodes,edges,deliverables]);
  const captureEdits=(group?:string,suggestionId?:string)=>files.capture(editableWorkflow(),editorLayout(),group,suggestionId);
  const flushEdits=()=>{captureEdits();edits.current.finishGroup();purposeEdits.current.finishGroup();files.session.current.finishGroup();};
  const purposeSnapshot=(workflow:PurposeWorkflowSpec):CanvasSnapshot<PurposeWorkflowSpec>=>({
    workflow,positions:purposePositions.current,subflows:purposeSubflows.current});
  const assignPurpose=({workflow,positions,subflows}:CanvasSnapshot<PurposeWorkflowSpec>)=>{
    purposeRef.current=workflow;purposePositions.current=positions;purposeSubflows.current=subflows??{};setPurposeGraph(workflow);
    stateRef.current.name=workflow.name;setName(workflow.name);
    setSelected(previous=>workflow.nodes.some(node=>node.id===previous)?previous:null);
  };
  const commitPurpose=(workflow:PurposeWorkflowSpec,{
    positions=purposePositions.current,subflows=purposeSubflows.current,group,
  }:PurposeCanvasEdit={})=>{
    const current=purposeRef.current;
    if(!current||lockedRef.current||operationRef.current)return false;
    const before=purposeSnapshot(current);
    const next={workflow,positions:retainedPositions(workflow,positions),subflows:retainedSubflows(workflow,subflows)};
    if(!purposeEdits.current.record(before,next,group))return false;
    if(stable(current)!==stable(workflow)){setValidation(null);setError('');setNotice('');}
    assignPurpose(next);
    files.session.current.activity();
    captureEdits(group);
    return true;
  };
  const changePurpose=(workflow:PurposeWorkflowSpec|((current:PurposeWorkflowSpec)=>PurposeWorkflowSpec),group?:string)=>{
    const current=purposeRef.current;
    return !!current&&commitPurpose(typeof workflow==='function'?workflow(current):workflow,{group});
  };
  const movePurposeNodes=(positions:CanvasLayout['positions'])=>{
    if(purposeRef.current)commitPurpose(purposeRef.current,{positions});
  };
  const movePurposeSubflow=(parentId:string,next:SubflowLayout)=>{
    const current=purposeRef.current;
    if(current)commitPurpose(current,{subflows:{...purposeSubflows.current,[parentId]:next}});
  };
  const movePurposeViewport=(view:Viewport)=>{
    if(lockedRef.current||operationRef.current||!purposeRef.current||stable(viewportRef.current)===stable(view))return;
    viewportRef.current=view;captureEdits();
  };
  const editCanvas=(apply:()=>void,group?:string,suggestionId?:string)=>{
    if(!group)flushEdits();
    const before=editorSnapshot();
    apply();
    const after=editorSnapshot();
    if(!edits.current.record(before,after,group))return;
    if(stable(before.workflow)!==stable(after.workflow)){setValidation(null);setError('');}
    if(group!=='node-position')captureEdits(group,suggestionId);
  };
  const assignDeliverables=(next:WorkflowDeliverable[])=>{
    stateRef.current.deliverables=next;setDeliverables(next);
  };
  const changeDeliverables=(update:(current:WorkflowDeliverable[])=>WorkflowDeliverable[])=>{
    if(lockedRef.current||operationRef.current)return;
    setNotice('');files.session.current.activity();
    editCanvas(()=>assignDeliverables(update(stateRef.current.deliverables)));
  };
  const refreshHistory=useCallback(async()=>{
    const request=++historyRequest.current,signal=lifetime.current||undefined;
    try{
      const entries=await api<RunSummary[]>('runs',undefined,signal);
      if(request===historyRequest.current&&!signal?.aborted)setHistory(entries);
      return entries;
    }
    catch{return [];}
  },[]);
  const columnsFor=(source:OutputRef)=>{
    const observed=currentRun?.workflow?.nodes.find(node=>node.id===source.node);
    const output=currentRun?.outputs[source.node]?.[source.output];
    const node=stateRef.current.nodes.find(item=>item.id===source.node)?.data.spec;
    if(!observed||!node||!nodeArtifact(output))return [];
    const savedNode=files.session.current.savedWorkflow.nodes.find(item=>item.id===source.node);
    const canonicalNode=files.saved?.workflow.nodes.find(item=>item.id===source.node);
    const sameNode=stable(observed)===stable(node)||stable(observed)===stable(canonicalNode)&&stable(node)===stable(savedNode);
    return sameNode?output.preview?.columns||[]:[];
  };

  const returnToFile=()=>{
    runSelection.current++;
    setSelectedRunId(null);setReviewRunId(null);
  };
  const installCanvas=(workflow:EditorWorkflow,layout:CanvasLayout,file:WorkspaceWorkflow<EditorWorkflow>|null)=>{
    const current=workflow.schema_version!==3?workflow:null;
    purposeRef.current=current;setPurposeGraph(current);purposePositions.current=current?layout.positions:{};
    purposeSubflows.current=current?retainedSubflows(current,layout.subflows??{}):{};
    const ns=workflow.schema_version===3?graphNodes(workflow,layout):[];
    const es=workflow.schema_version===3?workflow.edges.map(canvasEdge):[];
    canvasVersion.current++;
    edits.current=new CanvasHistory();
    purposeEdits.current=new CanvasHistory();
    const declarations=workflow.schema_version===3?workflow.deliverables||[]:[];
    stateRef.current={name:workflow.name,nodes:ns,edges:es,deliverables:declarations};viewportRef.current=layout.viewport;
    setDeliverables(declarations);
    setName(workflow.name);setNodes(ns);setEdges(es);setSelected(workflow.nodes[0]?.id||null);setFitKey(k=>k+1);
    setValidation(null);
    returnToFile();
    files.install(workflow,editorLayout(),file);
  };

  const readRun=useCallback(async(id:string,signal=lifetime.current||undefined)=>{
    const reads=runReads.current.get(id)||{issued:0,applied:0};
    runReads.current.set(id,reads);
    const sequence=++reads.issued;
    const previousPreview=reads.preview;
    const result=await api<Run & {preview_cursor?:string;preview_unchanged?:boolean}>(
      'runs/'+encodeURIComponent(id),undefined,signal,{'X-FlowCraft-Preview-Cursor':previousPreview?.cursor??'initial'});
    if(result.preview_unchanged)result.desktop_preview=previousPreview?.cursor===result.preview_cursor?previousPreview?.frame:null;
    if(!signal?.aborted&&sequence>reads.applied){
      reads.applied=sequence;
      reads.preview=result.preview_cursor&&result.desktop_preview?{cursor:result.preview_cursor,frame:result.desktop_preview}:undefined;
      setRuns(previous=>{
        const status=previous[id]?.status==='CANCELLING'&&['QUEUED','RUNNING','PAUSING'].includes(result.status)?'CANCELLING':result.status;
        return {...previous,[id]:{...result,status}};
      });
      const modelKind=modelRunFailure(result)?.kind;
      setHistory(previous=>previous.map(item=>item.run_id===id?{...item,status:result.status,model_failure_kind:modelKind}:item));
    }
    return result;
  },[]);

  const watchRun=useCallback((id:string)=>{
    const existing=polls.current.get(id);
    if(existing)return existing;
    const signal=lifetime.current;
    const polling=(async()=>{
      for(let index=0;index<9100&&!signal?.aborted;index++){
        await new Promise(resolve=>window.setTimeout(resolve,400));
        if(signal?.aborted)return;
        if(!liveStates.has((await readRun(id,signal||undefined)).status)){
          void refreshHistory();return;
        }
      }
      if(!signal?.aborted)throw new Error('等待结果超时，已保留执行记录。');
    })().catch(error=>{if(!signal?.aborted)setError(error);}).finally(()=>{
      if(polls.current.get(id)===polling)polls.current.delete(id);
    });
    polls.current.set(id,polling);
    return polling;
  },[readRun,refreshHistory,setError]);

  const reloadRun=useCallback(async(id:string)=>{
    const result=await readRun(id);
    if(liveStates.has(result.status))void watchRun(id);
    else void refreshHistory();
    return result;
  },[readRun,watchRun,refreshHistory]);

  useEffect(()=>{
    const controller=new AbortController();
    lifetime.current=controller.signal;
    void (async()=>{
      try{
        const data=await api<Bootstrap>('bootstrap',undefined,controller.signal);
        if(controller.signal.aborted)return;
        installPurposeCatalog(data.purpose_operations?.tools);
        setSessionToken(data.session_token);setBoot(data);
        if(data.workflow_schema_version===5)installCanvas(emptyPurposeWorkflow(),emptyLayout(),null);
        void refreshHistory();
        const requestedRun=new URLSearchParams(window.location.search).get('run');
        if(requestedRun&&/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(requestedRun)){
          const result=await readRun(requestedRun,controller.signal);
          if(controller.signal.aborted)return;
          setSelectedRunId(result.run_id);
          if(liveStates.has(result.status))void watchRun(result.run_id);
        }
      }catch(error){if(!controller.signal.aborted)setError(error);}
      finally{if(!controller.signal.aborted)setLoading(false);}
    })();
    return()=>{controller.abort();polls.current.clear();};
  },[readRun,refreshHistory,setError,watchRun]);

  useEffect(()=>{
    if(!boot||!currentRunId)return;
    let current=true;
    void readRun(currentRunId).then(result=>{
      if(current&&liveStates.has(result.status))void watchRun(result.run_id);
    }).catch(error=>{if(current&&!lifetime.current?.aborted)setError(error);});
    return()=>{current=false;};
  },[boot,currentRunId,readRun,watchRun,setError]);

  const pendingDigest=run?.status==='WAITING_APPROVAL'?run.pending_approval?.digest:undefined;
  const inspectedRunId=run?.run_id;
  useEffect(()=>{setReviewRunId(pendingDigest&&inspectedRunId?inspectedRunId:null);},[pendingDigest,inspectedRunId]);
  useEffect(()=>{if(editingLocked)files.session.current.activity(false);},[editingLocked,files.session]);

  const persistBeforeSwitch=async()=>{flushEdits();return files.persist();};
  const flushWorkspace=async()=>{
    if(operationRef.current)return false;
    const finish=begin('document');
    try{await persistBeforeSwitch();return true;}
    catch(error){setError(error);return false;}
    finally{finish();}
  };
  const newTask=async()=>{
    if(operationRef.current)return false;
    const finish=begin('document');setError('');
    try{
      await persistBeforeSwitch();
      installCanvas(boot?.workflow_schema_version===5?emptyPurposeWorkflow():emptyV3Workflow(),emptyLayout(),null);
      setNotice('');
      return true;
    }catch(error){setError(error);return false;}finally{finish();}
  };
  const loadRun=async(id:string)=>{
    const request=++runSelection.current;
    setError('');
    // The inspector can open while a save needs attention because it leaves the editor intact.
    await persistBeforeSwitch().catch(()=>{});
    try{
      const result=await readRun(id);
      if(request!==runSelection.current)return;
      setSelectedRunId(id);
      if(liveStates.has(result.status))void watchRun(id);
    }catch(error){if(request===runSelection.current)setError(error);}
  };

  const onNodesChange=(changes:NodeChange<FlowNode>[])=>{
    if(lockedRef.current||operationRef.current)return;
    const rest=changes.filter(change=>change.type!=='remove');
    if(!rest.length)return;
    const apply=()=>{
      const ns=applyNodeChanges(rest,stateRef.current.nodes);
      stateRef.current.nodes=ns;setNodes(ns);
    };
    if(rest.some(change=>change.type==='add'||change.type==='replace'))editCanvas(apply);
    else if(rest.some(change=>change.type==='position')){
      editCanvas(apply,'node-position');
      if(!rest.some(change=>change.type==='position'&&change.dragging))flushEdits();
    }else apply();
  };
  const onEdgesChange=(changes:EdgeChange<FlowEdge>[])=>{
    if(lockedRef.current||operationRef.current)return;
    const rest=changes.filter(change=>change.type!=='remove');
    if(!rest.length)return;
    const apply=()=>{
      const es=applyEdgeChanges(rest,stateRef.current.edges);
      stateRef.current.edges=es;setEdges(es);
    };
    if(rest.some(change=>change.type==='add'||change.type==='replace'))editCanvas(apply);
    else apply();
  };
  // React Flow emits a separate edge event before the node event for one delete.
  const deleteCanvasItems=(nodeIds:Set<string>,edgeIds:Set<string>)=>{
    if(lockedRef.current||operationRef.current)return;
    setNotice('');
    editCanvas(()=>{
      const ns=stateRef.current.nodes.filter(node=>!nodeIds.has(node.id));
      const es=stateRef.current.edges.filter(edge=>!edgeIds.has(edge.id)&&!nodeIds.has(edge.source)&&!nodeIds.has(edge.target));
      stateRef.current.nodes=ns;stateRef.current.edges=es;setNodes(ns);setEdges(es);
      const remaining=stateRef.current.deliverables.filter(item=>!nodeIds.has(item.source.node));
      if(remaining.length!==stateRef.current.deliverables.length){
        assignDeliverables(remaining);setNotice('已移除关联交付物，可撤销恢复。');
      }
      setSelected(id=>id&&nodeIds.has(id)?null:id);
    });
  };
  const onDelete:OnDelete<FlowNode,FlowEdge>=({nodes:deletedNodes,edges:deletedEdges})=>{
    deleteCanvasItems(new Set(deletedNodes.map(node=>node.id)),new Set(deletedEdges.map(edge=>edge.id)));
  };
  const onConnect=(connection:Connection)=>{
    if(lockedRef.current||operationRef.current)return;
    setNotice('');
    editCanvas(()=>{
      const es=addEdge({...connection,type:'smoothstep'},stateRef.current.edges);
      stateRef.current.edges=es;setEdges(es);
    });
  };
  const changeName=(value:string)=>{
    if(purposeRef.current){
      changePurpose({...purposeRef.current,name:value},'workflow-name');
      return;
    }
    if(lockedRef.current||operationRef.current)return;
    setNotice('');files.session.current.activity();
    editCanvas(()=>{stateRef.current.name=value;setName(value);},'workflow-name');
  };
  const changeInput=(key:string,value:InputValue,text=false)=>{
    if(lockedRef.current||operationRef.current||!selected)return;
    setNotice('');files.session.current.activity();
    editCanvas(()=>{
      const ns=stateRef.current.nodes.map(node=>node.id!==selected?node:{
        ...node,data:{spec:{...node.data.spec,inputs:{...node.data.spec.inputs,[key]:value}}}
      });
      stateRef.current.nodes=ns;setNodes(ns);
    },text?`input:${selected}:${key}`:undefined);
  };

  function installEdit(workflow:V3WorkflowSpec,positions:CanvasLayout['positions']){
    const before=new Map(stateRef.current.nodes.map(node=>[node.id,node]));
    const ns=workflow.nodes.map(node=>{
      const current=before.get(node.id);
      return current?{...current,position:positions[node.id],data:{spec:node}}:canvasNode(node,positions[node.id]);
    });
    const es=workflow.edges.map(canvasEdge);
    const declarations=workflow.deliverables||[];
    stateRef.current={name:workflow.name,nodes:ns,edges:es,deliverables:declarations};
    setDeliverables(declarations);
    setName(workflow.name);setNodes(ns);setEdges(es);
    setSelected(id=>id&&ns.some(node=>node.id===id)?id:null);
  }

  const changeGoal=(replacement:GoalNodeSpec,rename?:{from:string;to:string},textField?:string)=>{
    if(lockedRef.current||operationRef.current)return;
    setNotice('');files.session.current.activity();
    editCanvas(()=>{
      const ns=stateRef.current.nodes.map(node=>{
        if(node.id===replacement.id)return {...node,data:{spec:replacement}};
        if(!rename)return node;
        const inputs=Object.fromEntries(Object.entries(node.data.spec.inputs).map(([name,value])=>{
          if(typeof value==='string'||value.run_id||value.node!==replacement.id)return [name,value];
          const [output,field]=value.output.split('.');
          return [name,output===rename.from?{...value,output:field?`${rename.to}.${field}`:rename.to}:value];
        }));
        return {...node,data:{spec:{...node.data.spec,inputs}}};
      });
      let es=stateRef.current.edges;
      const descendants=downstreamOf(replacement.id,es);
      for(const value of Object.values(replacement.inputs)){
        if(typeof value==='string'||value.run_id||value.node===replacement.id||descendants.has(value.node)||downstreamOf(value.node,es).has(replacement.id))continue;
        if(ns.some(node=>node.id===value.node))es=[...es,canvasEdge({source:value.node,target:replacement.id})];
      }
      stateRef.current.nodes=ns;stateRef.current.edges=es;setNodes(ns);setEdges(es);
      const previous=stateRef.current.deliverables;
      if(previous.some(item=>item.source.node===replacement.id)){
        const next=previous.flatMap(item=>{
          if(item.source.node!==replacement.id)return [item];
          const output=rename&&item.source.output===rename.from?rename.to:item.source.output;
          if(!Object.hasOwn(replacement.outputs,output))return [];
          return [output===item.source.output?item:{...item,source:{...item.source,output}}];
        });
        if(next.length!==previous.length)setNotice('已移除关联交付物，可撤销恢复。');
        if(next.length!==previous.length||next.some((item,index)=>item!==previous[index]))assignDeliverables(next);
      }
    },textField?`goal:${replacement.id}:${textField}`:undefined);
  };

  const insert=(node:NodeSpec,scope:AuthoringScope,position?:XYPosition,connectSelected=false)=>{
    const base=editorSpec();
    if(lockedRef.current||operationRef.current||base.nodes.length>=12||!scopeExists(scope,base))return null;
    setNotice('');
    const next:V3WorkflowSpec={...base,nodes:[...base.nodes,node]};
    if(scope.kind==='edge'){
      next.edges=base.edges.filter(edge=>edge.source!==scope.source||edge.target!==scope.target);
      next.edges.push({source:scope.source,target:node.id},{source:node.id,target:scope.target});
    }else if(scope.kind==='append'||connectSelected&&selected){
      next.edges=[...base.edges,{source:scope.kind==='append'?scope.source:selected!,target:node.id}];
    }
    const positions=suggestionPositions(next,editorLayout(),scope);
    if(position)positions[node.id]=position;
    editCanvas(()=>installEdit(next,positions));
    setSelected(node.id);
    if(base.nodes.length===0||!position&&scope.kind==='workflow')setFitKey(k=>k+1);
    return node.id;
  };

  const addNode=(tool:ToolName,scope:AuthoringScope=workflowScope)=>{
    const base=editorSpec(),id=nextName(tool.split('.')[1],base.nodes.map(n=>n.id));
    const upstreamId=scope.kind==='edge'||scope.kind==='append'?scope.source:selected;
    const upstream=base.nodes.find(node=>node.id===upstreamId);
    const inputs:Record<string,InputValue>=Object.fromEntries(Object.keys(TOOLS[tool].fields).map(key=>[key,'']));
    let linked=false;
    if(upstream){
      const input='source' in inputs?'source':'path';
      const path=outputsFor(upstream,'path').find(ref=>!referenceProblem(base,{id,tool,inputs},input,ref));
      const pairedHash=path?.output.replace(/path$/,'sha256');
      const hash=outputsFor(upstream,'sha256').find(ref=>ref.output===pairedHash);
      if(path&&'source' in inputs){inputs.source=path;linked=true;}
      else if(path&&'path' in inputs&&TOOLS[tool].fields.path.type!=='directory'){inputs.path=path;linked=true;}
      if(linked&&hash&&'expected_sha256' in inputs)inputs.expected_sha256=hash;
      if(tool==='archive.verify'&&upstream.tool==='archive.create'){
        inputs.path={node:upstream.id,output:'path'};inputs.source=upstream.inputs.source;inputs.expected_sha256=upstream.inputs.expected_sha256;
      }
    }
    if(tool==='browser.browse'){
      const targets=new Set(base.nodes.flatMap(node=>isGoalNode(node)
        ?Object.values(node.outputs).flatMap(output=>output.publish_path?[output.publish_path.toLowerCase()]:[])
        :typeof node.inputs.target==='string'?[node.inputs.target.toLowerCase()]:[]));
      let filename='web-page.json';
      for(let index=2;targets.has(filename);index++)filename=`web-page-${index}.json`;
      inputs.target=filename;
    }
    return insert({id,tool,inputs},scope,undefined,linked&&scope.kind==='workflow');
  };
  const insertGoal=(scope:AuthoringScope,seed?:GoalSeed,path?:string,position?:XYPosition)=>{
    const base=editorSpec(),id=nextName('goal',base.nodes.map(n=>n.id));
    const upstream=scope.kind==='edge'||scope.kind==='append'?base.nodes.find(node=>node.id===scope.source):undefined;
    const output=upstream?outputsFor(upstream)[0]:undefined;
    const node=emptyGoal(id,path?{file:path}:output?{source:output}:{});
    return insert({...node,goal:seed?.goal||'',completion:seed?.completion||'',outputs:{result:{kind:seed?.kind||'text'}}},scope,position);
  };
  const addGoal=(scope:AuthoringScope=workflowScope,seed?:GoalSeed)=>insertGoal(scope,seed);
  const bindWorkspaceFile=(path:string,target?:string,position?:XYPosition)=>{
    const node=stateRef.current.nodes.find(n=>n.id===target)?.data.spec;
    if(!node||!isGoalNode(node))return insertGoal(workflowScope,undefined,path,position);
    if(lockedRef.current||operationRef.current)return null;
    setSelected(node.id);
    if(Object.values(node.inputs).includes(path))return node.id;
    if(Object.keys(node.inputs).length>=16){setError('此目标节点已达到 16 个输入。');return null;}
    const name='file'in node.inputs?nextName('file',Object.keys(node.inputs)):'file';
    changeGoal({...node,inputs:{...node.inputs,[name]:path}});
    return node.id;
  };
  const removeNode=()=>{if(selected)deleteCanvasItems(new Set([selected]),new Set());};
  const removeDependency=(id:string)=>deleteCanvasItems(new Set(),new Set([id]));
  const canApplySuggestion=(suggestion:Suggestion)=>{
    const current=editorSpec();
    const editing=files.session.current;
    return !lockedRef.current&&!operationRef.current&&!editing.dirty&&!editing.failure&&
      suggestion.canvasVersion===canvasVersion.current&&stable(suggestion.base)===stable(current)&&
      stable(suggestion.file)===stable(workflowFileRef(editing.file))&&scopeExists(suggestion.scope,current);
  };
  const suggest=async(instruction:string,scope:AuthoringScope,signal:AbortSignal):Promise<Suggestion>=>{
    const base=editorSpec();
    if(lockedRef.current||operationRef.current||!scopeExists(scope,base))throw new Error(staleSuggestion);
    const canvas=canvasVersion.current;
    const saved=await persistBeforeSwitch();
    const file=workflowFileRef(saved);
    signal.throwIfAborted();
    const snapshot={spec:base,base,baseVersion:saved?.version||'',file,scope,canvasVersion:canvas,id:''};
    if(!canApplySuggestion(snapshot))throw new Error(staleSuggestion);
    const result=await api<AuthoringReply>('authoring/suggest',{instruction,scope,...(file?{workflow_file:file}:{})},signal);
    if(stable(result.workflow_file??null)!==stable(file)||(saved&&result.base_version!==saved.version)||!canApplySuggestion(snapshot))throw new Error(staleSuggestion);
    if(stable(result.spec)===stable(base))throw new Error('建议没有改变画布。');
    return {...snapshot,spec:result.spec,baseVersion:result.base_version,id:result.suggestion_id};
  };
  const applySuggestion=async(suggestion:Suggestion,signal:AbortSignal)=>{
    if(!canApplySuggestion(suggestion))throw new Error(staleSuggestion);
    if(suggestion.file){
      const latest=await readWorkspaceWorkflow(suggestion.file.path,signal);
      if(stable(workflowFileRef(latest))!==stable(suggestion.file)||latest.version!==suggestion.baseVersion||latest.active_run)throw new Error(staleSuggestion);
    }
    signal.throwIfAborted();
    if(!canApplySuggestion(suggestion))throw new Error(staleSuggestion);
    const layout=editorLayout();
    editCanvas(()=>installEdit(suggestion.spec,suggestionPositions(suggestion.spec,layout,suggestion.scope)),undefined,suggestion.id);
    await files.persist(false);
    setNotice('已采用建议。');
  };
  const planPurpose=async(nodeId:string|null,instruction:string,signal:AbortSignal)=>{
    const base=purposeRef.current,canvas=canvasVersion.current;
    if(!base||lockedRef.current||operationRef.current)throw new Error(staleSuggestion);
    if(nodeId&&!base.nodes.some(node=>node.id===nodeId&&node.kind==='purpose'&&node.purpose.trim())){
      throw new Error('请填写预期结果。');
    }
    const editing=files.session.current;
    const saved=await persistBeforeSwitch().catch(error=>{
      if(hasLayoutSaveConflict(editing))return editing.file;
      throw error;
    });
    const reference=workflowFileRef(saved);
    const version=saved?.version??null;
    const check=()=>{
      signal.throwIfAborted();
      if(canvas!==canvasVersion.current||editing!==files.session.current||lockedRef.current||
        !sameWorkflowFile(reference,editing.file))
        throw new Error(staleSuggestion);
      if(version!==(editing.file?.version??null)||editing.hasBusinessEdits)throw stalePurposeSuggestion();
    };
    check();
    if(stable(base)!==stable(purposeRef.current))throw stalePurposeSuggestion();
    const reply=await api<PurposeSuggestion>('authoring/purposes',
      {workflow_file:reference,node_id:nodeId,instruction,...(version?{version}:{})},signal);
    await files.waitForWrite();
    check();
    if(reply.workflow&&(!sameWorkflowFile(reference,reply.workflow_file)||version!==reply.version))throw stalePurposeSuggestion();
    return reply;
  };
  const adoptPurpose=async(suggestion:PurposeSuggestion,signal:AbortSignal,previewLayout?:SubflowLayout)=>{
    const {workflow,suggestion_id:suggestionId,node_id:parent}=suggestion;
    const base=purposeRef.current,canvas=canvasVersion.current,editing=files.session.current;
    if(!base||!workflow||!suggestionId||lockedRef.current||operationRef.current)return null;
    const check=()=>{
      signal.throwIfAborted();
      if(canvas!==canvasVersion.current||editing!==files.session.current||lockedRef.current||
        !sameWorkflowFile(suggestion.workflow_file,editing.file))
        throw new Error(staleSuggestion);
      if(suggestion.version!==(editing.file?.version??null)||editing.hasBusinessEdits)throw stalePurposeSuggestion();
    };
    const finish=begin('document');
    try{
      flushEdits();
      const layout=editorLayout();
      const subflows={...layout.subflows};
      if(parent&&previewLayout){
        const existing=subflows[parent];
        subflows[parent]={origin:existing?.origin??previewLayout.origin,positions:{...existing?.positions,...previewLayout.positions}};
      }
      const file=await files.saveSuggestion(workflow,{...layout,positions:retainedPositions(workflow,layout.positions),
        subflows:retainedSubflows(workflow,subflows)},suggestionId,check);
      const adopted=file.workflow as PurposeWorkflowSpec;
      const after={workflow:adopted,positions:file.layout.positions,subflows:retainedSubflows(adopted,file.layout.subflows??{})};
      purposeEdits.current.record(beforePurposeAdoption(base,layout,after,parent,previewLayout),after);
      assignPurpose(after);
      setValidation(null);setValidationProblem(null);setError('');setNotice('已采用并保存步骤。');
      return adopted;
    }finally{
      finish();
    }
  };
  const moveHistory=(direction:'undo'|'redo',visibleViewport?:Viewport)=>{
    if(purposeRef.current){
      const current=purposeRef.current;
      if(lockedRef.current||operationRef.current)return;
      flushEdits();
      const next=purposeEdits.current[direction](purposeSnapshot(current));
      if(!next)return;
      assignPurpose(next);
      setValidation(null);setError('');captureEdits();
      return;
    }
    const history=edits.current;
    if(lockedRef.current||operationRef.current||!(direction==='undo'?history.canUndo:history.canRedo))return;
    flushEdits();
    const before=editorSnapshot();
    const next=history[direction](before);
    if(!next)return;
    // A blank canvas unmounts React Flow, so remember the view for reopening it.
    if(visibleViewport&&before.workflow.nodes.length&&!next.workflow.nodes.length)viewportRef.current=visibleViewport;
    installEdit(next.workflow,next.positions);
    if(stable(before.workflow)!==stable(next.workflow)){setValidation(null);setError('');}
    captureEdits();
    setNotice(direction==='undo'?'已撤销编辑。':'已重做编辑。');
  };
  const validate=async()=>{
    if(lockedRef.current||operationRef.current)return;
    const finish=begin('validate');setError('');
    try{
      const saved=await persistBeforeSwitch();
      if(!saved)throw new Error('请先添加节点并保存工作流。');
      const result=await api<Validation>('validate',{workflow_file:workflowFileRef(saved)});
      if(saved.version!==result.version)throw new Error('工作流版本已变化，请重新校验。');
      setValidation(result);setValidationProblem(null);setNotice('校验通过，可以在后台执行工作流。');
      return result;
    }catch(error){
      setValidation(null);setNotice('');
      if(purposeRef.current&&error instanceof ApiError&&error.status===422){
        const failure=error.failure;
        const [scope,index]=failure.location||[];
        const deliverable=scope==='deliverables'&&typeof index==='number'?purposeRef.current.deliverables[index]?.name:undefined;
        setValidationProblem({canvas:canvasVersion.current,failure,deliverable});
      }else setError(error);
    }
    finally{finish();}
  };
  const execute=async(authorization:RunAuthorization={},checked=validation)=>{
    if(!checked||activeFileRun||viewingHistory||operationRef.current)return;
    const finish=begin('run');setNotice('正在提交后台执行请求…');setError('');
    try{
      const saved=await persistBeforeSwitch();
      if(!saved||saved.version!==checked.version){
        setValidation(null);throw new Error('工作流版本已变化，请重新校验。');
      }
      const file=workflowFileRef(saved)!;
      const binding={workflow_file:file,version:checked.version,options:{execution:'background'},...authorization};
      const key=stable(binding),previous=runRequest.current;
      const request=previous?.key===key?previous:{key,body:{...binding,request_id:crypto.randomUUID(),metrics:files.session.current.metrics()}};
      runRequest.current=request;
      const start=await api<{run_id:string;version?:string}>('runs',request.body);
      runRequest.current=null;
      const started:RunSummary={run_id:start.run_id,version:start.version||saved.version,status:'QUEUED',started_utc:new Date().toISOString(),
        workflow_id:saved.workflow_id,workflow_file:{...file,filename:saved.filename}};
      setHistory(previous=>[started,...previous.filter(item=>item.run_id!==start.run_id)]);
      returnToFile();setNotice('已提交后台执行。');
      void refreshHistory();
    }catch(error){
      if(error instanceof ApiError&&error.status>=400&&error.status<500)runRequest.current=null;
      setNotice('');setError(error);
    }finally{finish();}
  };
  const cancel=async()=>{
    if(!run||run.format_retired||cancelPendingRef.current||operationRef.current)return;
    const id=run.run_id;
    cancelPendingRef.current=true;setCancelPending(true);setError('');
    try{
      const result=await api<{status:string}>(`runs/${id}/cancel`,{version:run.version});
      setRuns(previous=>previous[id]&&editLockStates.has(previous[id].status)?{...previous,[id]:{...previous[id],status:result.status}}:previous);
      setHistory(previous=>previous.map(item=>item.run_id===id?{...item,status:result.status}:item));
      if(liveStates.has(result.status))void watchRun(id);
      else{await readRun(id);void refreshHistory();}
    }catch(error){setError(error);}finally{cancelPendingRef.current=false;setCancelPending(false);}
  };
  const pause=async()=>{
    if(!run||run.status!=='RUNNING'||run.format_retired||operationRef.current||cancelPendingRef.current)return;
    const {run_id:id,version}=run;
    const finish=begin('pause');setError('');
    const key=stable([id,version,run.checkpoint_id]);
    if(pauseRequest.current?.key!==key)pauseRequest.current={key,requestId:crypto.randomUUID()};
    try{
      const result=await api<Pick<Run,'status'>>(`runs/${id}/pause`,{version,request_id:pauseRequest.current.requestId});
      pauseRequest.current=null;
      const reads=runReads.current.get(id);
      if(reads)reads.applied=reads.issued;
      setRuns(previous=>previous[id]&&['QUEUED','RUNNING'].includes(previous[id].status)
        ?{...previous,[id]:{...previous[id],status:result.status}}:previous);
      await reloadRun(id);
    }catch(error){
      const refreshed=await reloadRun(id).catch(()=>null);
      if(refreshed?.status==='PAUSING'||refreshed?.status==='PAUSED'){
        pauseRequest.current=null;
        return;
      }
      if(error instanceof ApiError&&error.status>=400&&error.status<500)pauseRequest.current=null;
      setError(error);
    }finally{finish();}
  };
  const continueRun=async(id:string,action:'approval'|'resume',body:unknown,retryModel=false)=>{
    const finish=begin('continue');setError('');
    if(retryModel)setModelContinuation({runId:id});
    let submitted=false;
    try{
      await api(`runs/${id}/${action}`,body);
      submitted=true;setReviewRunId(null);
      await reloadRun(id);
      if(retryModel){modelResumeRequest.current=null;setModelContinuation(null);}
    }catch(error){
      if(!retryModel){
        if(action==='resume')await reloadRun(id).catch(()=>null);
        setError(error);return;
      }
      const rejected=!submitted&&error instanceof ApiError&&error.status>=400&&error.status<500;
      const refreshed=await reloadRun(id).catch(()=>null);
      const advanced=refreshed&&(refreshed.status!==run?.status||refreshed.checkpoint_id!==run?.checkpoint_id
        ||refreshed.runtime?.model_calls!==run?.runtime?.model_calls);
      const confirmed=refreshed&&(submitted||(!rejected&&advanced));
      if(rejected||confirmed)modelResumeRequest.current=null;
      const failure=errorFailure(error);
      setModelContinuation(confirmed?null:{runId:id,failure:submitted
        ?{...failure,message:'服务已接收继续请求，暂时无法读取运行状态。'}:failure});
    }finally{finish();}
  };
  const decide=async(allowed:boolean)=>{
    if(!run?.pending_approval||run.status!=='WAITING_APPROVAL'||run.format_retired||operationRef.current||cancelPendingRef.current)return;
    await continueRun(run.run_id,'approval',{version:run.version,action_digest:run.pending_approval.digest,allowed,decision_id:crypto.randomUUID()});
  };
  const resume=async(choice?:string,revised?:RunCheckpoint)=>{
    if(!run?.checkpoint_id||run.format_retired||requiresResultReview(run)||operationRef.current||cancelPendingRef.current)return;
    if(choice===undefined&&!['FAILED','PAUSED','INTERRUPTED'].includes(run.status))return;
    const binding=revised??{version:run.version,checkpoint_id:run.checkpoint_id};
    const decision=run.plan_decision;
    if(choice!==undefined&&(!decision||
      (!decision.options?.includes(choice)&&!(decision.kind==='browser_archive'&&decision.decline_option===choice))))return;
    const selected=choice===undefined?binding:{...binding,plan_choice:choice,plan_revision:decision!.revision};
    const key=stable({run_id:run.run_id,...selected});
    if(planResumeRequest.current?.key!==key)planResumeRequest.current={key,requestId:crypto.randomUUID()};
    await continueRun(run.run_id,'resume',{...selected,request_id:planResumeRequest.current.requestId});
  };
  const continueModel=async()=>{
    if(!run?.checkpoint_id||!modelContinuationKind||operationRef.current)return;
    const binding={version:run.version,checkpoint_id:run.checkpoint_id,
      ...(modelContinuationKind==='unknown'
        ?{retry_unknown_model:true,expected_model_calls:run.runtime?.model_calls}
        :{retry_unsent_model:true})};
    const key=stable({run_id:run.run_id,...binding}),previous=modelResumeRequest.current;
    const request=previous?.key===key?previous:{key,requestId:crypto.randomUUID()};
    modelResumeRequest.current=request;
    await continueRun(run.run_id,'resume',{...binding,request_id:request.requestId},true);
  };
  const save=()=>{
    const filename=files.session.current.file?.filename||'FlowCraft.workflow';
    const value={workflow:editableWorkflow(),layout:editorLayout(),filename};
    const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));
    const download=document.createElement('a');download.href=url;download.download=filename;download.click();URL.revokeObjectURL(url);
  };
  const saveWorkspaceWorkflow=async(path:string)=>{
    const finish=begin('document');setError('');
    try{
      flushEdits();
      const saved=await files.saveCopy(path);
      canvasVersion.current++;
      setValidation(null);returnToFile();
      setNotice(`已保存工作流到 ${saved.path}。`);
      return true;
    }finally{finish();}
  };
  const retryWorkspaceSave=async()=>{
    if(operationRef.current)return false;
    const finish=begin('document');setError('');
    try{
      flushEdits();await files.persist(true,true);return true;
    }catch(error){setError(error);return false;}
    finally{finish();}
  };
  const createFile=async(value:Record<string,unknown>)=>{
    const key=stable(value),previous=createRequest.current;
    const request=previous?.key===key?previous:{key,requestId:crypto.randomUUID()};
    createRequest.current=request;
    try{
      const saved=await api<WorkspaceWorkflow<EditorWorkflow>>('workspace/workflows/create',{...value,request_id:request.requestId});
      createRequest.current=null;
      installCanvas(saved.workflow,saved.layout,saved);
      return saved;
    }catch(error){
      if(error instanceof ApiError&&[400,403,404,422].includes(error.status))createRequest.current=null;
      throw error;
    }
  };
  const createWorkspaceWorkflow=async(directory:string,title:string)=>{
    const finish=begin('document');setError('');
    try{
      await persistBeforeSwitch();
      const saved=await createFile({directory,name:title});
      setNotice('已新建工作流，可以添加节点。');
      return saved.path;
    }finally{finish();}
  };
  const changeWorkspaceEntry=async(action:WorkspaceEntryAction)=>{
    const {kind,...target}=action;
    const finish=begin('document');setError('');
    try{
      const file=await persistBeforeSwitch();
      if(file&&activeFileRun&&(file.path===target.path||file.path.startsWith(target.path+'/'))){
        throw new Error('此工作流有待处理的运行，结束运行后可重命名或移除。');
      }
      const change=await api<WorkspaceEntryChange>('workspace/entries/'+kind,target);
      if(file){
        const path=workspacePathAfterChange(file.path,change);
        if(path===null){
          installCanvas(boot?.workflow_schema_version===5?emptyPurposeWorkflow():emptyV3Workflow(),emptyLayout(),null);
        }else if(path!==file.path){
          canvasVersion.current++;setValidation(null);
          files.rebind({...file,path,filename:path.slice(path.lastIndexOf('/')+1)});
          try{
            const moved=await readWorkspaceWorkflow(path);
            if(moved.workflow_id!==file.workflow_id||moved.revision!==file.revision)throw new Error('文件移动期间工作流已改变，请另存当前编辑。');
            stateRef.current.name=moved.workflow.name;setName(moved.workflow.name);
            if(moved.workflow.schema_version!==3){
              purposeRef.current=moved.workflow;setPurposeGraph(moved.workflow);
              purposeEdits.current.rename(purposeSnapshot(moved.workflow));
            }else edits.current.rename(editorSnapshot());
            files.rebind(moved,editableWorkflow());
          }catch(error){files.markFailure(error);}
        }
      }
      files.setDefaultDirectory(workspacePathAfterChange(files.defaultDirectory(),change)||'');
      setNotice(change.new_path
        ?`已重命名为 ${change.new_path.split('/').pop()}。`
        :'已移到工作空间的恢复目录。');
      return change;
    }finally{finish();}
  };
  const openWorkspaceWorkflow=async(path:string)=>{
    const finish=begin('document');setError('');
    try{
      await persistBeforeSwitch();
      const saved=await readWorkspaceWorkflow(path);
      installCanvas(saved.workflow,saved.layout,saved);
      setNotice(`已打开 ${saved.path}，执行前请校验。`);
      void refreshHistory();
    }finally{finish();}
  };
  const importFile=async(file:globalThis.File|undefined)=>{
    if(!file||operationRef.current)return;
    const finish=begin('document');setError('');
    try{
      if(file.size>65536)throw new Error('工作流文件不能超过 64 KB。');
      const data=JSON.parse(await file.text());
      const workflow=data?.workflow??data,layout=data?.workflow?data.layout:emptyLayout();
      if(!workflow||typeof workflow!=='object'||Array.isArray(workflow))throw new Error('工作流文件必须包含工作流定义。');
      if(!layout?.positions)throw new Error('工作流文档缺少画布布局。');
      await persistBeforeSwitch();
      const saved=await createFile({directory:files.defaultDirectory(),name:'新建工作流',workflow,layout});
      setNotice(`已将工作流导入 ${saved.path}。`);
    }catch(error){setError(error);}finally{
      finish();if(fileInput.current)fileInput.current.value='';
    }
  };
  const noteActivity=(target:EventTarget)=>{if(target instanceof Element&&target.closest('[data-edit-area]'))files.session.current.activity(!editingLocked&&!document.hidden&&document.hasFocus());};
  const onViewportStart=(event:MouseEvent|TouchEvent|null,viewport:Viewport)=>{
    viewportGesture.current=event?.isTrusted&&!lockedRef.current&&!operationRef.current?viewport:null;
  };
  const onViewportEnd=(event:MouseEvent|TouchEvent|null,viewport:Viewport)=>{
    const start=viewportGesture.current;
    viewportGesture.current=null;
    if(!start||!event?.isTrusted||lockedRef.current||operationRef.current)return;
    // The pan callbacks can surround an ordinary click without changing the transform.
    if(start.x===viewport.x&&start.y===viewport.y&&start.zoom===viewport.zoom)return;
    files.session.current.activity();viewportRef.current=viewport;captureEdits();
  };
  const current=nodes.find(n=>n.id===selected);
  const runIssue=describeRunFailure(run);
  const liveOverlay=currentRun&&currentRun.version===files.saved?.version&&stable(files.session.current.savedWorkflow)===stable(spec)?currentRun:null;
  const overlayIssue=describeRunFailure(liveOverlay);
  const displayNodes=nodes.map(n=>({...n,selected:n.id===selected,data:{...n.data,state:displayNodeStatus(liveOverlay,n.id)||(validation?'PENDING':'DRAFT'),failure:overlayIssue?.node_id===n.id?overlayIssue:undefined}}));
  const historyGraph=useMemo(()=>{
    if(!viewingHistory||!run?.workflow||run.purpose_document||run.format_retired)return null;
    const workflow=run.workflow,layout=run.editing_layout||emptyLayout(),failure=describeRunFailure(run);
    const nodes=graphNodes(workflow,layout).map(node=>({
      ...node,data:{...node.data,state:displayNodeStatus(run,node.id),failure:failure?.node_id===node.id?failure:undefined},
    }));
    return {name:workflow.name,spec:workflow,nodes,edges:workflow.edges.map(canvasEdge),viewport:layout.viewport};
  },[viewingHistory,run]);
  const setReviewOpen=(open:boolean)=>setReviewRunId(open?run?.run_id||null:null);
  const currentPurposeRun=currentRun?.authored_version===files.saved?.version
    &&stable(files.session.current.savedWorkflow)===stable(purposeGraph)?currentRun:null;
  const modelResumeState=modelContinuation?.runId===run?.run_id?modelContinuation:null;
  function updateDesktopCatalog(computer:NonNullable<Bootstrap['purpose_operations']>['computer']){
    setBoot(current=>current?.purpose_operations ? {...current,purpose_operations:{...current.purpose_operations,computer}} : current);
    setValidation(null);
  }
  return {boot,updateDesktopCatalog,name,spec,nodes,edges,selected,setSelected,validation,validationProblem:validationProblem?.canvas===canvasVersion.current?validationProblem:null,
    run,currentRun,activeFileRun,viewingHistory,historyGraph,returnToFile,reloadRun,reportError:setError,inspectCurrentRun:()=>{
      if(run){runSelection.current++;setSelectedRunId(run.run_id);}
    },
    checking,running,error,issue,runIssue,notice,fitKey,history,fileHistory,reviewOpen:!!run&&reviewRunId===run.run_id,setReviewOpen,workspaceFile,columnsFor,
    workflowId,fileRevision:files.saved?.revision,saveState:files.saveState,saveError:files.saveError,retryWorkspaceSave,flushWorkspace,setDefaultDirectory:files.setDefaultDirectory,
    cancelPending,pausePending:operation==='pause',busy,documentBusy,editingLocked,fileInput,current,displayNodes,newTask,loadRun,onNodesChange,onEdgesChange,onConnect,onDelete,validate,execute,cancel,pause,decide,resume,
    modelContinuationKind,continueModel:modelContinuationKind?continueModel:undefined,
    modelContinuePending:!!modelResumeState&&!modelResumeState.failure,
    modelContinueIssue:modelResumeState?.failure,
    changeInput,changeGoal,changeDeliverables,addNode,addGoal,bindWorkspaceFile,removeNode,removeDependency,save,importFile,saveWorkspaceWorkflow,openWorkspaceWorkflow,createWorkspaceWorkflow,
    changeWorkspaceEntry,refreshHistory,changeName,flushEdits,noteActivity,onViewportStart,onViewportEnd,viewport:viewportRef.current,canvasVersion:canvasVersion.current,
    suggest,canApplySuggestion,applySuggestion,undo:(viewport?:Viewport)=>moveHistory('undo',viewport),
    redo:(viewport?:Viewport)=>moveHistory('redo',viewport),
    canUndo:!editingLocked&&(purposeGraph?purposeEdits:edits).current.canUndo,
    canRedo:!editingLocked&&(purposeGraph?purposeEdits:edits).current.canRedo,
    purposeGraph,purposeLayout:editorLayout(),currentPurposeRun,changePurpose,movePurposeNodes,movePurposeSubflow,
    movePurposeViewport,planPurpose,adoptPurpose};
}
