import {ReactFlow,Background,Controls} from '@xyflow/react';
import type {NodeChange,ReactFlowInstance,Viewport,XYPosition} from '@xyflow/react';
import {useEffect,useMemo,useRef,useState} from 'react';
import {AlertTriangle,ArrowDown,Check,ChevronRight,Circle,Download,FileText,FolderOpen,LoaderCircle,Maximize,Minimize,MoreHorizontal,PackageCheck,PanelLeft,PanelRightClose,PanelRightOpen,Pause,Play,Plus,Redo2,RotateCcw,ScanLine,ShieldCheck,Sparkles,Target,Trash2,Undo2,Upload,Workflow,X} from 'lucide-react';
import {PURPOSE_SUGGESTION_STALE,useWorkflowEditor} from '../workflows/editor/useWorkflowEditor';
import type {PurposeSuggestion} from '../workflows/editor/useWorkflowEditor';
import ApprovalDialog from '../runs/ApprovalDialog';
import DesktopPreview from '../runs/DesktopPreview';
import BackgroundEvidence,{BackgroundApproval} from '../runs/BackgroundEvidence';
import BrowserCollectionHistory, {PartialSampleDownload} from '../runs/BrowserCollectionHistory';
import LegacyNodeLibrary from '../workflows/legacy/LegacyNodeLibrary';
import FailurePanel from '../shared/FailurePanel';
import WorkspaceBrowser from '../workspace/WorkspaceBrowser';
import SystemApps from '../desktop/SystemApps';
import DesktopWorkflow from '../desktop/DesktopWorkflow';
import ExecutionRoutes from '../runs/ExecutionRoutes';
import ExecutionPlan from '../runs/plan/ExecutionPlan';
import RunReviewPanel from '../runs/plan/RunReviewPanel';
import {resolveRunStep} from '../runs/runLabels';
import ReplanStep from '../runs/plan/ReplanStep';
import PlanRevisionHistory from '../runs/plan/PlanRevisionHistory';
import PausedPlanImpact from '../runs/plan/PausedPlanImpact';
import PurposeCanvas from '../workflows/purpose/canvas/PurposeCanvas';
import {PurposeSubflowInspector} from '../workflows/purpose/settings/PurposeSubflowInspector';
import {purposeReviewDetails} from '../workflows/purpose/subflowReview';
import {revisedPlanLayout, revisedPlanProgress, buildRevisedPlan} from '../runs/plan/revisedPlan';
import PurposePlanningFeedback from '../workflows/purpose/canvas/PurposePlanningFeedback';
import PurposeNodeSelect from '../workflows/purpose/canvas/PurposeNodeSelect';
import {PurposeNodeSettings} from '../workflows/purpose/settings/PurposeNodeSettings';
import {PurposeOperationSettings} from '../workflows/purpose/settings/PurposeOperationSettings';
import type {
  ChooseDesktopApplication, PurposeGraphNode, PurposeInputChoice, PurposePlanningIssue,
  PurposeSubflow, PurposeWorkflowSpec,
} from '../workflows/purpose/types';
import PurposeLibrary from '../workflows/purpose/canvas/PurposeLibrary';
import {replaceGraphNode, withoutGraphNode, newPurposeNode, newContentOperation, bindInput, disconnectInput} from '../workflows/purpose/graph';
import {
  emptyPurposeSubflow, getSubflowCandidate, buildPurposeReview, getVisibleSteps,
} from '../workflows/purpose/subflow';
import {applyFileBinding, resolveFileTarget} from '../workflows/purpose/fileBindings';
import {purposeOutputs} from '../workflows/purpose/operationCatalog';
import {purposeNodeTitle} from '../workflows/purpose/nodeLabels';
import {readWorkspaceFileReference} from '../workspace/fileReference';
import WorkbenchTabs from './WorkbenchTabs';
import ProjectTree from '../workspace/ProjectTree';
import RunOutputs,{hasCompletedRunOutputs} from '../runs/RunOutputs';
import RunHistorySelector from '../runs/RunHistorySelector';
import RecoverableRuns from '../runs/RecoverableRuns';
import BusinessAgentDetails from '../runs/BusinessAgentDetails';
import {displayPurposeProgress,displayRunStatus,modelRunFailure} from '../runs/failures';
import WorkflowDeliveryPanel from '../runs/WorkflowDeliveryPanel';
import FixedNodeParameters from '../workflows/legacy/FixedNodeParameters';
import GoalParameters from '../workflows/legacy/GoalParameters';
import RunAuthorizationDialog from '../runs/RunAuthorizationDialog';
import UnknownModelRetryDialog from '../runs/UnknownModelRetryDialog';
import LegacyAuthoringPanel from '../workflows/legacy/LegacyAuthoringPanel';
import WorkflowDeliverables from '../workflows/editor/WorkflowDeliverables';
import DesktopEnvironmentDialog from '../desktop/DesktopEnvironmentDialog';
import {InsertionActions,edgeTypes,nodeTypes} from '../workflows/legacy/LegacyCanvasParts';
import {edgeKey,edgeProblems,scopeLabel,suggestionGraph,workflowScope} from '../workflows/legacy/authoring';
import {nextName} from '../workflows/names';
import {workspaceDragType} from '../workspace/types';
import type {FlowEdge,FlowNode,Suggestion} from '../workflows/legacy/authoring';
import type {WorkbenchPanel} from './WorkbenchTabs';
import type {AuthoringScope} from '../workflows/legacy/types';
import type {Failure} from '../shared/failures';
import type {OutputRef,SubflowLayout} from '../workflows/types';
import type {Validation} from '../workflows/editor/types';
import type {WorkspaceEntryAction,WorkspaceEntryChange} from '../workspace/types';
import {isGoalNode,workflowNodeTitle} from '../workflows/legacy/types';
import {nodeArtifact,STATUS} from '../runs/types';
import {TOOL_ICONS,TOOLS} from '../workflows/tools';
import {errorFailure} from '../shared/failures';
import {publicSourceUrl} from '../shared/publicUrl';
import {stable} from '../shared/stable';
import {describeValidationProblem} from './validationProblem';
import {usePausedRunDraft} from '../workflows/editor/usePausedRunDraft';
const ICONS=TOOL_ICONS;
const saveLabels={idle:'',saving:'保存中',saved:'已保存',failed:'保存失败'};
const canvasFit={padding:0.12,maxZoom:1};
const narrowWindow='(max-width: 680px)';
const modalSelector='dialog[open], [role="dialog"][aria-modal="true"]';
const purposeInstructionLimit=2000;

