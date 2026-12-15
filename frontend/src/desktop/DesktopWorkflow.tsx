import {useEffect, useRef, useState} from 'react';
import {ReactFlow, Background, Controls, Handle, Position, addEdge, useEdgesState, useNodesState} from '@xyflow/react';
import type {Connection, Edge, Node, NodeChange, NodeProps, ReactFlowInstance} from '@xyflow/react';
import {ArrowLeft, Download, History, Image, LoaderCircle, Maximize2, Monitor, Play, Save, Sparkles, Square, Workflow, X} from 'lucide-react';
import {api, apiBlob} from '../shared/api';
import {errorFailure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import SystemApps from './SystemApps';
import TaskStages from './TaskStages';
import DesktopCompletion, {hasCompletion,readCompletion} from './DesktopCompletion';
import type {Failure} from '../shared/failures';
import './desktop-workflow.css';

type BusinessNode = {id:string;title:string;goal:string;inputs:string[];outputs:string[];depends_on:string[];
  checks:Record<string,unknown>[];files:{path:string;utf8_text:string}[]};
type Plan = {name:string;nodes:BusinessNode[]};
type Application = {id:string;name:string;executable:string;sha256:string;digest:string;arguments:string[]};
type ActionRow = {action_id:string;node_id:string;state:string;action:{action:string};before_frame_id:string;
  after_frame_id?:string;verification?:string};
type Snapshot = {run_id:string;version:string;plan:Plan;state:string;presented:boolean;
  application?:Application;
  workflow?:{current_node:string|null;latest_frame_id:string|null;steps:number;phase?:string;
    nodes:Record<string,{state:string;actions:string[];checks:unknown}>;history:ActionRow[]};
  report?:{passed?:boolean;cleanup?:{confirmed?:boolean};error_type?:string;failure?:Failure};
  runtime:{model_calls:number;actions:number;tokens_charged:number}};
type FlowNode = Node<{title:string;goal:string;state:string;count:number},'business'>;
const LABELS:Record<string,string>={PLAN_READY:'请核对计划',PENDING:'待执行',RUNNING:'执行中',SUCCEEDED:'已核验',UNKNOWN:'操作结果待核对',
  VERIFIED:'效果已核对',IN_FLIGHT:'等待确认操作结果',NEEDS_REVIEW:'需要核对上次运行',
  CONFLICT:'运行条件已变化',NEEDS_APPROVAL:'操作需要额外授权',CANCELLED:'已取消',FAILED:'未完成',BLOCKED:'无法继续',
  BUDGET_EXCEEDED:'预算已用完',NO_PROGRESS:'操作无进展',MODEL_UNCONFIRMED:'模型请求待核对',UNSUPPORTED:'应用不支持此操作',DENIED:'未获授权'};
const ACTIONS:Record<string,string>={click:'点击',open:'打开列表项',type_text:'输入文字',press_key:'按键',scroll:'滚动',drag:'拖拽',key_combo:'组合快捷键',wait:'等待'};
const VERIFICATIONS:Record<string,string>={target_selected:'已选中目标',list_navigation_verified:'已核验进入目标'};
const PHASES:Record<string,string>={observing:'正在查看应用窗口',deciding:'正在确定下一项操作',reobserving:'正在核对操作目标',acting:'正在操作并检查结果'};
const exampleGoal='在新文档中写入标题「会议记录」，下一行写入「下周安排进度评审。」，保存为文本文件。';

function StatusChip({state}:{state:string}){
  return <span className="desktop-status" data-state={state}>{LABELS[state]||'状态待确认'}</span>;
}

function BusinessCard({data,id,selected}:NodeProps<FlowNode>){
  return <div className={`task-node business-card${selected?' selected':''}`} data-state={data.state} data-testid={`business-${id}`}>
    <Handle type="target" position={Position.Left}/>
    <div className="task-top"><span className="task-icon"><Workflow size={16}/></span><strong>{data.title}</strong></div>
    <p title={data.goal}>{data.goal}</p>
    <div className="task-bottom"><StatusChip state={data.state}/>{data.count>0&&<span>{data.count} 项应用操作</span>}</div>
    <Handle type="source" position={Position.Right}/>
  </div>;
}
const nodeTypes={business:BusinessCard};

export default function DesktopWorkflow({workspaceKey,model,onBack,requireApplication=false}:{
  workspaceKey:string;model:string;onBack:()=>void;requireApplication?:boolean;
}){
  const [goal,setGoal]=useState('');
  const [stopRequested,setStopRequested]=useState(false);
  const [job,setJob]=useState<Snapshot|null>(null),[draft,setDraft]=useState<Plan|null>(null);
  const [nodes,setNodes,onNodesChange]=useNodesState<FlowNode>([]),[edges,setEdges,onEdgesChange]=useEdgesState<Edge>([]);
  const [selected,setSelected]=useState<string|null>(null),[conditions,setConditions]=useState('');
  const [dirty,setDirty]=useState(false),[pendingRequest,setPendingRequest]=useState<'prepare'|'resolve'|'save'|'run'|null>(null);
  const [canvasReady,setCanvasReady]=useState(false);
  const [failure,setFailure]=useState<Failure|null>(null),[frame,setFrame]=useState<string|null>(null);
  const [image,setImage]=useState<{key:string;url:string}|null>(null),[imageError,setImageError]=useState<string|null>(null);
  const [application,setApplication]=useState<Application|null>(null),[launchApproved,setLaunchApproved]=useState(false);
  const loaded=useRef(false);
  const flow=useRef<ReactFlowInstance<FlowNode,Edge>|null>(null);
  const frameDialog=useRef<HTMLDialogElement>(null);
  const storageKey='flowcraft.desktop-workflow.'+workspaceKey;
  const running=job?.state==='RUNNING';
  const locked=running||!!job?.report||job?.state==='NEEDS_REVIEW';
  const hasExecution=locked||!!job?.workflow;
  const working=pendingRequest!==null;

  function adopt(value:Snapshot,keepLayout=false){
    const inspected=(keepLayout&&value.plan.nodes.find(node=>node.id===selected))||value.plan.nodes[0];
    setApplication(value.application||null);setStopRequested(false);
    setJob(value);setDraft(value.plan);setDirty(false);setSelected(inspected?.id||null);
    setConditions(JSON.stringify({checks:inspected?.checks||[],files:inspected?.files||[]},null,2));
    setNodes(old=>keepLayout?old:value.plan.nodes.map((n,index)=>({id:n.id,type:'business',deletable:false,
      position:{x:index*330,y:60},data:{title:n.title,goal:n.goal,state:'PENDING',count:0}})));
    setEdges(value.plan.nodes.flatMap(n=>n.depends_on.map(parent=>({id:parent+'-'+n.id,source:parent,target:n.id}))));
    localStorage.setItem(storageKey,value.run_id);
  }

  useEffect(()=>setLaunchApproved(false),[job?.run_id,job?.version,job?.application?.digest]);

  async function chooseApplication(selection:{id:string}){
    setPendingRequest('resolve');setFailure(null);
    try{
      const resolved=await api<Application>('desktop-workflows/resolve-application',{id:selection.id});
      setApplication(resolved);setJob(null);setDraft(null);setNodes([]);setEdges([]);setFrame(null);setImage(null);
      setCanvasReady(false);setDirty(false);setSelected(null);localStorage.removeItem(storageKey);
    }catch(error){setFailure(errorFailure(error));}finally{setPendingRequest(null);}
  }
  function useKnownHost(){
    setApplication(null);setJob(null);setDraft(null);setNodes([]);setEdges([]);setFrame(null);setImage(null);
    setCanvasReady(false);setDirty(false);setSelected(null);localStorage.removeItem(storageKey);
  }

  useEffect(()=>{
    if(job&&canvasReady)requestAnimationFrame(()=>void flow.current?.fitView({padding:.2}));
  },[job?.run_id,job?.version,canvasReady]);

  useEffect(()=>{
    if(loaded.current)return;loaded.current=true;
    const id=localStorage.getItem(storageKey);
    if(id)void api<Snapshot>('desktop-workflows/'+id).then(value=>adopt(value)).catch(()=>localStorage.removeItem(storageKey));
  },[]);

  useEffect(()=>{
    if(!job||!running)return;
    const controller=new AbortController();
    const poll=()=>void api<Snapshot>('desktop-workflows/'+job.run_id,undefined,controller.signal)
      .then(value=>setJob(value)).catch(error=>{if(!controller.signal.aborted)setFailure(errorFailure(error));});
    const timer=setInterval(poll,600);poll();
    return()=>{clearInterval(timer);controller.abort();};
  },[job?.run_id,running]);

  useEffect(()=>{
    if(!job||!canvasReady||dirty||job.presented)return;
    const controller=new AbortController();let second=0;
    const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>{
      void api<Snapshot>(`desktop-workflows/${job.run_id}/present`,{version:job.version},controller.signal)
        .then(value=>setJob(current=>current?.run_id===value.run_id?value:current))
        .catch(error=>{if(!controller.signal.aborted)setFailure(errorFailure(error));});
    });});
    return()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);controller.abort();};
  },[job?.run_id,job?.version,job?.presented,canvasReady,dirty]);

  const frameId=frame||job?.workflow?.latest_frame_id;
  const frameKey=job&&frameId?`${job.run_id}:${frameId}`:null;
  const screenshot=image?.key===frameKey?image.url:null;
  const imageFailed=!!frameKey&&imageError===frameKey;
  useEffect(()=>{
    if(!job||!frameId||!frameKey)return;
    const controller=new AbortController();let url='';setImageError(null);
    void apiBlob(`desktop-workflows/${job.run_id}/frames/${frameId}`,controller.signal).then(blob=>{
      if(controller.signal.aborted)return;
      url=URL.createObjectURL(blob);setImage({key:frameKey,url});
    }).catch(()=>{if(!controller.signal.aborted)setImageError(frameKey);});
    return()=>{controller.abort();if(url)URL.revokeObjectURL(url);};
  },[frameKey]);

  function markFrameFailed(){
    setImageError(frameKey);
    frameDialog.current?.close();
  }

  async function prepare(){
    setPendingRequest('prepare');setFailure(null);setFrame(null);setImage(null);
    try{adopt(await api<Snapshot>('desktop-workflows',{goal,...(application?{application:{id:application.id}}:{})}));}catch(error){setFailure(errorFailure(error));}
    finally{setPendingRequest(null);}
  }
  async function savePlan(){
    const completion=readCompletion(conditions);
    if(!job||!draft||!hasCompletion(completion))return;
    setPendingRequest('save');setFailure(null);
    try{
      const plan={...draft,nodes:draft.nodes.map(n=>({...n,...(n.id===selected?completion:{}),
        depends_on:edges.filter(e=>e.target===n.id).map(e=>e.source)}))};
      adopt(await api<Snapshot>(`desktop-workflows/${job.run_id}/edit`,{plan}),true);
    }catch(error){setFailure(errorFailure(error));}finally{setPendingRequest(null);}
  }
  async function execute(){
    if(!job)return;setPendingRequest('run');setFailure(null);
    try{setJob(await api<Snapshot>(`desktop-workflows/${job.run_id}/run`,{version:job.version,
      ...(job.application?{launch_approved:launchApproved,application_digest:job.application.digest}:{})}));}
    catch(error){setFailure(errorFailure(error));}finally{setPendingRequest(null);}
  }
  async function cancel(){
    if(!job||stopRequested)return;
    setStopRequested(true);
    try{await api(`desktop-workflows/${job.run_id}/cancel`,{});}catch(error){setFailure(errorFailure(error));setStopRequested(false);}
  }
  async function download(){
    if(!job)return;
    try{
      const value=await api<{name:string;text:string}>(`desktop-workflows/${job.run_id}/output`);
      const url=URL.createObjectURL(new Blob([value.text],{type:'text/plain;charset=utf-8'}));
      const link=document.createElement('a');link.href=url;link.download=value.name;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
    }catch(error){setFailure(errorFailure(error));}
  }
  function select(id:string){
    if(dirty||id===selected)return;
    setSelected(id);const node=draft?.nodes.find(n=>n.id===id);
    if(node)setConditions(JSON.stringify({checks:node.checks,files:node.files},null,2));
  }
  function change(field:'title'|'goal',value:string){
    setDraft(plan=>plan?{...plan,nodes:plan.nodes.map(n=>n.id===selected?{...n,[field]:value}:n)}:null);setDirty(true);
  }
  function connect(connection:Connection){if(!locked){setEdges(old=>addEdge(connection,old));setDirty(true);}}
  function changeNodes(changes:NodeChange<FlowNode>[]){
    for(const change of changes){
      if(change.type==='select'&&change.selected)select(change.id);
    }
    onNodesChange(changes);
  }
  const current=draft?.nodes.find(n=>n.id===selected);
  const completion=readCompletion(conditions);
  const needsStepText=!!current&&(!current.title.trim()||!current.goal.trim());
  const executionFailure:Failure|undefined=job?.state==='NEEDS_REVIEW'&&!job.report?{
    code:'DESKTOP_EXECUTION_REVIEW',title:'上次运行需要核对',message:'当前没有足够的信息确认应用操作是否完成。',
    next_step:'先查看已有截图和结果。确认实际效果前，请勿重复执行或另开同一任务。',
  }:job?.report&&!job.report.passed?job.report.failure||{
    code:'DESKTOP_EXECUTION_STOPPED',title:LABELS[job.state]||'桌面任务未完成',
    message:job.state==='UNKNOWN'?'无法确认上一项操作是否生效，后续步骤已停止。':
      job.state==='NEEDS_APPROVAL'?'下一项操作超出已授权范围，系统在执行前停了下来。':'步骤、文件结果或应用关闭情况未通过核验。',
    next_step:job.state==='UNKNOWN'?'请核对操作截图和实际文档。确认结果前不要重复执行。':
      '查看停下时的步骤、截图和应用关闭情况，再核对任务范围与完成条件。',
  }:undefined;
  const displayNodes=nodes.map(n=>{
    const definition=draft?.nodes.find(item=>item.id===n.id),state=job?.workflow?.nodes[n.id];
    return {...n,selected:n.id===selected,data:{...n.data,title:definition?.title||n.data.title,goal:definition?.goal||n.data.goal,
      state:state?.state||'PENDING',count:state?.actions.length||0}};
  });
  return <div className="app-shell desktop-workflow-page">
    <header className="topbar desktop-topbar">
      <button className="button secondary desktop-back" disabled={working} onClick={onBack}><ArrowLeft size={15}/>返回工作台</button>
      <div className="desktop-page-title"><Monitor size={17}/><h1>桌面工作流</h1></div>
    </header>
    <div className="journey-bar"><TaskStages stage={hasExecution?2:job?1:0}/></div>
    <main className={`desktop-workflow-grid${job?'':' desktop-start'}`}>
      <aside className="desktop-business-sidebar" aria-label="任务与步骤设置">
        <section className="desktop-task-settings" aria-labelledby="desktop-task-heading">
          <h2 id="desktop-task-heading">{job?'任务设置':'新建桌面任务'}</h2>
          {!job&&<p className="desktop-scope"><strong>实验功能</strong>目前可以在后台应用中新建并保存一份文本文件。结果通过核验后即可下载。</p>}
          <details key={job?.run_id||'start'} className="desktop-goal-settings" open={!job}>
          <summary>{job?'调整目标与应用':'任务目标与应用'}</summary>
          <label className="desktop-field">任务目标<textarea aria-label="桌面任务目标" placeholder="例如，请新建一份会议记录，写入下周五召开进度评审，并保存为文本文件。" maxLength={2000} value={goal} onChange={e=>setGoal(e.target.value)} disabled={working||running}/></label>
          {!goal&&!requireApplication&&<button className="desktop-text-button" disabled={working||running} onClick={()=>setGoal(exampleGoal)}>填入示例目标</button>}
          <div className="desktop-app-label">执行应用</div>
          <div className="desktop-application-choice" aria-busy={pendingRequest==='resolve'}>
            <div className="desktop-app-name"><Monitor size={17}/><div>
              <strong>{application?.name||(requireApplication?'尚未选择应用':'VS Code')}</strong>
              {pendingRequest==='resolve'&&<small role="status">正在核对应用是否可以后台启动…</small>}
            </div></div>
            <SystemApps ready={!working&&!running} onSelect={selection=>void chooseApplication(selection)}/>
            {application&&!requireApplication&&<button className="desktop-text-button" onClick={useKnownHost} disabled={working||running}>改用 VS Code</button>}
          </div>
          <p className="desktop-scope">{!application&&requireApplication?'先选择一个已关闭、能直接打开文本文件的应用。':'生成时会把任务描述发送给规划模型。请勿在描述中填写敏感信息。'}</p>
          {application&&<details className="desktop-launch-details">
            <summary>应用启动信息</summary>
            <p>启动文件 <code>{application.executable}</code></p>
            <small>参数 <code>{application.arguments.join(' ')}</code>程序指纹 <code>{application.sha256}</code></small>
          </details>}
          <button className="button primary desktop-generate" onClick={()=>void prepare()} aria-busy={pendingRequest==='prepare'} disabled={working||running||goal.trim().length<2||requireApplication&&!application}>
            {pendingRequest==='prepare'?<LoaderCircle size={16} className="spin"/>:<Sparkles size={16}/>} {pendingRequest==='prepare'?'正在生成计划…':job?'生成新计划':'生成计划'}
          </button>
          </details>
          {!job&&failure&&<FailurePanel failure={failure} alert/>}
          {job?.application&&!locked&&<label className="desktop-launch-approval">
            <input type="checkbox" checked={launchApproved} onChange={event=>setLaunchApproved(event.target.checked)} disabled={dirty||working}/>
            <span><strong>允许后台启动 {job.application.name}</strong><code>{job.application.executable}</code>
              这项授权仅适用于当前计划和本次新建的文本。应用在独立的后台窗口运行，仍拥有你当前 Windows 账户的文件权限。请仅授权你信任的应用。</span>
          </label>}
        </section>
        {current&&<section className="desktop-node-editor" aria-labelledby="desktop-node-heading">
          <h2 id="desktop-node-heading">步骤详情</h2>
          <label className="desktop-field">步骤名称<input value={current.title} maxLength={80} onChange={e=>change('title',e.target.value)} disabled={locked||working}/></label>
          <label className="desktop-field">这一步要做什么<textarea value={current.goal} maxLength={800} onChange={e=>change('goal',e.target.value)} disabled={locked||working}/></label>
          {!!(current.inputs.length||current.outputs.length)&&<dl className="desktop-node-ports">
            {!!current.inputs.length&&<><dt>需要</dt><dd>{current.inputs.join('、')}</dd></>}
            {!!current.outputs.length&&<><dt>预期得到</dt><dd>{current.outputs.join('、')}</dd></>}
          </dl>}
          <DesktopCompletion completion={completion} disabled={locked||working} onChange={value=>{
            setConditions(JSON.stringify(value,null,2));setDirty(true);
          }}/>
          <details><summary>技术详情</summary><p>步骤编号 <code>{current.id}</code></p>
            <label className="desktop-field">完成条件（JSON）<textarea className="desktop-checks-editor" value={conditions} onChange={e=>{setConditions(e.target.value);setDirty(true);}} disabled={locked||working}/></label>
          </details>
          {!locked&&<button className="button secondary" onClick={()=>void savePlan()} disabled={!dirty||working||needsStepText||!hasCompletion(completion)}>{pendingRequest==='save'?<LoaderCircle size={14} className="spin"/>:<Save size={14}/>}保存修改</button>}
          {dirty&&<p className="desktop-edit-hint">{needsStepText?'请填写步骤名称和目标。':'保存后可以切换步骤或运行。若更改了步骤目标，也请核对完成条件是否仍然匹配。'}</p>}
        </section>}
      </aside>
      {job&&<section className="desktop-business-main" aria-labelledby="desktop-plan-heading">
        <div className="desktop-plan-toolbar">
          <div className="desktop-plan-heading">
            <div><h2 id="desktop-plan-heading">{draft?.name||'任务计划'}</h2><span role="status">{job&&<StatusChip state={job.state}/>}</span></div>
            {job&&<details className="desktop-run-meta"><summary>技术详情和模型用量</summary>
              <small>版本 <code>{job.version.slice(0,10)}</code> · 运行 <code>{job.run_id.slice(0,8)}</code></small>
              <small className="desktop-meter">{model} · 模型 {job.runtime.model_calls} 次 · 动作 {job.runtime.actions} 次 · {job.runtime.tokens_charged} tokens</small>
            </details>}
          </div>
          <div className="desktop-plan-actions">
            {dirty&&<span className="desktop-unsaved">有未保存的修改</span>}
            {running?<button className="button secondary" disabled={stopRequested} onClick={()=>void cancel()}><Square size={14}/>{stopRequested?'正在停止后续操作…':'停止任务'}</button>:
              !locked&&
              <button className="button primary" onClick={()=>void execute()} disabled={!job?.presented||dirty||working||locked||!!job?.application&&!launchApproved}>
                {pendingRequest==='run'?<LoaderCircle size={15} className="spin"/>:<Play size={15}/>}开始运行
              </button>}
            {job?.report?.passed&&<button className="button secondary" onClick={()=>void download()}><Download size={14}/>下载结果</button>}
          </div>
        </div>
        {!hasExecution&&<p className="desktop-plan-guide" role="status">{dirty?'保存修改后可以开始运行。':
          !job.presented?'正在准备计划预览…':job.application&&!launchApproved?'点击画布中的步骤核对计划，再确认应用启动授权。':'点击画布中的步骤查看目标与完成条件，核对后即可开始运行。'}</p>}
        {(failure||executionFailure)&&<FailurePanel failure={failure||executionFailure!} alert/>}
        <div className="desktop-business-canvas" data-testid="desktop-business-canvas">
          <ReactFlow<FlowNode> nodes={displayNodes} edges={edges} nodeTypes={nodeTypes} fitView fitViewOptions={{padding:.2}}
            onInit={instance=>{flow.current=instance;setCanvasReady(true);}}
            onNodesChange={changeNodes} onEdgesChange={changes=>{if(!locked){onEdgesChange(changes);if(changes.some(c=>c.type==='remove'))setDirty(true);}}}
            onNodeClick={(_,node)=>select(node.id)} onConnect={connect} nodesConnectable={!locked} nodesDraggable={!locked}
            deleteKeyCode={locked?null:['Backspace','Delete']}>
            <Background gap={20} color="#c8d4d0"/>
            {draft&&<Controls showInteractive={false}/>}
          </ReactFlow>
        </div>
        {hasExecution&&<div className="desktop-evidence-grid">
          <section className="desktop-action-feed" aria-labelledby="desktop-action-heading">
            <header className="desktop-evidence-heading"><h3 id="desktop-action-heading"><History size={16}/>执行记录</h3></header>
            {running&&<p className="desktop-current-phase" role="status">{[draft?.nodes.find(n=>n.id===job.workflow?.current_node)?.title,
              stopRequested?'已请求停止，正在确认已发出的操作。':PHASES[job.workflow?.phase||'']||'正在准备后台应用'].filter(Boolean).join(' · ')}</p>}
            {job?.workflow?.history.length?<ol>
              {job.workflow.history.map(row=>{
                const rowFrame=row.after_frame_id||row.before_frame_id;
                return <li key={row.action_id} data-testid={`business-action-${row.node_id}`}>
                  <div className="desktop-action-title"><strong>{ACTIONS[row.action.action]||'应用操作'}</strong><StatusChip state={row.state}/></div>
                  <div className="desktop-action-meta"><span>{draft?.nodes.find(n=>n.id===row.node_id)?.title||'桌面任务步骤'}</span>
                    {rowFrame&&<button className="desktop-text-button" aria-pressed={frame===rowFrame} onClick={()=>setFrame(rowFrame)}>{row.after_frame_id?'查看操作后截图':'查看操作前截图'}</button>}</div>
                  {row.verification&&VERIFICATIONS[row.verification]&&<p>{VERIFICATIONS[row.verification]}</p>}
                  <details className="desktop-run-meta"><summary>操作技术详情</summary><small><code>{row.action_id}</code>
                    {row.verification&&<> · <code>{row.verification}</code></>}</small></details>
                </li>;
              })}
            </ol>:<p className="desktop-evidence-empty">{running?'应用开始操作后，记录会显示在这里。':'本次任务没有可查看的应用操作记录。'}</p>}
            {job?.report&&<p className="desktop-final-result" data-state={job.state}>
              {job.report.passed?'文本已核验，可以下载。':`本次任务${LABELS[job.state]||'未完成'}。`}{' '}
              {job.report.cleanup?.confirmed?'已确认后台应用结束。':'后台应用的关闭情况尚未确认。'}
            </p>}
          </section>
          <section className="desktop-live-frame" aria-labelledby="desktop-frame-heading">
            <header className="desktop-evidence-heading"><h3 id="desktop-frame-heading"><Monitor size={16}/>{frame?'所选操作的截图':'后台应用截图'}</h3>
              {frame&&<button className="desktop-text-button" onClick={()=>setFrame(null)}>返回最近截图</button>}
            </header>
            {screenshot&&!imageFailed?<button className="desktop-frame-image" aria-label="查看完整后台窗口截图" aria-haspopup="dialog" onClick={()=>frameDialog.current?.showModal()}>
              <img src={screenshot} alt={frame?'所选动作的后台窗口截图':'当前桌面任务的后台窗口截图'} onError={markFrameFailed}/>
              <span><Maximize2 size={13}/>查看大图</span>
            </button>:<div className="desktop-frame-placeholder" role="status">
              {frameId&&!imageFailed?<LoaderCircle className="spin" size={20}/>:<Image size={22}/>}
              <span>{imageFailed?'截图暂不可用。请查看执行记录了解已完成的操作。':frameId?'正在加载后台截图…':
                running?'等待后台窗口的第一张截图…':'本次任务没有可查看的后台截图。'}</span>
            </div>}
          </section>
        </div>}
      </section>}
    </main>
    <dialog className="desktop-frame-dialog" ref={frameDialog} aria-labelledby="desktop-frame-dialog-heading">
      <header className="desktop-evidence-heading"><h3 id="desktop-frame-dialog-heading">{frame?'所选操作的截图':'后台应用截图'}</h3>
        <button className="icon-button" type="button" aria-label="关闭后台截图" autoFocus onClick={()=>frameDialog.current?.close()}><X size={19}/></button>
      </header>
      {screenshot&&!imageFailed?<img src={screenshot} alt="后台窗口截图" onError={markFrameFailed}/>:<p className="desktop-evidence-empty">{imageFailed?'截图暂不可用。':'正在加载后台截图…'}</p>}
    </dialog>
  </div>;
}