export default function Workbench(){
  const {boot,updateDesktopCatalog,name:fileWorkflowName,spec,nodes,edges,setSelected:setFileSelection,validation,validationProblem,run,checking,running,issue,runIssue,notice,fitKey,history,reviewOpen,setReviewOpen,workspaceFile,columnsFor,workflowId,
    cancelPending,pausePending,busy,editingLocked:workflowLocked,fileInput,current,displayNodes,newTask,loadRun,onNodesChange,onEdgesChange,onConnect,onDelete,validate,execute,cancel,pause,decide,resume,
    modelContinuationKind,continueModel,modelContinuePending,modelContinueIssue,
    changeInput,changeGoal,changeDeliverables,addNode,addGoal,bindWorkspaceFile,removeNode,removeDependency,save,importFile,saveWorkspaceWorkflow,openWorkspaceWorkflow,createWorkspaceWorkflow,
    changeWorkspaceEntry,refreshHistory,changeName,flushEdits,noteActivity,onViewportStart,onViewportEnd,viewport,canvasVersion,
    saveState,saveError,flushWorkspace,retryWorkspaceSave,activeFileRun,currentRun,viewingHistory:inspectingRun,historyGraph,returnToFile,setDefaultDirectory,
    suggest,canApplySuggestion,applySuggestion,undo,redo,canUndo:fileCanUndo,canRedo:fileCanRedo,selected:fileSelection,purposeGraph:filePurpose,purposeLayout:fileLayout,currentPurposeRun,
    changePurpose:changeFilePurpose,movePurposeNodes:moveFileNodes,movePurposeSubflow:moveFileSubflow,movePurposeViewport:moveFileViewport,
    planPurpose,adoptPurpose,reloadRun,reportError,inspectCurrentRun}=useWorkflowEditor();
  const pausedPlan=usePausedRunDraft(run,reloadRun,reportError);
  const {draft:pausedDraft,pending:pausedEditPending,preview:pausedImpact}=pausedPlan;
  const [pausedSelection,setPausedSelection]=useState<string|null>(null);
  const viewingHistory=inspectingRun&&!pausedDraft;
  const selected=pausedDraft?pausedSelection:fileSelection;
  const setSelected=pausedDraft?setPausedSelection:setFileSelection;
  const name=pausedDraft?.workflow.name??fileWorkflowName;
  const purposeGraph=pausedDraft?.workflow??filePurpose;
  const purposeLayout=pausedDraft?.layout??fileLayout;
  const changePurpose=pausedDraft?pausedPlan.change:changeFilePurpose;
  const movePurposeNodes=pausedDraft?pausedPlan.movePositions:moveFileNodes;
  const movePurposeSubflow=pausedDraft?pausedPlan.moveSubflow:moveFileSubflow;
  const movePurposeViewport=pausedDraft?pausedPlan.moveViewport:moveFileViewport;
  const canUndo=pausedDraft?pausedPlan.canUndo:fileCanUndo;
  const canRedo=pausedDraft?pausedPlan.canRedo:fileCanRedo;
  const resultEntries=run?Object.entries(run.outputs).flatMap(([id,output])=>nodeArtifact(output)?[{id,output}]:[]):[];
  const backgroundRun=!!run&&!run.format_retired&&(run.runtime?.execution??run.options?.execution)==='background';
  const [workspaceSave,setWorkspaceSave]=useState(false);
  const [creatingWorkflow,setCreatingWorkflow]=useState(false);
  const [sidebarOpen,setSidebarOpen]=useState(()=>!window.matchMedia(narrowWindow).matches);
  const [allFiles,setAllFiles]=useState(false);
  const [allFilesVisited,setAllFilesVisited]=useState(false);
  const [workspaceDirectory,setWorkspaceDirectory]=useState('');
  const [workspaceRootSelection,setWorkspaceRootSelection]=useState(0);
  const [saveDirectory,setSaveDirectory]=useState('');
  const [workspaceRefresh,setWorkspaceRefresh]=useState(0);
  const [workspaceEntryChange,setWorkspaceEntryChange]=useState<WorkspaceEntryChange|null>(null);
  const [desktopMode,setDesktopMode]=useState(false);
  const [desktopSetup,setDesktopSetup]=useState<{onSelected?:Parameters<ChooseDesktopApplication>[0];applicationId?:string}|null>(null);
  const chooseDesktopApplication:ChooseDesktopApplication=onSelected=>setDesktopSetup({onSelected});
  const [panel,setPanel]=useState<WorkbenchPanel>(()=>new URLSearchParams(window.location.search).has('run')?'run':'workflow');
  const [detailsExpanded,setDetailsExpanded]=useState(panel==='run');
  const [validationFocus,setValidationFocus]=useState<{canvas:number;nodeId?:string;stepId?:string;openSteps?:boolean}|null>(null);
  const [stepSelection,setStepSelection]=useState<{canvas:number;nodeId:string;stepId:string;reveal?:boolean}|null>(null);
  const [reviewSelection,setReviewSelection]=useState<{canvas:number;nodeId:string}|null>(null);
  const [runFocus,setRunFocus]=useState<{runId:string;nodeId:string;stepId?:string;executionId?:string}|null>(null);
  const [historyScope,setHistoryScope]=useState('workflow');
  const [deliverableSource,setDeliverableSource]=useState<OutputRef|null>(null);
  const [fullCanvas,setFullCanvas]=useState(false);
  const [insertScope,setInsertScope]=useState<AuthoringScope>(workflowScope);
  const [aiScope,setAiScope]=useState<AuthoringScope|null>(null);
  const [aiFailure,setAiFailure]=useState<Failure|null>(null);
  const [aiPending,setAiPending]=useState(false);
  const [suggestion,setSuggestion]=useState<Suggestion|null>(null);
  const [previewMeasurements,setPreviewMeasurements]=useState<Record<string,{width:number;height:number}>>({});
  const [grantVersion,setGrantVersion]=useState<string|null>(null);
  const [purposeGrant,setPurposeGrant]=useState<Validation|null>(null);
  const [modelRetryPrompt,setModelRetryPrompt]=useState<string|null>(null);
  const [purposeSuggestion,setPurposeSuggestion]=useState<PurposeSuggestion|null>(null);
  const [purposeReplacePrompt,setPurposeReplacePrompt]=useState(false);
  const [purposeDraft,setPurposeDraft]=useState(false);
  const [originalPlanRun,setOriginalPlanRun]=useState<string|null>(null);
  const [purposeInstruction,setPurposeInstruction]=useState('');
  const [purposeSource,setPurposeSource]=useState<{nodeId:string|null;value:string}|null>(null);
  const [purposeFailure,setPurposeFailure]=useState<Failure|null>(null);
  const [failedPurposePlan,setFailedPurposePlan]=useState<string|null>(null);
  const [purposePending,setPurposePending]=useState<string|null>(null);
  const [purposeInsert,setPurposeInsert]=useState<{parent?:string;source?:string;target?:string}>({});
  const purposeRequest=useRef<AbortController|null>(null);
  const purposeFilePick=useRef<AbortController|null>(null);
  const readFileDialog=useRef<HTMLDialogElement>(null);
  const [readTarget,setReadTarget]=useState<{node:string;parent?:string}|null>(null);
  const purposeAutoRun=useRef(false);
  const aiRequest=useRef<AbortController|null>(null);
  const aiTrigger=useRef<HTMLElement|null>(null);
  const previewViewport=useRef<Viewport|null>(null);
  const restoreViewport=useRef<Viewport|null>(null);
  const earlierLayout=useRef<{sidebar:boolean;details:boolean;panel:WorkbenchPanel;viewport:Viewport|null}|null>(null);
  const flow=useRef<ReactFlowInstance<FlowNode,FlowEdge>|null>(null);
  const nodeLibrary=useRef<HTMLDialogElement>(null);
  const workflowActions=useRef<HTMLDialogElement>(null);
  const detailsPanel=useRef<HTMLElement>(null);
  const runReviewHeading=useRef<HTMLHeadingElement>(null);
  const pausedPlanHeading=useRef<HTMLHeadingElement>(null);
  const runStatusStrip=useRef<HTMLDivElement>(null);
  const deliverablesView=useRef<HTMLButtonElement>(null);
  const purposeSourceField=useRef<HTMLInputElement>(null);
  const validateButton=useRef<HTMLButtonElement>(null);
  const addButton=useRef<HTMLButtonElement>(null);
  const hasGoal=spec.nodes.some(isGoalNode);
  const browserUrls=[...new Set(spec.nodes.flatMap(node=>node.tool==='browser.browse'&&typeof node.inputs.url==='string'?[node.inputs.url]:[]))];
  const authored=purposeGraph||spec;
  const purposeHistory=viewingHistory?run?.purpose_document:null;
  const draftPreview=purposeDraft&&purposeSuggestion?.node_id===null&&!purposeSuggestion.issue?purposeSuggestion.workflow:null;
  const draftIssue=purposeDraft&&purposeSuggestion?.node_id===null?purposeSuggestion.issue:null;
  const sourceText=purposeSource?.value.trim()||'';
  const sourceValue=publicSourceUrl(sourceText);
  const sourceIsValid=!!sourceValue;
  const draftInstruction=purposeSource?.nodeId===null&&sourceValue?`${purposeInstruction}\n\n来源 ${sourceValue}`:purposeInstruction;
  const draftInstructionTooLong=draftInstruction.length>purposeInstructionLimit;
  const originalPurpose=purposeHistory||(!viewingHistory?(draftPreview||purposeGraph):null);
  const canvasRun=pausedDraft?null:viewingHistory?run:draftPreview?null:currentPurposeRun;
  const revisions=useMemo(()=>canvasRun?.plan_revisions?.filter(change=>change.method!=='manual_edit'&&!change.superseded),
    [canvasRun?.plan_revisions]);
  const frozenPurpose=canvasRun?.purpose_document||originalPurpose;
  const trace=canvasRun?.purpose_trace;
  const revisedPlan=useMemo(()=>frozenPurpose&&revisions?.length?buildRevisedPlan(frozenPurpose,revisions,trace):null,
    [frozenPurpose,revisions,trace]);
  const planDecision=canvasRun?.plan_decision;
  const canSwitchPlan=!!(revisedPlan||planDecision);
  const showingOriginal=canSwitchPlan&&originalPlanRun===canvasRun?.run_id;
  const showingRevision=!!revisedPlan&&!showingOriginal;
  const viewingExecution=!!canvasRun&&!showingOriginal&&(viewingHistory||canSwitchPlan||['QUEUED','RUNNING','PAUSING','PAUSED','WAITING_APPROVAL'].includes(canvasRun.status));
  const editingLocked=pausedDraft?busy||!!pausedEditPending:workflowLocked||viewingHistory||(canSwitchPlan&&!showingOriginal);
  const shownPurpose=showingRevision?revisedPlan.workflow:originalPurpose;
  const progress=displayPurposeProgress(showingOriginal?null:canvasRun);
  const purposeStatus=showingRevision&&progress?revisedPlanProgress(progress,revisedPlan):progress;
  const basePurposeLayout=purposeHistory?run?.editing_layout||{positions:{},viewport:null}:purposeLayout;
  const shownPurposeLayout=showingRevision?revisedPlanLayout(basePurposeLayout,revisedPlan)
    :viewingExecution&&!viewingHistory?{...basePurposeLayout,viewport:null}:basePurposeLayout;
  const pausedOrigin=planDecision&&!showingOriginal?trace?.steps[planDecision.node_id]:undefined;
  const pausedNode=pausedOrigin?.node,pausedStep=pausedOrigin?.step;
  const pausedFocus=useMemo(()=>pausedNode&&pausedStep?{nodeId:pausedNode,stepId:pausedStep}:null,[pausedNode,pausedStep]);
  const purposeCanvasKey=pausedDraft?`paused-edit-${pausedDraft.runId}`:viewingExecution?`execution-${canvasRun.run_id}${showingRevision?'-revised':''}`
    :purposeHistory?`purpose-run-${canvasRun?.run_id}`:fitKey;
  const currentPurposeNode=purposeGraph?.nodes.find(node=>node.id===selected);
  const adoptablePurpose=purposeSuggestion?.workflow?.nodes.find(node=>node.id===purposeSuggestion.node_id);
  const purposePreview=purposeSuggestion?.node_id?{
    nodeId:purposeSuggestion.node_id,candidate:adoptablePurpose?.kind==='purpose'?adoptablePurpose:null,
    issue:purposeSuggestion.issue,suggestionId:purposeSuggestion.suggestion_id,
  }:null;
  const inspectedPurpose=currentPurposeNode?.kind==='purpose'?currentPurposeNode:null;
  const inspectedCandidate=inspectedPurpose?getSubflowCandidate(inspectedPurpose,purposePreview):null;
  const blockedPurposeRun=!!purposePreview?.issue&&purposeGraph?.nodes.some(node=>
    node.id===purposePreview.nodeId&&node.kind==='purpose'&&!node.subflow?.nodes.length);
  const inspectedSubflow=inspectedCandidate?.subflow||inspectedPurpose?.subflow;
  const purposeCapabilities=boot?.purpose_operations?.computer;
  const purposePortOptions={historical:purposeGraph?.schema_version===4,capabilities:purposeCapabilities,
    chooseApplication:chooseDesktopApplication};
  const draftProblem=pausedDraft&&pausedPlan.failure?.location?.length?pausedPlan.failure:null;
  const problemFailure=pausedDraft?draftProblem:!viewingHistory?validationProblem?.failure:null;
  const draftDeliverableIndex=draftProblem?.location?.[0]==='deliverables'?draftProblem.location[1]:null;
  const problem=purposeGraph&&problemFailure?describeValidationProblem(purposeGraph,problemFailure,pausedDraft
    ?typeof draftDeliverableIndex==='number'?purposeGraph.deliverables[draftDeliverableIndex]?.name:undefined
    :validationProblem?.deliverable):null;
  const problemFocus=validationFocus?.canvas===canvasVersion?validationFocus:null;
  const selectedStep=stepSelection?.canvas===canvasVersion&&stepSelection.nodeId===selected&&inspectedPurpose&&
    getVisibleSteps(inspectedPurpose,inspectedSubflow).some(step=>step.id===stepSelection.stepId)?stepSelection:null;
  const nodeProblem=problem?.nodeId===selected&&problem?.stepId===selectedStep?.stepId?problem:null;
  const historyFocus=runFocus?.runId===run?.run_id?runFocus:null;
  const historyProblem=historyFocus?.executionId&&historyFocus.executionId===runIssue?.node_id?historyFocus:null;
  const hasSteps=authored.nodes.length>0;
  const namedWorkflow=!!workspaceFile||name!=='未命名工作流';
  const currentNode=current?.data.spec;
  const selectedTool=currentNode?.tool;
  const SelectedIcon=selectedTool?ICONS[selectedTool]:Target;
  const visibleSuggestion=suggestion&&aiScope&&stable(suggestion.scope)===stable(aiScope)&&canApplySuggestion(suggestion)?suggestion:null;
  const preview=visibleSuggestion?suggestionGraph(visibleSuggestion,displayNodes,edges):null;
  const invalidEdges=edgeProblems(preview&&visibleSuggestion?visibleSuggestion.spec:historyGraph?.spec||spec);
  const previewNodes=preview?.nodes.map(node=>Object.hasOwn(previewMeasurements,node.id)?{...node,measured:previewMeasurements[node.id]}:node);
  const previewReady=!!previewNodes?.every(node=>node.measured?.width&&node.measured.height);
  const drawGraph=viewingHistory?!!(historyGraph?.nodes.length||purposeHistory?.nodes.length):
    hasSteps||!!preview?.nodes.length||!!shownPurpose?.nodes.length;
  const editorToolbar=hasSteps||namedWorkflow||viewingHistory||canUndo||canRedo||!!pausedDraft;
  const historyLocked=editingLocked||!!preview||aiPending||!!purposePending||!!purposeSuggestion?.workflow;
  const suggestedWorkspaceFilename=`${name.replace(/[<>:"/\\|?*]/g,'-').trim().slice(0,74)||'工作流'}${workspaceFile?' 副本':''}.workflow.json`;
  const beginWorkspaceSave=()=>{setSaveDirectory(workspaceDirectory);setWorkspaceSave(true);};
  const createWorkspaceFile=async(directory:string,title:string)=>{
    const path=await createWorkspaceWorkflow(directory,title);
    setCreatingWorkflow(false);
    setWorkspaceRefresh(previous=>previous+1);
    return path;
  };
  const saveWorkspaceFile=async(path:string)=>{
    if(!await saveWorkspaceWorkflow(path))throw new Error('未能另存工作流');
    setWorkspaceRefresh(previous=>previous+1);
  };
  const updateWorkspaceEntry=async(action:WorkspaceEntryAction)=>{
    const change=await changeWorkspaceEntry(action);
    setWorkspaceEntryChange(change);
    return change;
  };
  const showDetails=(next:WorkbenchPanel)=>{
    setPanel(next);
    setDetailsExpanded(true);
    if(window.matchMedia(narrowWindow).matches)setSidebarOpen(false);
  };
  const viewProblem=()=>{
    if(!problem)return;
    if(problem.nodeId){
      if(problem.stepId)selectPurposeStep(problem.nodeId,problem.stepId);
      else selectNode(problem.nodeId);
      if(problem.failure.purpose_code==='PURPOSE_REVIEW_REQUIRED')setReviewSelection({canvas:canvasVersion,nodeId:problem.nodeId});
    }else showDetails('workflow');
    setValidationFocus({canvas:canvasVersion,nodeId:problem.nodeId,stepId:problem.stepId,
      openSteps:problem.steps&&problem.failure.purpose_code!=='PURPOSE_UNEXPANDED'});
  };
  useEffect(()=>{
    if(!problemFocus)return;
    const frame=requestAnimationFrame(()=>{
      const section=detailsPanel.current?.querySelector<HTMLElement>('[role=tabpanel]:not([hidden])');
      const target=section?.querySelector<HTMLElement>('[data-problem-focus]:not(:disabled)')||section;
      const disclosure=target?.closest('details');
      if(disclosure)disclosure.open=true;
      target?.scrollIntoView({block:'nearest'});
      target?.focus({preventScroll:true});
    });
    return ()=>cancelAnimationFrame(frame);
  },[problemFocus]);
  const openSidebar=()=>{
    setSidebarOpen(true);
    if(window.matchMedia(narrowWindow).matches)setDetailsExpanded(false);
  };
  const showProjectFiles=()=>{setAllFilesVisited(true);setAllFiles(true);openSidebar();};
  useEffect(()=>{
    const viewport=window.matchMedia(narrowWindow);
    const resize=(event:MediaQueryListEvent)=>{if(event.matches)setSidebarOpen(false);};
    viewport.addEventListener('change',resize);
    return ()=>viewport.removeEventListener('change',resize);
  },[]);
  useEffect(()=>setDefaultDirectory(workspaceDirectory),[workspaceDirectory,setDefaultDirectory]);
  useEffect(()=>{setWorkspaceRefresh(previous=>previous+1);setHistoryScope('workflow');setDeliverableSource(null);},[workspaceFile]);
  const showDeliverables=()=>{
    setDeliverableSource(null);
    showDetails('workflow');
    requestAnimationFrame(()=>deliverablesView.current?.focus());
  };
  const declareOutput=(source:OutputRef)=>{
    setDeliverableSource(source);
    showDetails('workflow');
  };
  const toggleDetails=()=>{
    if(detailsExpanded)setDetailsExpanded(false);
    else showDetails(panel);
  };
  const toggleFullscreen=()=>{
    if(fullCanvas){
      const previous=earlierLayout.current;
      earlierLayout.current=null;
      if(previous){
        setSidebarOpen(previous.sidebar&&!(previous.details&&window.matchMedia(narrowWindow).matches));
        setDetailsExpanded(previous.details);setPanel(previous.panel);
        restoreViewport.current=previous.viewport;
      }
      setFullCanvas(false);
    }else{
      earlierLayout.current={sidebar:sidebarOpen,details:detailsExpanded,panel,viewport:hasSteps?flow.current?.getViewport()||null:null};
      setSidebarOpen(false);setDetailsExpanded(false);setFullCanvas(true);
    }
  };
  useEffect(()=>{
    const previous=restoreViewport.current;
    if(!previous)return;
    let second=0;
    const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>{
      void flow.current?.setViewport(previous);
      restoreViewport.current=null;
    });});
    return ()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);};
  },[fullCanvas]);
  useEffect(()=>{
    if(!visibleSuggestion||!previewReady)return;
    let second=0;
    const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>void flow.current?.fitView(canvasFit));});
    return ()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);};
  },[visibleSuggestion,previewReady]);

  const closeAuthoring=(restore=true)=>{
    aiRequest.current?.abort();aiRequest.current=null;
    setAiPending(false);setAiFailure(null);setAiScope(null);setSuggestion(null);
    setPreviewMeasurements({});
    const previous=previewViewport.current;
    previewViewport.current=null;
    if(restore&&previous)requestAnimationFrame(()=>void flow.current?.setViewport(previous));
    const trigger=aiTrigger.current;
    aiTrigger.current=null;
    if(restore&&trigger)requestAnimationFrame(()=>{if(trigger.isConnected)trigger.focus();});
  };
  const changeHistory=(direction:'undo'|'redo')=>{
    if(historyLocked||!(direction==='undo'?canUndo:canRedo))return;
    if(pausedDraft){pausedPlan.moveHistory(direction);return;}
    if(aiScope)closeAuthoring();
    const visibleViewport=!fullCanvas&&hasSteps?flow.current?.getViewport():undefined;
    if(direction==='undo')undo(visibleViewport);
    else redo(visibleViewport);
  };
  useEffect(()=>{
    if(desktopMode)return;
    const keyDown=(event:KeyboardEvent)=>{
      if(event.defaultPrevented||event.isComposing)return;
      if(fullCanvas&&event.key==='Escape'&&!document.querySelector(modalSelector)){
        toggleFullscreen();
        return;
      }
      if(!editorToolbar||historyLocked||event.altKey||!(event.ctrlKey||event.metaKey))return;
      const key=event.key.toLowerCase();
      const redoShortcut=(key==='z'&&event.shiftKey)||(key==='y'&&event.ctrlKey&&!event.metaKey&&!event.shiftKey);
      if(key!=='z'&&!redoShortcut)return;
      const target=event.target;
      if(target instanceof Element&&(target.closest('input, textarea, select')||target instanceof HTMLElement&&target.isContentEditable))return;
      if(document.querySelector(modalSelector))return;
      event.preventDefault();
      changeHistory(redoShortcut?'redo':'undo');
    };
    window.addEventListener('keydown',keyDown);
    return ()=>window.removeEventListener('keydown',keyDown);
  });
  useEffect(()=>{
    closeAuthoring(false);
    return ()=>aiRequest.current?.abort();
  },[canvasVersion,workspaceFile]);
  const activateNode=(id:string|null)=>{
    if(aiScope?.kind==='node'&&aiScope.node!==id)closeAuthoring();
    if(id&&id===purposeSuggestion?.node_id)setPurposeReplacePrompt(false);
    setValidationFocus(current=>current?.nodeId===id?current:null);
    setStepSelection(null);
    setReviewSelection(current=>current?.nodeId===id?current:null);
    setSelected(id);
  };
  const selectNode=(id:string)=>{activateNode(id);showDetails('node');};
  const selectPurposeStep=(nodeId:string,stepId:string,reveal=false)=>{
    if(viewingHistory){if(run)setRunFocus({runId:run.run_id,nodeId,stepId});return;}
    if(selected!==nodeId)activateNode(nodeId);
    setStepSelection({canvas:canvasVersion,nodeId,stepId,reveal});
    showDetails('node');
  };
  const reviewPurposeSteps=(nodeId:string,stepId?:string)=>{
    if(stepId)selectPurposeStep(nodeId,stepId);
    else selectNode(nodeId);
    setReviewSelection({canvas:canvasVersion,nodeId});
    requestAnimationFrame(()=>{
      const heading=detailsPanel.current?.querySelector<HTMLElement>('#purpose-review-title');
      heading?.focus({preventScroll:true});
      heading?.scrollIntoView({block:'nearest'});
    });
  };
  const openLibrary=(scope:AuthoringScope=workflowScope)=>{
    setInsertScope(scope);nodeLibrary.current?.showModal();document.getElementById('capability-description')?.focus();
  };
  const startAuthoring=(scope:AuthoringScope)=>{
    if(pausedDraft)return;
    if(purposeGraph){
      if(purposeRequest.current)return;
      if(purposeSuggestion?.workflow){setPurposeReplacePrompt(true);return;}
      setPurposeSource(current=>current?.nodeId===null?current:null);
      setPurposeDraft(true);setPurposeFailure(null);setFailedPurposePlan(null);setPurposeSuggestion(null);
      return;
    }
    const trigger=document.activeElement;
    closeAuthoring(false);setAiScope(scope);
    aiTrigger.current=trigger instanceof HTMLElement?trigger:null;
  };
  const requestSuggestion=async(instruction:string)=>{
    if(!aiScope||aiRequest.current||editingLocked)return;
    const request=new AbortController();
    aiRequest.current=request;
    setAiPending(true);setAiFailure(null);setSuggestion(null);setPreviewMeasurements({});
    try{
      const response=await suggest(instruction,aiScope,request.signal);
      if(request.signal.aborted)return;
      previewViewport.current=hasSteps?flow.current?.getViewport()||null:null;
      setSuggestion(response);
    }catch(error){if(!request.signal.aborted)setAiFailure(errorFailure(error));}
    finally{
      if(aiRequest.current===request){aiRequest.current=null;setAiPending(false);}
    }
  };
  const acceptSuggestion=async()=>{
    if(!visibleSuggestion||aiRequest.current)return;
    const request=new AbortController();
    aiRequest.current=request;
    setAiPending(true);setAiFailure(null);
    try{
      await applySuggestion(visibleSuggestion,request.signal);
      if(!request.signal.aborted)closeAuthoring(false);
    }catch(error){if(!request.signal.aborted)setAiFailure(errorFailure(error));}
    finally{
      if(aiRequest.current===request){aiRequest.current=null;setAiPending(false);}
    }
  };
  function closePurposePlanner(){
    purposeRequest.current?.abort();purposeRequest.current=null;
    purposeAutoRun.current=false;
    setPurposePending(null);setPurposeDraft(false);setPurposeSuggestion(null);setPurposeFailure(null);setFailedPurposePlan(null);
    setPurposeReplacePrompt(false);setPurposeInstruction('');setPurposeSource(null);
  }
  const openPurposeSource=(nodeId:string|null)=>{
    if(editingLocked||purposeRequest.current)return;
    setPurposeSource(current=>current?.nodeId===nodeId?current:{nodeId,value:''});
    if(nodeId)selectNode(nodeId);
    requestAnimationFrame(()=>purposeSourceField.current?.focus());
  };
  const sourceField=purposeSource&&<div className="purpose-source-field">
    <label className="authoring-instruction" htmlFor="purpose-source-url">公开网页地址</label>
    <input ref={purposeSourceField} id="purpose-source-url" type="text" inputMode="url" value={purposeSource.value} maxLength={purposeInstructionLimit}
      placeholder="example.org 或 https://example.org/path" aria-describedby="purpose-source-hint"
      aria-invalid={!!sourceText&&!sourceIsValid||purposeSource.nodeId===null&&draftInstructionTooLong||undefined}
      disabled={editingLocked||!!purposePending}
      onChange={event=>setPurposeSource({...purposeSource,value:event.target.value})}/>
    <p id="purpose-source-hint" className="field-help">{purposeSource.nodeId===null&&draftInstructionTooLong
      ?'指令和来源合计最多 2000 字。':'填写公开域名或 HTTPS 起始地址。域名从 HTTPS 首页开始。'}</p>
  </div>;
  const discardPurpose=(nodeId:string)=>{
    if(purposeSuggestion?.node_id!==nodeId)return;
    const parent=purposeGraph?.nodes.find(node=>node.id===nodeId);
    if(stepSelection?.nodeId===nodeId&&parent?.kind==='purpose'&&
      !parent.subflow?.nodes.some(step=>step.id===stepSelection.stepId))setStepSelection(null);
    closePurposePlanner();
  };
  const showCurrentPurposeSuggestion=()=>{
    setPurposeReplacePrompt(false);
    if(purposeSuggestion?.node_id){
      const nodeId=purposeSuggestion.node_id;
      selectNode(nodeId);
      setValidationFocus({canvas:canvasVersion,nodeId,openSteps:true});
    }
  };
  useEffect(()=>{
    closePurposePlanner();
    return ()=>purposeRequest.current?.abort();
  },[canvasVersion]);
  const plannedNode=purposePending&&purposePending!=='draft'?purposePending:purposeSuggestion?.node_id||failedPurposePlan;
  useEffect(()=>{
    if(plannedNode&&!purposeGraph?.nodes.some(node=>node.id===plannedNode&&node.kind==='purpose'))closePurposePlanner();
  },[plannedNode,purposeGraph]);
  const requestPurposePlan=async(nodeId:string|null,after=false,adoptedSuggestion?:PurposeSuggestion,replan?:string)=>{
    if(purposeRequest.current||(replan?workflowLocked||viewingHistory:editingLocked))return;
    if(purposeSuggestion?.workflow&&purposeSuggestion!==adoptedSuggestion){setPurposeReplacePrompt(true);return;}
    if(!replan&&((purposeSource?.nodeId===nodeId&&!sourceIsValid)||(nodeId===null&&draftInstructionTooLong)))return;
    const instruction=replan??(nodeId?(purposeSource?.nodeId===nodeId?sourceValue:''):draftInstruction);
    if(nodeId){
      const node=purposeGraph?.nodes.find(node=>node.id===nodeId);
      if(node?.kind!=='purpose')return;
      if(!node.purpose.trim()){configurePurposeField(nodeId,'purpose');return;}
      activateNode(nodeId);
      setPurposeDraft(false);
    }
    setPurposeSource(current=>!replan&&current?.nodeId===nodeId?current:null);
    purposeAutoRun.current=after;
    const request=new AbortController();
    purposeRequest.current=request;
    setPurposePending(nodeId||'draft');setPurposeFailure(null);setFailedPurposePlan(null);setPurposeSuggestion(null);
    try{
      if(!boot?.model_configured)throw new Error('尚未配置规划模型。可以展开目的卡手工编辑步骤。');
      const result=await planPurpose(nodeId,instruction,request.signal);
      if(!request.signal.aborted)setPurposeSuggestion(result);
    }catch(error){if(!request.signal.aborted){setPurposeFailure(errorFailure(error));setFailedPurposePlan(nodeId);}}
    finally{
      if(purposeRequest.current===request){purposeRequest.current=null;setPurposePending(null);}
    }
  };
  const preparePurposeRun=async(graph:PurposeWorkflowSpec,adoptedSuggestion?:PurposeSuggestion)=>{
    if(editingLocked||purposeRequest.current||blockedPurposeRun)return;
    const missing=graph.nodes.find(node=>node.kind==='purpose'&&!node.subflow?.nodes.length);
    if(missing){
      await requestPurposePlan(missing.id,true,adoptedSuggestion);
      return;
    }
    const checked=await validate();
    if(!checked)return;
    if(checked.ai_planned||checked.browser_urls?.length||checked.computer_steps?.length||checked.content_processing||checked.browser_collection)setPurposeGrant(checked);
    else{showDetails('run');void execute({},checked);}
  };
  const acceptPurpose=async(nodeId:string|null,andRun=false,layout?:SubflowLayout)=>{
    if(!purposeSuggestion?.workflow||purposeSuggestion.node_id!==nodeId||purposeSuggestion.issue||purposeRequest.current)return;
    const request=new AbortController();
    purposeRequest.current=request;
    setPurposePending(purposeSuggestion.node_id||'draft');
    setPurposeFailure(null);
    let adopted:PurposeWorkflowSpec|null=null;
    try{adopted=await adoptPurpose(purposeSuggestion,request.signal,layout);}
    catch(error){
      if(!request.signal.aborted){
        const failure=errorFailure(error);
        if(failure.code===PURPOSE_SUGGESTION_STALE){
          setPurposeSuggestion(null);
          setFailedPurposePlan(purposeSuggestion.node_id);
          setPurposeReplacePrompt(false);
        }
        const retry=!['WORKFLOW_FILE_CHANGED','WORKFLOW_FILE_BUSY',PURPOSE_SUGGESTION_STALE].includes(failure.code);
        setPurposeFailure(retry?{...failure,next_step:'核对保存失败原因后，再次采用当前建议。'}:failure);
      }
    }
    finally{if(purposeRequest.current===request){purposeRequest.current=null;setPurposePending(null);}}
    if(adopted&&!request.signal.aborted){
      closePurposePlanner();
      if(andRun)await preparePurposeRun(adopted,purposeSuggestion);
    }
  };
  const editPurposeNode=(node:PurposeGraphNode,group?:string)=>{
    changePurpose(graph=>{
      const next=replaceGraphNode(graph,node);
      return node.kind==='content'?{...next,bindings:next.bindings.filter(({target})=>target.node!==node.id||target.input in node.inputs)}:next;
    },group);
  };
  const configurePurposeField=(nodeId:string,section:'purpose'|'inputs',input?:string)=>{
    selectNode(nodeId);
    setValidationFocus(null);
    requestAnimationFrame(()=>{
      const group=detailsPanel.current?.querySelector<HTMLElement>(`[data-purpose-config="${section}"]`);
      const disclosure=group?.closest('details');
      if(disclosure)disclosure.open=true;
      const entry=input?Array.from(group?.querySelectorAll<HTMLElement>('[data-purpose-config-input]')||[])
        .find(element=>element.dataset.purposeConfigInput===input):undefined;
      const materials=entry?.querySelector<HTMLElement>('[data-purpose-material]');
      const controls=Array.from((materials||entry||group)?.querySelectorAll<HTMLInputElement|HTMLTextAreaElement|HTMLSelectElement>(
        'textarea:enabled, input:enabled, select:enabled')||[]);
      const target=controls.find(control=>!control.value.trim())||controls[0]||group;
      target?.scrollIntoView({block:'nearest'});
      target?.focus({preventScroll:true});
    });
  };
  const selectPurposeMaterial=(id:string,issue:PurposePlanningIssue)=>{
    const node=purposeGraph?.nodes.find(item=>item.id===id);
    if(node?.kind!=='purpose'||editingLocked)return;
    let input=issue.input;
    if(!input||!Object.hasOwn(node.inputs,input)){
      input=nextName('material',Object.keys(node.inputs));
      editPurposeNode({...node,inputs:{...node.inputs,[input]:{kind:issue.kind||'file',...(issue.label?{label:issue.label}:{})}}});
      setPurposeSuggestion(current=>current?.issue?.code==='missing_material'&&current.node_id===id
        ?{...current,issue:{...current.issue,input}}:current);
    }
    configurePurposeField(id,'inputs',input);
  };
  const changePurposeInput=(node:string,input:string,choice:PurposeInputChoice)=>{
    changePurpose(graph=>choice&&'binding'in choice?bindInput(graph,choice.binding):disconnectInput(graph,{node,input}));
  };
  const appendPurposeNode=(node:PurposeGraphNode,insert=purposeInsert)=>{
    if(!purposeGraph||editingLocked)return;
    if(insert.parent){
      const parent=purposeGraph.nodes.find(item=>item.id===insert.parent);
      if(parent?.kind!=='purpose'||node.kind==='purpose')return;
      const candidate=getSubflowCandidate(parent,purposePreview);
      const subflow=candidate?.subflow||parent.subflow||emptyPurposeSubflow();
      const updated={...subflow,nodes:[...subflow.nodes,node]};
      if(candidate)changePurposePreview(parent.id,updated);
      else editPurposeNode({...parent,subflow:updated});
      selectPurposeStep(parent.id,node.id);
    }else{
      let order=purposeGraph.order;
      if(insert.source){
        order=[...order.filter(edge=>edge.source!==insert.source||edge.target!==insert.target),{source:insert.source,target:node.id}];
        if(insert.target)order.push({source:node.id,target:insert.target});
      }
      changePurpose({...purposeGraph,nodes:[...purposeGraph.nodes,node],order});
      if(node.kind==='purpose'&&!node.purpose.trim())configurePurposeField(node.id,'purpose');
      else selectNode(node.id);
    }
  };
  const reviewOpenForNode=reviewSelection?.canvas===canvasVersion&&reviewSelection.nodeId===inspectedPurpose?.id&&
    !!inspectedPurpose?.subflow?.nodes.length&&!inspectedCandidate&&stable(inspectedPurpose.review)!==stable(buildPurposeReview(inspectedPurpose));
  const reviewDetails=reviewOpenForNode&&inspectedPurpose?purposeReviewDetails(inspectedPurpose):null;
  const changePurposePreview=(id:string,subflow:PurposeSubflow)=>{
    setPurposeSuggestion(current=>{
      if(current?.node_id!==id||!current.workflow)return current;
      return {...current,workflow:{...current.workflow,nodes:current.workflow.nodes.map(node=>node.id===id&&node.kind==='purpose'?{...node,subflow}:node)}};
    });
  };
  const measurePreview=(changes:NodeChange<FlowNode>[])=>{
    const measured=changes.flatMap(change=>change.type==='dimensions'&&change.dimensions?[[change.id,change.dimensions]]:[]);
    if(measured.length)setPreviewMeasurements(previous=>({...previous,...Object.fromEntries(measured)}));
  };
  const showGoal=(id:string|null)=>{
    if(!id)return;
    setSelected(id);showDetails('node');
    requestAnimationFrame(()=>{
      document.querySelector<HTMLTextAreaElement>('#workbench-panel-node textarea')?.focus();
    });
  };
  useEffect(()=>()=>purposeFilePick.current?.abort(),[fitKey,editingLocked,pausedDraft?.runId]);
  const attachWorkspaceFile=async(path:string,target?:string,position?:XYPosition,field?:string,parentId?:string,inline=false)=>{
    if(purposeGraph){
      if(editingLocked||draftPreview||purposePending||purposeSuggestion?.workflow)return;
      const destination=resolveFileTarget(purposeGraph,target,field,parentId);
      if(destination.needsPort){
        if(!destination.parent&&destination.node)selectNode(destination.node.id);
        setPurposeFailure(errorFailure('请将项目文件拖到具体的文件输入端口，或在节点配置中选择文件。'));
        return;
      }
      purposeFilePick.current?.abort();
      const request=new AbortController();
      purposeFilePick.current=request;
      setPurposeFailure(null);
      try{
        const file=await readWorkspaceFileReference(path,request.signal,destination.image?'image':undefined);
        if(request.signal.aborted)return;
        let chosen:string|undefined;
        const changed=changePurpose(graph=>{
          const {workflow,selected}=applyFileBinding(graph,destination,file);
          chosen=selected;
          return workflow;
        });
        if(changed&&chosen){
          if(inline)activateNode(chosen);
          else selectNode(chosen);
        }
      }catch(error){if(!request.signal.aborted)setPurposeFailure(errorFailure(error));}
      finally{if(purposeFilePick.current===request)purposeFilePick.current=null;}
      return;
    }
    closeAuthoring();showGoal(bindWorkspaceFile(path,target,position));
  };
  const startTask=async()=>{
    if(!editorToolbar||await newTask()){
      setPanel('workflow');setDetailsExpanded(false);
      if(window.matchMedia(narrowWindow).matches)setSidebarOpen(false);
      requestAnimationFrame(()=>addButton.current?.focus());
    }
  };
  const openWorkspaceFile=async(path:string)=>{
    await openWorkspaceWorkflow(path);
    setPanel('workflow');
    if(window.matchMedia(narrowWindow).matches)setSidebarOpen(false);
  };
  const selectRun=(id:string)=>{if(id&&!pausedDraft){showDetails('run');void loadRun(id);}};
  const startPausedEdit=()=>{
    if(!pausedPlan.start())return;
    closePurposePlanner();closeAuthoring(false);reportError('');
    inspectCurrentRun();setOriginalPlanRun(null);setPausedSelection(run?.purpose_document?.nodes[0]?.id??null);
    setValidationFocus(null);setStepSelection(null);setReviewSelection(null);setDeliverableSource(null);
    showDetails('node');
    requestAnimationFrame(()=>pausedPlanHeading.current?.focus({preventScroll:true}));
  };
  const cancelPausedEdit=()=>{
    pausedPlan.discard();
    setStepSelection(null);setReviewSelection(null);setValidationFocus(null);setDeliverableSource(null);
    showDetails('run');
    requestAnimationFrame(()=>runStatusStrip.current?.focus({preventScroll:true}));
  };
  const continueEditedRun=async()=>{
    const checkpoint=await pausedPlan.apply();
    if(!checkpoint)return;
    setStepSelection(null);setReviewSelection(null);setValidationFocus(null);setDeliverableSource(null);
    showDetails('run');
    await resume(undefined,checkpoint);
  };
  const openLinkedRun=(id:string)=>{
    selectRun(id);
    requestAnimationFrame(()=>detailsPanel.current?.querySelector<HTMLButtonElement>('#workbench-tab-run')?.focus());
  };
  const openRunReview=()=>{
    showDetails('run');
    requestAnimationFrame(()=>{
      runReviewHeading.current?.scrollIntoView({block:'nearest'});
      runReviewHeading.current?.focus({preventScroll:true});
    });
  };
  const modelRetryBinding=modelContinuationKind==='unknown'&&run
    ?stable([run.run_id,run.version,run.checkpoint_id,run.runtime?.model_calls]):null;
  const submitModelContinuation=()=>{
    if(!continueModel||busy)return;
    showDetails('run');
    requestAnimationFrame(()=>{
      runStatusStrip.current?.scrollIntoView({block:'nearest'});
      runStatusStrip.current?.focus({preventScroll:true});
    });
    void continueModel();
  };
  const continueVisibleRun=()=>{
    if(busy)return;
    if(modelRetryBinding)setModelRetryPrompt(modelRetryBinding);
    else submitModelContinuation();
  };
  const takeAction=(action:()=>void)=>{workflowActions.current?.close();action();};
  const focusNode=(id:string)=>{
    if(!viewingHistory)selectNode(run?.purpose_trace?.steps[id]?.node||id);
    if(!purposeGraph)void flow.current?.fitView({nodes:[{id}],padding:0.35,maxZoom:1,duration:150});
  };
  const focusRunStep=(id:string)=>{
    if(!run?.purpose_document){focusNode(id);return;}
    const added=run.plan_revisions?.find(change=>!change.superseded&&change.added_steps.includes(id));
    const step=run.purpose_trace?.steps[added?.node_id??id];
    if(pausedDraft){
      if(step?.step)selectPurposeStep(step.node,step.step,true);
      else selectNode(step?.node||id);
      return;
    }
    setOriginalPlanRun(null);
    setRunFocus({runId:run.run_id,executionId:id,nodeId:added&&!step?.step?'runtime:'+id:step?.node||id,
      stepId:added&&step?.step?'runtime:'+id:step?.step});
    if(!viewingHistory)selectRun(run.run_id);
  };
  const runId=run?.run_id;
  useEffect(()=>{if(run?.status==='SUCCEEDED')setWorkspaceRefresh(previous=>previous+1);},[runId,run?.status]);
  useEffect(()=>{if(!runIssue?.node_id)return;const timer=setTimeout(()=>void flow.current?.fitView({padding:0.12,maxZoom:1}),120);return()=>clearTimeout(timer);},[runIssue?.code,runIssue?.node_id]);
  const applicationLayout=nodes.some(node=>node.data.spec.tool&&/^(app|browser|excel|word)\./.test(node.data.spec.tool))||!!run?.desktop_preview;
  const modelIssue=modelRunFailure(run);
  const showRunProblem=!!modelIssue||!!run?.plan_decision||(run?.status==='NEEDS_REVIEW'&&!run.format_retired);
  const runStatus=run?displayRunStatus(run.status,modelIssue?.kind):'';
  const runPurposeProgress=displayPurposeProgress(run)?.purposes;
  const runWorkflow=run?.workflow||spec;
  const editorIssue=(showRunProblem&&issue?.code==='NEEDS_REVIEW'?null:issue)
    ||(!showRunProblem&&!purposeGraph&&!viewingHistory&&!applicationLayout&&!run?.format_retired?runIssue:null);
  const authoringBlank=!hasSteps&&(namedWorkflow||viewingHistory);
  const insertionActions=!preview&&!editingLocked&&nodes.length<12?{
    tails:new Set(nodes.filter(node=>!edges.some(edge=>edge.source===node.id)).map(node=>node.id)),open:openLibrary,
  }:null;
  if(desktopMode)return <DesktopWorkflow workspaceKey={boot?.workspace_key||'default'} model={boot?.model||'gpt-6.1-sol'}
    requireApplication={boot?.workflow_schema_version===5} onBack={()=>setDesktopMode(false)}/>;
  const addedTopLevelSteps=run?.plan_revisions?.flatMap(revision=>
    revision.superseded||run.purpose_trace?.steps[revision.node_id]?.step?[]:revision.added_steps)??[];
  const businessStates=run?.business_agents
    ?[...Object.values(run.business_agents).map(agent=>agent.status),...addedTopLevelSteps.map(id=>run.nodes[id]||'PENDING')]
    :Object.values(run?.nodes||{});
  const completed=businessStates.filter(state=>state==='SUCCEEDED').length;
  const runNodeCount=businessStates.length;
  const fileName=workspaceFile?.split('/').at(-1)?.replace(/\.workflow\.json$/i,'');
  const shownName=purposeHistory?.name||historyGraph?.name||(viewingHistory&&run?.workflow?.name)||
    (name==='未命名工作流'&&fileName?fileName:name);
  const shownViewport=historyGraph?.viewport||(!viewingHistory?viewport:null);
  const canPause=!!run&&backgroundRun&&run.status==='RUNNING';
  const canCancel=!!run&&!pausedDraft&&backgroundRun&&['QUEUED','RUNNING','PAUSING','PAUSED','CANCELLING','WAITING_APPROVAL','INTERRUPTED'].includes(run.status);
  const canResume=!!run&&!pausedDraft&&!modelIssue&&!run.plan_decision&&!['COMPUTER_LIST_FOCUS_UNCONFIRMED','COMPUTER_TARGET_UNRESOLVED'].includes(run.failure?.code || '')
    &&['FAILED','PAUSED','INTERRUPTED'].includes(run.status)&&run.checkpoint_id&&backgroundRun;
  const canEditPausedRun=canResume&&run?.status==='PAUSED'&&run.purpose_document?.schema_version===5;
  const deliveryPanel=!run?.format_retired&&<WorkflowDeliveryPanel key={(viewingHistory?run?.workflow_id:workflowId)||'unbound'}
    workflowId={(viewingHistory?run?.workflow_id:workflowId)||undefined} history={history} run={run} active={detailsExpanded&&panel==='run'}/>;
  const linkedApproval=activeFileRun?.status==='WAITING_APPROVAL'&&backgroundRun&&!!run?.pending_approval;
  const missingSteps=nodeProblem?.failure.purpose_code==='PURPOSE_UNEXPANDED';
  const reviewSteps=nodeProblem?.failure.purpose_code==='PURPOSE_REVIEW_REQUIRED';
  const detailsToggle=<button className="button secondary canvas-details-toggle" type="button" aria-label="流程详情"
    aria-expanded={detailsExpanded} aria-controls="workbench-details" title={detailsExpanded?'收起流程详情':'展开流程详情'} onClick={toggleDetails}>
    {detailsExpanded?<PanelRightClose size={16} aria-hidden="true"/>:<PanelRightOpen size={16} aria-hidden="true"/>}
    <span>流程详情</span>
  </button>;
  const viewActions=<div className="canvas-view-actions">
    {!editorToolbar&&detailsToggle}
    {(namedWorkflow||hasSteps||fullCanvas)&&<button className="icon-button" type="button" aria-label={fullCanvas?'退出全屏':'全屏画布'} title={fullCanvas?'退出全屏':'全屏画布'} onClick={toggleFullscreen}>
      {fullCanvas?<Minimize size={17}/>:<Maximize size={17}/>}
    </button>}
    {!pausedDraft&&<button className="icon-button" type="button" aria-label="更多操作" title="更多操作" aria-haspopup="dialog" onClick={()=>workflowActions.current?.showModal()}><MoreHorizontal size={19}/></button>}
  </div>;
  return <div className={`app-shell studio-shell${detailsExpanded?'':' studio-context-collapsed'}${sidebarOpen?' sidebar-open':' sidebar-collapsed'}${fullCanvas?' studio-canvas-full':''}`}
    onPointerDownCapture={e=>noteActivity(e.target)} onKeyDownCapture={e=>noteActivity(e.target)} onWheelCapture={e=>noteActivity(e.target)}>
    <header className="topbar">
      <button className="icon-button sidebar-toggle" aria-label="项目侧栏" aria-expanded={sidebarOpen} aria-controls="studio-sidebar" onClick={()=>sidebarOpen?setSidebarOpen(false):openSidebar()}><PanelLeft size={18}/></button>
      <div className="studio-brand"><span className="brand-mark"><Workflow size={20} aria-hidden="true"/></span><span className="brand">Flow<span>Craft</span></span></div>
      <nav className="studio-nav" aria-label="工作台导航">
        <span className="studio-nav-current" aria-current="page">工作流</span>
        <button className="button secondary" disabled={!boot||busy||!!pausedDraft} onClick={()=>setDesktopMode(true)}>桌面工作流</button>
      </nav>
      <div className="top-right">
        <SystemApps ready={!!boot}/>
        <span className="local-badge" data-connected={!!boot}><i/>{boot?'本地已连接':issue?'连接失败':'连接中…'}</span>
      </div>
    </header>
    <main className="workspace-grid">
      <aside id="studio-sidebar" className="left-panel" aria-label="工作流与任务" hidden={!sidebarOpen}>
        <button className="new-task-button" onClick={()=>void startTask()} disabled={busy||!boot||!!pausedDraft}><Plus size={17}/>新任务</button>
        <ProjectTree boot={boot} bootFailed={!!issue} canCreate={!!boot&&!busy&&!pausedDraft}
          onNavigate={()=>pausedDraft?Promise.resolve(false):flushWorkspace()}
          onSelectRoot={()=>setWorkspaceRootSelection(value=>value+1)}
          onCreate={()=>{setAllFiles(false);setCreatingWorkflow(true);}} onRefresh={()=>setWorkspaceRefresh(previous=>previous+1)}>
          {boot&&<>
            <div className="project-file-mode"><button type="button" className="button secondary" aria-pressed={allFiles}
              onClick={()=>{if(allFiles)setAllFiles(false);else showProjectFiles();}}><FolderOpen size={14}/>{allFiles?'仅工作流':'全部文件'}</button></div>
            <div hidden={allFiles}><WorkspaceBrowser inline="workflows" open root={boot.workspace} rootSelectionKey={workspaceRootSelection}
              onDirectoryChange={allFiles?undefined:setWorkspaceDirectory} currentWorkflow={workspaceFile}
              refreshKey={workspaceRefresh} onCreateWorkflow={creatingWorkflow?createWorkspaceFile:undefined}
              entryChange={workspaceEntryChange} onChangeEntry={boot.workspace_entry_actions&&!creatingWorkflow&&!pausedDraft?updateWorkspaceEntry:undefined}
              onOpenWorkflow={pausedDraft?undefined:openWorkspaceFile}/></div>
            {allFilesVisited&&<div hidden={!allFiles}><WorkspaceBrowser inline="directory" open root={boot.workspace}
              rootSelectionKey={workspaceRootSelection} refreshKey={workspaceRefresh} entryChange={workspaceEntryChange}
              currentWorkflow={workspaceFile} onDirectoryChange={allFiles?setWorkspaceDirectory:undefined}
              onChangeEntry={boot.workspace_entry_actions&&!pausedDraft?updateWorkspaceEntry:undefined} onOpenWorkflow={pausedDraft?undefined:openWorkspaceFile}
              onUseInput={historyLocked?undefined:path=>void attachWorkspaceFile(path,purposeGraph?selected||undefined:current?.id)}/></div>}
          </>}
        </ProjectTree>
      </aside>
      <section className="center-panel" data-edit-area>
        {editorToolbar&&<div className="canvas-toolbar">
          <div className="workflow-title">
            <h1 title={historyGraph?shownName:workspaceFile||shownName}>{shownName}</h1>
            {!viewingHistory&&!pausedDraft&&saveState!=='idle'&&<span className="file-save-state" role="status" data-testid="file-sync" data-state={saveState}>{saveLabels[saveState]}</span>}
          </div>
          {viewActions}
          <div className="toolbar-actions">
            {!viewingHistory&&<>
              {hasSteps&&<button className="icon-button" type="button" aria-label="管理交付物" title="交付物"
                onClick={showDeliverables}><PackageCheck size={17}/></button>}
              <div className="studio-history-actions" role="group" aria-label="编辑历史">
                <button className="icon-button" type="button" aria-label="撤销" aria-keyshortcuts="Control+Z Meta+Z" title="撤销（Ctrl/⌘+Z）"
                  disabled={historyLocked||!canUndo} onClick={()=>changeHistory('undo')}><Undo2 size={16}/></button>
                <button className="icon-button" type="button" aria-label="重做" aria-keyshortcuts="Control+Y Control+Shift+Z Meta+Shift+Z" title="重做（Ctrl+Y 或 Ctrl/⌘+Shift+Z）"
                  disabled={historyLocked||!canRedo} onClick={()=>changeHistory('redo')}><Redo2 size={16}/></button>
              </div>
              {!pausedDraft&&<button className={`button ${validation?'secondary':'primary'}`} ref={validateButton} onClick={validate} disabled={editingLocked||!!preview||!hasSteps}>
                {checking?<LoaderCircle size={14} className="spin"/>:<ShieldCheck size={14}/>} {checking?'校验中…':'校验'}
              </button>}
              {!pausedDraft&&purposeGraph&&hasSteps&&<button className="button secondary" type="button" aria-haspopup="dialog"
                disabled={historyLocked||blockedPurposeRun} onClick={async()=>{
                  const checked=await validate();
                  if(checked)setPurposeGrant(checked);
                }}>查看计划</button>}
            </>}
            <div className="canvas-run-actions">
              {!pausedDraft&&(viewingHistory?<button type="button" className="button secondary" onClick={()=>{
                setOriginalPlanRun(currentPurposeRun?.run_id??null);returnToFile();
              }}>{workspaceFile?'返回当前文件':'返回工作台'}</button>:<button
                type="button" className={`button ${validation||purposeGraph?'primary':'secondary'}`} onClick={()=>{
                  if(purposeGraph){void preparePurposeRun(purposeGraph);return;}
                  if(!validation)return;
                  if(hasGoal||browserUrls.length)setGrantVersion(validation.version);
                  else{showDetails('run');void execute();}
                }} disabled={editingLocked||!!preview||(purposeGraph?!hasSteps||!!purposePending||!!purposeSuggestion?.workflow||blockedPurposeRun:!validation)}>
                {running?<LoaderCircle size={14} className="spin"/>:<Play size={14}/>} {running?'正在启动…':currentRun?'再次执行':'执行'}
              </button>)}
              {detailsToggle}
            </div>
          </div>
          {problem&&<div className="canvas-validation-problem">
            <span role="alert" data-testid="validation-problem"><AlertTriangle size={15} aria-hidden="true"/>{problem.message}</span>
            <button type="button" className="button secondary" onClick={viewProblem}>查看问题</button>
          </div>}
        </div>}
        <div className="studio-announcement" role="status">{!editorIssue&&!run&&notice}</div>
        {!run&&!pausedDraft&&<RecoverableRuns history={history} busy={busy}
          onSelect={id=>{setHistoryScope('project');selectRun(id);}}
          onShowAll={()=>{setHistoryScope('project');showDetails('run');}}/>}
        {pausedDraft&&run&&<section className="paused-plan-edit" aria-labelledby="paused-plan-title"
          aria-busy={!!pausedEditPending}>
          <header>
            <div><h2 id="paused-plan-title" ref={pausedPlanHeading} tabIndex={-1}>编辑暂停的计划</h2><p>修改会应用到本次运行。</p></div>
            <div className="paused-plan-actions">
              <button type="button" className="button secondary" disabled={!!pausedEditPending} onClick={cancelPausedEdit}>取消编辑</button>
              <button type="button" className={`button ${pausedImpact?'secondary':'primary'}`} disabled={!!pausedEditPending}
                onClick={()=>void pausedPlan.check()}>{pausedEditPending==='preview'?'正在检查…':'检查修改影响'}</button>
              {pausedImpact&&<button type="button" className="button primary" disabled={!!pausedEditPending}
                onClick={()=>void continueEditedRun()}>{pausedEditPending==='apply'?'正在应用…':'按新计划继续'}</button>}
            </div>
          </header>
          {pausedPlan.failure&&!draftProblem&&<FailurePanel failure={pausedPlan.failure} alert/>}
          {pausedImpact&&<PausedPlanImpact run={run} workflow={pausedDraft.workflow} preview={pausedImpact}/>}
        </section>}
        {drawGraph&&shownPurpose&&!pausedDraft&&<div className="purpose-execution-legend" role="region" aria-label="画布计划与进度">
          <strong>{draftPreview?'计划预览':showingOriginal?'原计划':canvasRun?'执行计划':'原计划'}</strong>
          {progress&&<ul aria-label="节点状态图例">
            <li><i className="completed" aria-hidden="true"/>已完成</li>
            <li><i className="running" aria-hidden="true"/>执行中</li>
            <li><i className="pending" aria-hidden="true"/>待执行</li>
          </ul>}
          {planDecision&&<button type="button" className="button secondary" aria-controls="workbench-panel-run" onClick={openRunReview}>
            <i className="review" aria-hidden="true"/>已暂停 · 查看调整
          </button>}
          {canSwitchPlan&&canvasRun&&<button type="button" className="button secondary" onClick={()=>
            setOriginalPlanRun(showingOriginal?null:canvasRun.run_id)}>
            {showingOriginal?'查看执行计划':revisedPlan?`修订 ${revisions?.at(-1)?.revision} · 查看原计划`:'查看原计划'}
          </button>}
        </div>}
        {saveError&&!pausedDraft&&<section className="file-save-error" aria-label="保存工作流失败"><FailurePanel failure={saveError} alert/>
          <div><button type="button" className="button secondary" onClick={()=>void retryWorkspaceSave()}>重试保存</button>
            <button type="button" className="button secondary" onClick={beginWorkspaceSave}>另存为</button></div>
        </section>}
        {activeFileRun&&workflowLocked&&!inspectingRun&&!pausedDraft&&<div className="workflow-run-lock">
          <span id="workflow-run-lock-message" role="status">关联运行{STATUS[activeFileRun.status]||'未完成'}，暂时无法编辑。</span>
          <button type="button" className="button secondary" aria-controls="workbench-panel-run" aria-describedby="workflow-run-lock-message"
            disabled={busy} onClick={()=>openLinkedRun(activeFileRun.run_id)}>{linkedApproval?'查看待审批操作':'查看关联运行'}</button>
        </div>}
        {showRunProblem&&!planDecision&&!viewingHistory&&!activeFileRun&&(!detailsExpanded||panel!=='run')&&<div className="workflow-run-lock" role="region" aria-label="最近一次运行">
          <span id="run-problem-message" role="status">{modelRetryBinding?'模型请求结果尚未确认，可以重新生成这一步的结果。'
            :continueModel?'模型请求未发出，可以从停止的步骤继续。'
            :modelIssue?.kind==='outcome_unknown'?'这次运行暂时没有可用的继续操作。'
            :modelIssue?`最近一次运行的 ${modelIssue.title}。`:run?.plan_decision?'运行计划需要你的决定。':'最近一次运行需要核对。'}</span>
          {continueModel&&<button type="button" className="button primary" aria-controls={modelRetryBinding?undefined:'workbench-panel-run'}
            aria-haspopup={modelRetryBinding?'dialog':undefined} aria-describedby="run-problem-message" disabled={busy}
            onClick={continueVisibleRun}>{modelRetryBinding?'重新生成并继续':'继续此运行'}</button>}
          <button type="button" className="button secondary" aria-controls="workbench-panel-run" onClick={openRunReview}>{modelIssue?'查看运行结果':'前往核对'}</button>
        </div>}
        {editorIssue&&<FailurePanel failure={editorIssue} alert onSelectNode={focusNode}/>}
        {purposeSuggestion?.alternative&&!viewingHistory&&<section className="authoring-panel" aria-label="可选步骤">
          <label><input type="checkbox" checked={!!purposeSuggestion.includesOptionalSteps} disabled={!!purposePending}
            onChange={()=>setPurposeSuggestion(current=>{
              if(!current?.alternative||!current.workflow||!current.suggestion_id)return current;
              const other=current.alternative;
              return {...current,workflow:other.workflow,suggestion_id:other.suggestion_id,
                includesOptionalSteps:!current.includesOptionalSteps,
                alternative:{...other,workflow:current.workflow,suggestion_id:current.suggestion_id}};
            })}/> 包含额外的模型或界面步骤</label>
          <p>以下步骤位于已声明的交付和核验流程之外，勾选后可在画布中查看并采用。</p>
          <ul>{purposeSuggestion.alternative.steps.map(step=><li key={step}>{step}</li>)}</ul>
        </section>}
        {aiScope&&<LegacyAuthoringPanel key={stable(aiScope)} scope={aiScope} workflow={spec} configured={!!boot?.model_configured} busy={aiPending}
          suggestion={suggestion} stale={!!suggestion&&!visibleSuggestion} failure={aiFailure}
          onSubmit={instruction=>void requestSuggestion(instruction)} onDismiss={closeAuthoring} onApply={()=>void acceptSuggestion()}/>}
        {purposeDraft&&!viewingHistory&&<section className="authoring-panel" aria-label={draftPreview?'建议预览':'用 AI 生成'}>
          <header><h2><Sparkles size={15}/>{draftPreview?'建议预览':'用 AI 生成'}</h2>
            <button className="icon-button" type="button" aria-label="关闭 AI 编辑" onClick={closePurposePlanner}><X size={17}/></button>
          </header>
          {draftPreview?<div className="authoring-review">
            <button type="button" className="button secondary" onClick={closePurposePlanner}>放弃建议</button>
            <button type="button" className="button primary" disabled={!!purposePending} onClick={()=>void acceptPurpose(null)}>采用建议</button>
          </div>:<form onSubmit={event=>{event.preventDefault();void requestPurposePlan(null);}}>
            <label className="authoring-instruction" htmlFor="purpose-instruction">AI 编辑指令</label>
            <textarea id="purpose-instruction" autoFocus maxLength={purposeInstructionLimit} value={purposeInstruction}
              onChange={event=>setPurposeInstruction(event.target.value)} placeholder="描述材料和要交付的结果"/>
            {draftIssue&&<PurposePlanningFeedback issue={draftIssue} onAddSource={!editingLocked&&!purposePending?()=>openPurposeSource(null):undefined}
              onConfigureApplication={!editingLocked&&!purposePending?applicationId=>setDesktopSetup({applicationId}):undefined}/>}
            {purposeSource?.nodeId===null&&sourceField}
            <div className="authoring-review"><button className="button primary" disabled={editingLocked||!!purposePending||
              !boot?.model_configured||purposeInstruction.trim().length<2||draftInstructionTooLong||purposeSource?.nodeId===null&&!sourceIsValid}>
              {draftIssue||purposeFailure?'重新生成':'生成初稿'}
            </button></div>
          </form>}
        </section>}
        {purposePending&&purposePending!=='draft'&&!purposeSuggestion&&!viewingHistory&&<div className="workflow-run-lock">
          <span role="status">正在编排目的卡步骤…</span>
          <button type="button" className="button secondary" onClick={closePurposePlanner}>取消规划</button>
        </div>}
        {purposeReplacePrompt&&purposeSuggestion?.workflow&&!viewingHistory&&<div className="workflow-run-lock">
          <span role="status">请先采用或放弃现有建议，再生成新建议。</span>
          <button type="button" className="button secondary" onClick={showCurrentPurposeSuggestion}>查看现有建议</button>
        </div>}
        {purposeFailure&&!viewingHistory&&(!plannedNode||plannedNode===selected)&&<FailurePanel failure={purposeFailure} alert/>}
        <div className={drawGraph?'canvas':`task-home${authoringBlank?' authoring-blank':''}`} data-testid="workflow-canvas"
          onDragOver={event=>{
            if(!editingLocked&&!preview&&event.dataTransfer.types.includes(workspaceDragType)){
              event.preventDefault();event.dataTransfer.dropEffect='copy';
            }
          }} onDrop={event=>{
            if(editingLocked||preview||!event.dataTransfer.types.includes(workspaceDragType))return;
            event.preventDefault();
            const path=event.dataTransfer.getData(workspaceDragType);
            if(!path||path.includes('\\')||path.split('/').some(part=>['','..','.'].includes(part)))return;
            const element=event.target instanceof Element?event.target:null;
            const card=element?.closest<HTMLElement>('[data-purpose-graph-node]');
            const field=element?.closest<HTMLElement>('[data-purpose-input]')?.dataset.purposeInput;
            const target=card?.dataset.purposeGraphNode||element?.closest<HTMLElement>('[data-node-id]')?.dataset.nodeId;
            const position=hasSteps?flow.current?.screenToFlowPosition({x:event.clientX,y:event.clientY}):undefined;
            void attachWorkspaceFile(path,target,position,field,card?.dataset.purposeParent);
          }}>
          {!editorToolbar&&viewActions}
          {drawGraph&&shownPurpose?<>
            <PurposeCanvas key={purposeCanvasKey} workflow={shownPurpose}
              layout={shownPurposeLayout}
              onPickFile={historyLocked?undefined:(node,parent)=>{
                setReadTarget({node,parent});readFileDialog.current?.showModal();
              }}
              selected={viewingHistory||showingRevision?historyFocus?.nodeId:selected}
              selectedStep={viewingHistory||showingRevision?null:selectedStep}
              onSelectStep={showingRevision?undefined:selectPurposeStep} onReview={reviewPurposeSteps}
              problem={viewingHistory?historyProblem:problem}
              focus={viewingHistory?historyFocus||pausedFocus:problemFocus||pausedFocus}
              onSelect={id=>{if(!viewingHistory&&!showingRevision){if(id)selectNode(id);else activateNode(null);}}}
              onChange={changePurpose} readOnly={editingLocked||!!draftPreview}
              onPositionsChange={movePurposeNodes} onSubflowLayoutChange={movePurposeSubflow}
              onViewportChange={fullCanvas||viewingExecution?undefined:movePurposeViewport}
              statuses={purposeStatus} revisedParents={showingRevision?revisedPlan.revisedParents:undefined}
              capabilities={purposeCapabilities} preview={viewingHistory?null:purposePreview}
              planning={viewingHistory?null:purposePending} requestFailure={viewingHistory?null:failedPurposePlan}
              onDeliverable={historyLocked?undefined:declareOutput}
              onInsert={(source,target)=>{openLibrary();setPurposeInsert({source,target});}}
              onStepAdd={parent=>{openLibrary();setPurposeInsert({parent});}}
              onPlan={pausedDraft?undefined:id=>void requestPurposePlan(id)} onMissingMaterial={selectPurposeMaterial}
              onAddSource={openPurposeSource}
              onConfigureApplication={applicationId=>setDesktopSetup({applicationId})}
              onConfigurePurpose={id=>configurePurposeField(id,'purpose')}
              onDiscard={discardPurpose} onAdopt={(id,layout)=>void acceptPurpose(id,false,layout)}
              onAdoptAndRun={purposeAutoRun.current?(id,layout)=>void acceptPurpose(id,true,layout):undefined}
              onPreviewChange={changePurposePreview}/>
            {!viewingHistory&&!draftPreview&&!(canSwitchPlan&&!showingOriginal)&&<div className="studio-canvas-actions" role="group" aria-label="画布操作">
              <button ref={addButton} className="button secondary" type="button" disabled={editingLocked||!boot||authored.nodes.length>=12}
                aria-haspopup="dialog" onClick={()=>{setPurposeInsert({});openLibrary();}}><Plus size={15}/>添加节点</button>
            </div>}
          </>:drawGraph?<>
            <InsertionActions.Provider value={insertionActions}>
              <ReactFlow<FlowNode,FlowEdge> key={viewingHistory?`run-${runId}`:fitKey} onInit={instance=>{flow.current=instance;}}
                nodes={historyGraph?.nodes||previewNodes||displayNodes} edges={(historyGraph?.edges||preview?.edges||edges).map(edge=>{
                  const problem=invalidEdges.get(edgeKey(edge));
                  return {...edge,type:'authoring',data:{...edge.data,problem}};
                })}
                nodeTypes={nodeTypes} edgeTypes={edgeTypes}
                onNodesChange={viewingHistory?undefined:preview?measurePreview:onNodesChange} onEdgesChange={preview||viewingHistory?undefined:onEdgesChange}
                onConnect={viewingHistory?undefined:onConnect} onDelete={preview||viewingHistory?undefined:onDelete}
                onNodeClick={(_,node)=>{if(!preview&&!viewingHistory)selectNode(node.id);}} onPaneClick={()=>{if(!preview&&!viewingHistory)activateNode(null);}}
                nodesDraggable={!editingLocked&&!preview} nodesConnectable={!editingLocked&&!preview} elementsSelectable={!preview&&!viewingHistory}
                edgesReconnectable={false} deleteKeyCode={editingLocked||preview?null:['Backspace','Delete']}
                fitView={!shownViewport} defaultViewport={shownViewport||undefined}
                onMoveStart={(event,view)=>onViewportStart(fullCanvas||preview||viewingHistory?null:event,view)}
                onMoveEnd={(event,view)=>onViewportEnd(fullCanvas||preview||viewingHistory?null:event,view)}
                fitViewOptions={canvasFit} minZoom={0.3} maxZoom={1.5} defaultEdgeOptions={{type:'smoothstep',style:{stroke:'#98a2b3',strokeWidth:1.7}}}>
                <Background gap={20} size={1} color="#d0d5dd"/><Controls showInteractive={false}/>
              </ReactFlow>
            </InsertionActions.Provider>
            {!preview&&!viewingHistory&&<div className="studio-canvas-actions" role="group" aria-label="画布操作">
              <button ref={addButton} className="button secondary" type="button" disabled={editingLocked||!boot||nodes.length>=12}
                aria-haspopup="dialog" onClick={()=>openLibrary()}><Plus size={15}/>添加节点</button>
              <button className="button secondary" type="button" title="为当前工作流生成修改建议" aria-expanded={aiScope?.kind==='workflow'}
                disabled={editingLocked||!boot} onClick={()=>startAuthoring(workflowScope)}><Sparkles size={15}/>用 AI 生成</button>
            </div>}
          </>:<section className={authoringBlank?'empty-document':'task-home-content'}>
            <div className="home-symbol" aria-hidden="true"><Workflow size={27}/></div>
            <h1>{authoringBlank?shownName:'开始新任务'}</h1>
            {!viewingHistory&&<><div className="empty-document-actions">
              <button className="button primary" type="button" disabled={editingLocked||!boot} onClick={()=>{
                if(purposeGraph)appendPurposeNode(newPurposeNode(nextName('purpose',purposeGraph.nodes.map(node=>node.id))),{});
                else{closeAuthoring();showGoal(addGoal());}
              }}><Target size={16}/>动手创作</button>
              {!pausedDraft&&<button className="button secondary" type="button" disabled={editingLocked||!boot} onClick={()=>startAuthoring(workflowScope)}><Sparkles size={16}/>用 AI 生成</button>}
            </div>
            <div className="empty-document-resources">
              <button ref={addButton} className="button secondary" type="button" disabled={editingLocked||!boot} aria-haspopup="dialog" onClick={()=>{setPurposeInsert({});openLibrary();}}><Plus size={15}/>添加节点</button>
              <button className="button secondary" type="button" disabled={!boot} onClick={showProjectFiles}><FolderOpen size={15}/>{authoringBlank?'使用项目文件':'查看项目文件'}</button>
            </div></>}
          </section>}
        </div>
      </section>
      <aside className="studio-context" id="workbench-details" ref={detailsPanel} aria-label="流程详情" hidden={!detailsExpanded}>
        <WorkbenchTabs active={panel} onChange={setPanel}/>
        <div id="workbench-panel-workflow" className="inspector workflow-settings" role="tabpanel" aria-labelledby="workbench-tab-workflow" hidden={panel!=='workflow'} tabIndex={-1} data-edit-area>
          <label className="parameter"><span>工作流名称</span>
            <input aria-label="工作流名称" aria-description={!pausedDraft?workspaceFile||undefined:undefined} value={name} maxLength={120} onChange={event=>{
              const value=event.target.value;
              if(pausedDraft)pausedPlan.change(workflow=>({...workflow,name:value}),'workflow-name');
              else changeName(value);
            }} onBlur={pausedDraft?pausedPlan.finishGroup:flushEdits} disabled={editingLocked||!editorToolbar}/>
          </label>
          <WorkflowDeliverables workflow={authored} locked={historyLocked} view={deliverablesView} source={deliverableSource}
            capabilities={purposeCapabilities} problem={problem?.location[0]==='deliverables'?problem:undefined}
            onSourceChange={setDeliverableSource} onChange={update=>{
              if(purposeGraph)changePurpose({...purposeGraph,deliverables:update(purposeGraph.deliverables)});
              else changeDeliverables(update);
            }}/>
        </div>
        <div id="workbench-panel-run" className="results-panel" role="tabpanel" aria-labelledby="workbench-tab-run" hidden={panel!=='run'}>
          <RunHistorySelector history={history} workflowId={workflowId} scope={historyScope} selected={runId}
            disabled={busy||!!pausedDraft} onScope={setHistoryScope} onSelect={selectRun} onRefresh={()=>void refreshHistory()}/>
        {run&&<div className="studio-run-strip" ref={runStatusStrip} tabIndex={-1} aria-live="polite">
          <span className={`run-status ${runStatus.toLowerCase()}`}>{modelContinuePending?'正在继续…':STATUS[runStatus]||runStatus}</span>
          <span className="studio-progress"><progress max={Math.max(runNodeCount,1)} value={completed} aria-label="已完成节点"/>{completed}/{runNodeCount} 节点</span>
          {['RUNNING','PAUSING'].includes(run.status)&&run.content_model_progress&&<span className="studio-progress">
            {run.content_model_progress==='generating'?'AI 正在生成结果':'AI 已接收材料'}
          </span>}
          {canPause&&<button type="button" className="button secondary" disabled={busy||cancelPending} onClick={()=>void pause()}>
            {pausePending?<LoaderCircle size={14} className="spin"/>:<Pause size={14}/>} {pausePending?'正在提交…':'暂停运行'}
          </button>}
          {canCancel&&<button type="button" className="button secondary" disabled={busy||cancelPending||run.status==='CANCELLING'} onClick={cancel}>{cancelPending?<LoaderCircle size={14} className="spin"/>:<X size={14}/>}取消运行</button>}
          {run.status==='WAITING_APPROVAL'&&run.pending_approval&&backgroundRun&&<button className="button approval-review" disabled={busy} onClick={()=>setReviewOpen(true)}><ShieldCheck size={14}/>审阅覆盖操作</button>}
          {canEditPausedRun&&<button type="button" className="button secondary" disabled={busy||cancelPending} onClick={startPausedEdit}>编辑计划</button>}
          {canResume&&<button type="button" className={`button ${run.status==='PAUSED'?'primary':'secondary'}`} disabled={busy||cancelPending} onClick={()=>void resume()}>
            {run.status==='PAUSED'?<Play size={14}/>:<RotateCcw size={14}/>}
            {run.status==='PAUSED'?'继续运行':run.browser_collection_progress&&run.failure?.node_id&&run.browser_collection_progress[run.failure.node_id]?'继续采集':'从检查点恢复'}</button>}
        </div>}
        {run?.status==='PAUSING'&&<p className="run-pause-note" role="status">当前步骤到达安全停止的位置后，运行会暂停并保存进度。</p>}
        {run?.status==='PAUSED'&&!pausedDraft&&<p className="run-pause-note">运行进度已保存。{canEditPausedRun?'可以编辑计划或继续运行。':canResume?'可以继续运行。':null}</p>}
        {run?.browser_collection_progress&&Object.entries(run.browser_collection_progress).map(([step, collection])=><div key={step} className="intermediate-files">
          {run.browser_collection?.mode==='public_interactive'&&<p>获准在独立浏览器中进行动态网页搜索</p>}
          <p role="status">已核实 {collection.collected} 条记录{collection.end==='exhausted'?' · 已到列表末尾':collection.end==='ordered_prefix'?' · 已核实连续名次':` · 上限 ${collection.limit} 条`}
            {!!collection.missing&&` · ${collection.missing} 个字段未公开`}</p>
          {collection.stop&&<p>{collection.stop}</p>}
          {collection.landed_url&&<p>实际入口 <code>{collection.landed_url}</code></p>}
          {collection.last_observed&&<p>最后观察 <code>{collection.last_observed.url}</code></p>}
          {collection.search_filled&&<p>已输入并读回核实关键词</p>}
          {collection.search_submitted_url?<p>已提交只读搜索 <code>{collection.search_submitted_url}</code></p>
            :collection.search_offered&&<p>已观察到可用的只读搜索入口</p>}
          {collection.search_result_url&&<p>已核实搜索结果页 <code>{collection.search_result_url}</code></p>}
          {collection.search_detail&&<p>已打开并核实详情 <strong>{collection.search_detail.title}</strong> <code>{collection.search_detail.url}</code></p>}
          {collection.browser_closed===true&&<p>已确认浏览器会话关闭</p>}
          {collection.completion?.evidence&&<p>末页证据 {collection.completion.evidence}</p>}
          {collection.completion?.rank_by&&<p>排名证据 {collection.completion.rank_by} · {collection.completion.rank_direction==='asc'?'升序':'降序'} · 前 {collection.completion.rank_count} 名</p>}
          {!!collection.records?.length&&<details><summary>{collection.collected>collection.records.length
            ?`预览前 ${collection.records.length} 条已核实记录`:'查看已核实的记录'}</summary><ul className="authorization-urls">
            {collection.records.map((record,index)=><li key={index}>
              <strong>{Object.entries(record.values).map(([column,value])=>`${column} ${value??'未公开'}`).join(' · ')}</strong>
              <br/>{record.url}</li>)}
          </ul></details>}
          {run.partial_sample_nodes?.includes(step)&&<PartialSampleDownload key={run.run_id} runId={run.run_id} step={step}/>}
        </div>)}
        {run&&<BrowserCollectionHistory run={run} visible={panel==='run'&&detailsExpanded}/>}
        {run&&backgroundRun&&<BackgroundApproval run={run}/>}
        {modelContinueIssue&&<p className="error-note" role="alert">{modelContinueIssue.message}</p>}

          {run&&showRunProblem&&<>
            <RunReviewPanel run={run} heading={runReviewHeading} hasResults={hasCompletedRunOutputs(run,runWorkflow)}
              busy={busy} continuing={modelContinuePending} onContinue={continueModel&&continueVisibleRun}
              onChoose={backgroundRun&&run.checkpoint_id&&!run.format_retired?choice=>{
                setOriginalPlanRun(null);void resume(choice);
              }:undefined}
              retryUnknown={!!modelRetryBinding}
              onLocateStep={run.purpose_document||(viewingHistory?historyGraph?.nodes:nodes)?.some(node=>node.id===runIssue?.node_id)
                ?focusRunStep:undefined}/>
            <RunOutputs run={run} workflow={runWorkflow} history={history} completedOnly onOpenRun={openLinkedRun}/>
          </>}
          {runIssue&&!showRunProblem&&<FailurePanel failure={runIssue} onSelectNode={focusRunStep}/>}
          {run&&backgroundRun&&currentPurposeRun?.run_id===run.run_id&&!viewingHistory&&!workflowLocked&&
            !purposePending&&!purposeSuggestion&&!purposeDraft&&
            <ReplanStep key={run.run_id+run.checkpoint_id} run={run} configured={!!boot?.model_configured}
              onEdit={(nodeId,stepId)=>{
                setOriginalPlanRun(run.run_id);
                if(stepId)selectPurposeStep(nodeId,stepId,true);
                else selectNode(nodeId);
                setValidationFocus({canvas:canvasVersion,nodeId,stepId,openSteps:!!stepId});
              }}
              onPlan={(nodeId,instruction)=>{
                setOriginalPlanRun(run.run_id);
                selectNode(nodeId);
                setValidationFocus({canvas:canvasVersion,nodeId,openSteps:true});
                void requestPurposePlan(nodeId,false,undefined,instruction);
              }}/>}
          {run&&<PlanRevisionHistory run={run}/>}
          {run?.purpose_document&&run.schedule?.length&&!run.format_retired?
            <ExecutionPlan workflow={run.purpose_document} schedule={run.schedule} trace={run.purpose_trace}
              run={run} onLocate={focusRunStep}/>:null}
          {showRunProblem?<details key={runId} className="intermediate-files"><summary>交付记录</summary>{deliveryPanel}</details>:deliveryPanel}

          {run?.current_action&&['RUNNING','PAUSING','CANCELLING'].includes(run.status)&&<div className="current-desktop-action" aria-live="polite"><LoaderCircle size={14} className="spin"/><strong>{run.current_action.action}</strong><span>{run.current_action.application} · {resolveRunStep(run,run.current_action.node)?.label || '当前步骤'} · {run.current_action.step}/{run.current_action.total}</span></div>}
          {run?.status==='REJECTED'&&!runIssue&&<p className="error-note">操作已被阻止。</p>}
          {run?.archive_declined&&<p className="studio-meta">已拒绝使用备用归档。已核验记录仍可下载。</p>}
          {run&&!backgroundRun&&<p className="desktop-preview-note">此运行只有历史执行记录。核对原产物与操作结果后，可创建新的后台运行。</p>}
          {backgroundRun&&run?.status==='WAITING_APPROVAL'&&<p className="approval-note"><ShieldCheck size={14}/> {run.pending_approval?.capability==='calendar.submit'?'日历提交正在等待批准。':'操作正在等待批准。'}</p>}
          {run?.purpose_document&&<section className="studio-run-outputs" aria-label="目的节点进度">
            <h3>{run.business_agents?'业务节点进度':'目的节点进度'}</h3>
            {run.purpose_document.nodes.flatMap(card=>{
              const agent=run.business_agents?.[card.id];
              const details=agent&&<BusinessAgentDetails run={run} node={card} agent={agent}
                editable={!historyLocked&&!viewingHistory&&currentPurposeRun?.run_id===run.run_id?purposeGraph:null}
                onAdopt={(graph,stepId)=>{
                  if(!changePurpose(graph))return;
                  const step=run.purpose_trace?.steps[stepId]?.step;
                  if(step&&card.kind==='purpose')selectPurposeStep(card.id,step,true);
                  else selectNode(card.id);
                }}/>;
              if(card.kind!=='purpose')return agent?[<details key={card.id} className="node-verification">
                <summary>{purposeNodeTitle(card)} · {STATUS[agent.status]||agent.status}</summary>{details}
              </details>]:[];
              const status=runPurposeProgress?.[card.id];
              const modelStep=!!modelIssue&&run.purpose_trace?.steps[modelIssue.node_id]?.node===card.id;
              const pendingLabel=modelStep?'尚无依据':'待核对';
              const trace=run.purpose_trace?.purposes[card.id];
              const sourceLabel=(source:OutputRef)=>{
                const stepId=run.purpose_trace?.steps[source.node]?.step;
                const step=card.subflow?.nodes.find(node=>node.id===stepId);
                if(!step)return '步骤结果';
                const port=purposeOutputs(step,{historical:run.purpose_document?.schema_version===4,capabilities:purposeCapabilities})
                  .find(port=>port.name===source.output);
                return port?`${purposeNodeTitle(step)} · ${port.label}`:purposeNodeTitle(step);
              };
              const availableEvidence=Object.entries(trace?.evidence||{}).filter(([,source])=>
                run.nodes[source.node]==='SUCCEEDED'&&Object.hasOwn(run.outputs[source.node]||{},source.output));
              return [<details key={card.id} className="node-verification">
                <summary>{card.name} · {STATUS[status?.status||'PENDING']||status?.status}</summary>
                {details}
                <ul>{card.subflow?.nodes.map(step=><li key={step.id}>{purposeNodeTitle(step)} · {STATUS[status?.steps[step.id]||'PENDING']||status?.steps[step.id]}</li>)}</ul>
                {!!status?.unverified_completion?.length&&<ul aria-label={modelStep?'尚无依据的完成条件':'待核对的完成条件'}>
                  {status.unverified_completion.map(id=><li key={id}>{pendingLabel} · {card.completion[id]||'完成条件'}</li>)}
                </ul>}
                {!!availableEvidence.length&&<dl className="studio-file-digests" aria-label="可核对的完成依据">
                  {availableEvidence.map(([id,source])=><div key={id}><dt>{card.completion[id]||'完成条件'}</dt>
                    <dd>可在 {sourceLabel(source)} 的结果中核对</dd></div>)}
                </dl>}
                {status?.status==='SUCCEEDED'&&!!Object.keys(trace?.outputs||{}).length&&<dl className="studio-file-digests">
                  {Object.entries(trace!.outputs).map(([port,source])=><div key={port}>
                    <dt>{purposeOutputs(card).find(output=>output.name===port)?.label||'交付结果'}</dt><dd>来源 {sourceLabel(source)}</dd></div>)}
                </dl>}
              </details>];
            })}
          </section>}
          {run&&!run.format_retired&&!showRunProblem&&<RunOutputs run={run} workflow={runWorkflow} history={history} onOpenRun={openLinkedRun}/>}
          {run&&backgroundRun&&<BackgroundEvidence run={run} nodeId={current?.id}/>}
          {run&&<DesktopPreview run={run}/>}
          {run ? <details className="studio-run-technical" data-testid="run-technical">
            <summary><span>版本与核验详情</span><ChevronRight size={15}/></summary>
            {run.runtime&&<div className="runtime-usage" data-testid="run-execution-mode">{backgroundRun?'后台运行':run.runtime.execution==='legacy'?'历史执行设置（已停用）':'历史执行方式未记录'} · {run.runtime.actions} 个节点 · {run.runtime.model_calls} 条模型调用记录 · {run.runtime.tokens_charged} tokens（含未确认预留）</div>}
            <div className="run-meta">
              <span>版本 <code>{run.version.slice(0,8)}</code></span>
              <span>执行编号 <code title={run.run_id}>{run.run_id.slice(0,8)}</code></span>
              {run.editing&&<span>语义编辑 {run.editing.metrics.semantic_actions}</span>}
            </div>
            <ExecutionRoutes run={run}/>
            {!!resultEntries.length&&<dl className="studio-file-digests">
              {resultEntries.map(({id,output})=><div key={id}><dt>{id} · SHA-256</dt><dd><code>{output.sha256}</code></dd></div>)}
            </dl>}
          </details> : <p className="results-empty"><Circle size={12}/> 执行后可查看节点状态和产物。</p>}
        </div>
        <div id="workbench-panel-node" className="inspector" role="tabpanel" aria-labelledby="workbench-tab-node" hidden={panel!=='node'} tabIndex={-1} data-edit-area>
        {purposeGraph?<><PurposeNodeSelect nodes={purposeGraph.nodes} preview={purposePreview} nodeId={selected} stepId={selectedStep?.stepId}
          onSelect={(node,step)=>{
            setValidationFocus(null);
            if(node&&step)selectPurposeStep(node,step,true);
            else activateNode(node);
          }}/>
        {pausedDraft&&currentPurposeNode&&!selectedStep&&<button type="button" className="button secondary"
          disabled={editingLocked} onClick={()=>{
            const {id}=currentPurposeNode;
            if(changePurpose(graph=>({...withoutGraphNode(graph,id),
              deliverables:graph.deliverables.filter(item=>item.source.node!==id)})))activateNode(null);
          }}><Trash2 size={15}/>移除节点</button>}
        {currentPurposeNode&&(currentPurposeNode.kind==='purpose'
          ?<>
            {!selectedStep&&purposeSource?.nodeId===currentPurposeNode.id&&(purposePreview?.issue?.action==='add_source'||
              purposePending===currentPurposeNode.id||failedPurposePlan===currentPurposeNode.id)&&<form
              aria-label="补充目的卡来源" className="purpose-source-form"
              onSubmit={event=>{event.preventDefault();void requestPurposePlan(currentPurposeNode.id,purposeAutoRun.current);}}>
              {sourceField}
              <button type="submit" className="button secondary" disabled={editingLocked||!!purposePending||!sourceIsValid||!currentPurposeNode.purpose.trim()}>
                <Sparkles size={14}/>重新生成
              </button>
            </form>}
            {reviewDetails&&<section className="purpose-review-panel" aria-labelledby="purpose-review-title">
              <h3 id="purpose-review-title" tabIndex={-1}>核对步骤</h3>
              {nodeProblem?.steps&&<p>{nodeProblem.inlineMessage}</p>}
              {!currentPurposeNode.review?<p>请核对当前目的和执行步骤。</p>:<dl className="purpose-field-diff">
                {reviewDetails.changes.map((change,index)=><div key={index}>
                  <dt>{change.label}</dt><dd><del>{change.before||'空'}</del><ins>{change.after||'空'}</ins></dd>
                </div>)}
              </dl>}
              <button type="button" className="button secondary" data-problem-focus disabled={editingLocked||!!purposePending}
                onClick={()=>editPurposeNode({...currentPurposeNode,review:buildPurposeReview(currentPurposeNode)})}>
                <Check size={14}/>确认现有步骤
              </button>
            </section>}
            {!selectedStep&&<PurposeNodeSettings key={`purpose:${currentPurposeNode.id}`} node={currentPurposeNode} graph={purposeGraph} readOnly={editingLocked}
              materialInput={purposePreview?.nodeId===currentPurposeNode.id&&purposePreview.issue?.code==='missing_material'?purposePreview.issue.input:undefined}
              portOptions={purposePortOptions} problem={nodeProblem&&!nodeProblem.steps?{...nodeProblem,message:nodeProblem.inlineMessage}:undefined}
              onInputSource={(input,choice)=>changePurposeInput(currentPurposeNode.id,input,choice)}
              onChange={node=>editPurposeNode(node,'purpose-fields')}/>}
            {selectedStep&&<button type="button" className="button secondary" onClick={()=>selectNode(currentPurposeNode.id)}>查看目的配置</button>}
            {inspectedSubflow&&<PurposeSubflowInspector key={`steps:${currentPurposeNode.id}:${inspectedCandidate?'candidate':'adopted'}`}
              node={inspectedCandidate||currentPurposeNode} outerGraph={purposeGraph} subflow={inspectedSubflow}
              baseline={inspectedCandidate?currentPurposeNode.subflow:undefined} selected={selectedStep?.stepId}
              readOnly={editingLocked||purposePending===currentPurposeNode.id} portOptions={purposePortOptions}
              problem={selectedStep&&nodeProblem?{...nodeProblem,message:nodeProblem.inlineMessage}:undefined}
              onRemove={()=>setStepSelection(null)} onChange={(subflow,fieldEdit)=>{
                if(inspectedCandidate)changePurposePreview(currentPurposeNode.id,subflow);
                else editPurposeNode({...currentPurposeNode,subflow},fieldEdit?'purpose-fields':undefined);
              }}/>}
            {nodeProblem?.steps&&!reviewDetails&&<section className="purpose-steps-problem" aria-labelledby="purpose-steps-problem-title"
              aria-describedby="purpose-steps-problem-message" data-problem-focus={!missingSteps&&!reviewSteps||undefined} tabIndex={-1}>
              <h3 id="purpose-steps-problem-title">执行步骤（{currentPurposeNode.subflow?.nodes.length||0}）</h3>
              <p id="purpose-steps-problem-message">
                {missingSteps&&currentPurposeNode.subflow?.nodes.length
                  ?'步骤已编辑，请重新校验。':nodeProblem.inlineMessage}
              </p>
              {(missingSteps||reviewSteps)&&<div>
                {!purposePreview?.issue&&!failedPurposePlan&&<button type="button" className="button secondary"
                  disabled={editingLocked||!!purposePending||!currentPurposeNode.purpose.trim()}
                  onClick={()=>void requestPurposePlan(currentPurposeNode.id)}>
                  <Sparkles size={14}/>{currentPurposeNode.subflow?.nodes.length?'重新规划':'AI 生成步骤'}
                </button>}
                {missingSteps&&<button type="button" className="button secondary" data-problem-focus aria-describedby="purpose-steps-problem-message"
                  disabled={editingLocked||!!purposePending||(currentPurposeNode.subflow?.nodes.length||0)>=12} onClick={()=>{
                    setValidationFocus({canvas:canvasVersion,nodeId:currentPurposeNode.id,openSteps:true});
                    openLibrary();setPurposeInsert({parent:currentPurposeNode.id});
                  }}><Plus size={14}/>手工添加步骤</button>}
              </div>}
            </section>}
          </>
          :<PurposeOperationSettings key={currentPurposeNode.id} node={currentPurposeNode} graph={purposeGraph} readOnly={editingLocked}
            portOptions={purposePortOptions} problem={nodeProblem?{...nodeProblem,message:nodeProblem.inlineMessage}:undefined}
            onInputSource={(input,choice)=>changePurposeInput(currentPurposeNode.id,input,choice)}
            onChange={node=>editPurposeNode(node,'purpose-fields')}/>)}
        </>:<>
        {!!nodes.length&&<label className="studio-node-select">选择节点<select value={current?.id||''} onChange={event=>activateNode(event.target.value||null)}><option value="">选择一个节点</option>{nodes.map(node=><option key={node.id} value={node.id}>{workflowNodeTitle(node.data.spec)} · {node.id}</option>)}</select></label>}
        {currentNode?<><div className="selected-heading">
          <span className={`task-icon ${selectedTool?.split('.')[1]||'goal'}`}><SelectedIcon size={20}/></span>
          <div><h2>{workflowNodeTitle(currentNode)}</h2><code>{currentNode.id}</code></div>
          <div className="inspector-actions">
            <button className="icon-button" type="button" aria-label="用 AI 修改所选节点" title="用 AI 修改所选节点"
              disabled={editingLocked} onClick={()=>startAuthoring({kind:'node',node:currentNode.id})}><Sparkles size={16}/></button>
            <button className="icon-button delete-button" onClick={removeNode} disabled={editingLocked} aria-label="删除所选节点"><Trash2 size={16}/></button>
          </div>
        </div>
          {isGoalNode(currentNode)?<GoalParameters key={currentNode.id} goal={currentNode} workflow={spec} locked={editingLocked} onChange={changeGoal} onBlur={flushEdits}
              columnsFor={columnsFor} history={history}
              onDeliver={historyLocked?undefined:output=>declareOutput({node:currentNode.id,output})}/>:
            <><p className="inspector-description">{TOOLS[currentNode.tool].description}</p>
              <div className="inspector-section-label">输入参数</div>
              <FixedNodeParameters key={currentNode.id} current={currentNode} workflow={spec} locked={editingLocked}
                invalidField={editorIssue?.node_id===currentNode.id?editorIssue.field:undefined} onChange={changeInput} onBlur={flushEdits}
                onDeliver={historyLocked?undefined:()=>declareOutput({node:currentNode.id,output:'path'})}/>
            </>}
          <div className="inspector-section-label">上游依赖 <span>{edges.filter(e=>e.target===currentNode.id).length}</span></div><div className="dependency-list">{edges.filter(e=>e.target===currentNode.id).map(e=><div key={e.id}><ArrowDown size={12}/><code>{e.source}</code><button disabled={editingLocked} aria-label={`删除依赖 ${e.source} 到 ${e.target}`} onClick={()=>removeDependency(e.id)}><X size={12}/></button></div>)}{!edges.some(e=>e.target===currentNode.id)&&<p>无上游依赖</p>}</div>
        </>:<div className="inspector-empty"><ScanLine size={22}/><h3>选择一个节点</h3><p>查看和调整输入、输出与依赖。</p></div>}
        </>}
        </div>
      </aside>
    </main>
    <WorkspaceBrowser open={workspaceSave} root={boot?.workspace||''} initialDirectory={saveDirectory} initialFilename={suggestedWorkspaceFilename}
      onClose={()=>setWorkspaceSave(false)} onSaveWorkflow={saveWorkspaceFile}/>
    {reviewOpen&&run&&backgroundRun&&<ApprovalDialog run={run} busy={busy} onDecide={decide} onClose={()=>setReviewOpen(false)}/>}
    {modelRetryPrompt&&modelRetryPrompt===modelRetryBinding&&<UnknownModelRetryDialog busy={busy}
      onClose={()=>setModelRetryPrompt(null)} onConfirm={()=>{
        setModelRetryPrompt(null);
        submitModelContinuation();
      }}/>}
    {grantVersion&&<RunAuthorizationDialog hasGoal={hasGoal} browserUrls={browserUrls} modelConfigured={!!boot?.model_configured} version={grantVersion} onClose={()=>setGrantVersion(null)} onExecute={authorization=>{
      setGrantVersion(null);
      if(validation?.version===grantVersion){showDetails('run');void execute(authorization);}
    }}/>}
    {purposeGrant&&purposeGraph&&<RunAuthorizationDialog hasGoal={false} plan={{workflow:purposeGraph,checked:purposeGrant}}
      browserUrls={purposeGrant.browser_urls||[]} browserSites={purposeGrant.browser_sites} computerSteps={purposeGrant.computer_steps}
      contentProcessing={purposeGrant.content_processing} browserCollection={purposeGrant.browser_collection} webModelConsent={purposeGrant.web_model_consent}
      modelConfigured={!!boot?.model_configured} version={purposeGrant.version} onClose={()=>setPurposeGrant(null)} onExecute={authorization=>{
        const checked=purposeGrant;setPurposeGrant(null);
        showDetails('run');void execute(authorization,checked);
      }}/>}
    <input type="file" accept=".json,application/json" hidden ref={fileInput} onChange={e=>void importFile(e.target.files?.[0])}/>

    <dialog className="studio-layer-dialog operation-file-dialog" ref={readFileDialog} aria-labelledby="operation-file-title"
      onClose={()=>setReadTarget(null)}>
      <header><h2 id="operation-file-title">选择来源文件</h2>
        <button type="button" className="icon-button" aria-label="关闭文件选择" onClick={()=>readFileDialog.current?.close()}><X size={18}/></button>
      </header>
      {readTarget&&boot&&<WorkspaceBrowser inline="directory" open root={boot.workspace}
        onUseInput={path=>{
          readFileDialog.current?.close();
          void attachWorkspaceFile(path,readTarget.node,undefined,'path',readTarget.parent,true);
        }}/>}
    </dialog>
    <dialog className="studio-layer-dialog studio-library-dialog" ref={nodeLibrary} aria-labelledby="studio-library-title" data-edit-area>
      <header><h2 id="studio-library-title">节点库</h2><button className="icon-button" type="button" aria-label="关闭节点库" onClick={()=>nodeLibrary.current?.close()}><X size={20}/></button></header>
      <div className="studio-layer-body">
        {purposeGraph?<PurposeLibrary nested={!!purposeInsert.parent} disabled={editingLocked||!boot}
          available={boot?.purpose_operations?.tools||{}} capabilities={boot?.purpose_operations?.computer||[]}
          contentAvailable={!!boot?.purpose_operations?.content}
          onChooseApplication={()=>chooseDesktopApplication()}
          onSelect={choice=>{
            const parent=purposeGraph.nodes.find(node=>node.id===purposeInsert.parent);
            const local=parent?.kind==='purpose'?(getSubflowCandidate(parent,purposePreview)?.subflow||parent.subflow)?.nodes||[]:purposeGraph.nodes;
            if(local.length>=12)return;
            const used=local.map(node=>node.id);
            nodeLibrary.current?.close();
            if('purpose'in choice)appendPurposeNode(newPurposeNode(nextName('purpose',used),choice.purpose));
            else if('content'in choice)appendPurposeNode(newContentOperation(nextName('content',used)));
            else if('computer'in choice)appendPurposeNode({id:nextName('computer',used),kind:'computer',capability:choice.computer?.id||'',
              task:'',inputs:{},output:{kind:choice.computer?.output_kind||'file',format:choice.computer?.format}});
            else appendPurposeNode({id:nextName(choice.tool.split('.')[1],used),tool:choice.tool,
              inputs:choice.tool==='data.transform'?{rules:'{}'}:{}});
          }}/>:<>
        {insertScope.kind!=='workflow'&&<p className="library-scope">{scopeLabel(insertScope,spec)}</p>}
        {insertScope.kind!=='workflow'&&<div className="library-authoring">
          <button className="button secondary" type="button" disabled={editingLocked||!boot} onClick={()=>{
            nodeLibrary.current?.close();startAuthoring(insertScope);
          }}><Sparkles size={15}/>{insertScope.kind==='append'?'让 AI 续写':'让 AI 在此插入'}</button>
        </div>}
        <LegacyNodeLibrary disabled={editingLocked||!boot||nodes.length>=12} onAddGoal={seed=>{
          nodeLibrary.current?.close();closeAuthoring();showGoal(addGoal(insertScope,seed));
          if(insertScope.kind!=='workflow')requestAnimationFrame(()=>void flow.current?.fitView(canvasFit));
        }} onAdd={tool=>{
          nodeLibrary.current?.close();closeAuthoring();
          const id=addNode(tool,insertScope);
          if(id){
            showDetails('node');requestAnimationFrame(()=>addButton.current?.focus());
            if(insertScope.kind!=='workflow')requestAnimationFrame(()=>void flow.current?.fitView(canvasFit));
          }
        }}/>
        </>}
      </div>
    </dialog>
    {desktopSetup&&<DesktopEnvironmentDialog onClose={()=>setDesktopSetup(null)} onCatalog={updateDesktopCatalog}
      initialApplication={desktopSetup.applicationId} onSelected={desktopSetup.onSelected}/>}
    <dialog className="studio-layer-dialog studio-actions-dialog" ref={workflowActions} aria-labelledby="studio-actions-title" data-edit-area>
      <header><h2 id="studio-actions-title">工作流管理</h2><button className="icon-button" type="button" aria-label="关闭工作流管理" onClick={()=>workflowActions.current?.close()}><X size={20}/></button></header>
      <div className="studio-layer-body">
        {workspaceFile&&<p className="studio-document-path"><FileText size={15}/><span>{workspaceFile}</span></p>}
        <div className="studio-file-actions" aria-label="工作流文件">
          <button className="button secondary" disabled={editingLocked} onClick={()=>takeAction(()=>fileInput.current?.click())}><Upload size={16}/>导入工作流</button>
          <button className="button secondary" disabled={!editorToolbar||busy} onClick={()=>takeAction(save)}><Download size={16}/>导出工作流</button>
          <button className="button secondary" disabled={editingLocked||!boot||!editorToolbar} onClick={()=>takeAction(beginWorkspaceSave)}><FolderOpen size={16}/>另存为</button>
        </div>
      </div>
    </dialog>
  </div>;
}
