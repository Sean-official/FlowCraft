import {useEffect, useRef, useState} from 'react';
import {ReactFlow, Background, Controls, Handle, Position, addEdge, useEdgesState, useNodesState} from '@xyflow/react';
import type {Connection, Edge, Node, NodeChange, NodeProps, ReactFlowInstance} from '@xyflow/react';
import {ArrowLeft, Check, Download, History, Image, LoaderCircle, Maximize2, Monitor, Play, Save, Sparkles, Square, Workflow, X} from 'lucide-react';
import {api, apiBlob} from '../shared/api';
import {errorFailure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import SystemApps from './SystemApps';
import TaskStages from './TaskStages';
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
const LABELS:Record<string,string>={PLAN_READY:'计划就绪',PENDING:'待执行',RUNNING:'执行中',SUCCEEDED:'已核验',UNKNOWN:'效果待核对',
  VERIFIED:'已读回',IN_FLIGHT:'已派发',NEEDS_REVIEW:'需要核对',
  CONFLICT:'条件不匹配',NEEDS_APPROVAL:'需要人工决定',CANCELLED:'已取消',FAILED:'未完成',BLOCKED:'已阻断',
  BUDGET_EXCEEDED:'预算已用完',NO_PROGRESS:'操作无进展',MODEL_UNCONFIRMED:'模型请求待核对',UNSUPPORTED:'能力不支持',DENIED:'未获授权'};
const ACTIONS:Record<string,string>={click:'点击',open:'打开列表项',type_text:'输入文字',press_key:'按键',scroll:'滚动',drag:'拖拽',key_combo:'组合快捷键',wait:'等待'};
const VERIFICATIONS:Record<string,string>={target_selected:'已选中目标',list_navigation_verified:'已核验进入目标'};
const PHASES:Record<string,string>={observing:'读取当前节点状态',deciding:'模型正在选择下一步',reobserving:'复核目标位置',acting:'执行并读回动作'};
const exampleGoal='在新文档中写入标题「会议记录」，下一行写入「下周安排进度评审。」，保存为文本文件。';

function StatusChip({state}:{state:string}){
  return <span className="desktop-status" data-state={state}>{LABELS[state]||state}</span>;
}

function BusinessCard({data,id,selected}:NodeProps<FlowNode>){
  return <div className={`task-node business-card${selected?' selected':''}`} data-state={data.state} data-testid={`business-${id}`}>
    <Handle type="target" position={Position.Left}/>
    <div className="task-top"><span className="task-icon"><Workflow size={16}/></span><strong>{data.title}</strong></div>
    <p title={data.goal}>{data.goal}</p>
    <div className="task-bottom"><StatusChip state={data.state}/><span>{data.count} 个动作</span></div>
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
    if(!job||!draft)return;setPendingRequest('save');setFailure(null);
    try{
      const completion=JSON.parse(conditions) as Pick<BusinessNode,'checks'|'files'>;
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
  const executionFailure:Failure|undefined=job?.report&&!job.report.passed?job.report.failure||{
    code:'DESKTOP_EXECUTION_STOPPED',title:LABELS[job.state]||'桌面任务未完成',
    message:job.state==='UNKNOWN'?'当前动作效果尚未确认，后继节点已停止。':
      job.state==='NEEDS_APPROVAL'?'动作超出本次预授权范围，尚未执行。':'本次执行未满足节点、产物或资源回收条件。',
    next_step:job.state==='UNKNOWN'?'核对动作帧、实际文档和账本；当前记录不能自动重放。':
      '核对当前节点的子目标、完成条件和允许操作范围。当前窗口已收尾；完整运行交接将在后续扩展。',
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
      <div className="top-right"><span className="local-badge"><i/>本地工作台</span></div>
    </header>
    <div className="journey-bar"><TaskStages stage={hasExecution?2:job?1:0}/></div>
    <main className={`desktop-workflow-grid${job?'':' desktop-start'}`}>
      <aside className="desktop-business-sidebar" aria-label="任务与节点设置">
        <section className="desktop-task-settings" aria-labelledby="desktop-task-heading">
          <h2 id="desktop-task-heading">{job?'任务设置':'新建桌面任务'}</h2>
          <details key={job?.run_id||'start'} className="desktop-goal-settings" open={!job}>
          <summary>{job?'调整目标与应用':'任务目标与应用'}</summary>
          <label className="desktop-field">任务目标<textarea aria-label="桌面任务目标" placeholder="描述要在新文档中写入的内容，以及如何确认结果。" maxLength={2000} value={goal} onChange={e=>setGoal(e.target.value)} disabled={working||running}/></label>
          {!goal&&!requireApplication&&<button className="desktop-text-button" disabled={working||running} onClick={()=>setGoal(exampleGoal)}>填入示例目标</button>}
          <div className="desktop-app-label">执行应用</div>
          <div className="desktop-application-choice" aria-busy={pendingRequest==='resolve'}>
            <div className="desktop-app-name"><Monitor size={17}/><div>
              <strong>{application?.name||(requireApplication?'选择系统应用':'VS Code')}</strong>
              <small>{pendingRequest==='resolve'?'正在解析启动文件…':application?'系统应用':requireApplication?'后台应用':'专用隔离入口'}</small>
            </div></div>
            <SystemApps ready={!working&&!running} onSelect={selection=>void chooseApplication(selection)}/>
            {application&&!requireApplication&&<button className="desktop-text-button" onClick={useKnownHost} disabled={working||running}>使用 VS Code 专用入口</button>}
          </div>
          <p className="desktop-scope">在后台编辑一个新文档，核验后可下载文本文件。{application&&'所选应用须处于关闭状态，并能直接打开文本文件。'}</p>
          {application&&<div className="desktop-launch-details">
            <strong>启动文件</strong><code>{application.executable}</code>
            <details>
              <summary>启动授权详情</summary>
              <small>参数 {application.arguments.join(' ')}（本次唯一文本路径）<br/>EXE SHA-256 {application.sha256.slice(0,16)}…</small>
              <p>仅对信任的应用授予启动权限。私有桌面隔离窗口与输入，应用仍拥有当前用户的文件权限。模型仅接收控件元数据。</p>
            </details>
          </div>}
          <button className="button primary desktop-generate" onClick={()=>void prepare()} aria-busy={pendingRequest==='prepare'} disabled={working||running||goal.trim().length<2||requireApplication&&!application}>
            {pendingRequest==='prepare'?<LoaderCircle size={16} className="spin"/>:<Sparkles size={16}/>} {pendingRequest==='prepare'?'正在生成计划…':'生成业务工作流'}
          </button>
          </details>
          {!job&&failure&&<FailurePanel failure={failure} alert/>}
          {job?.application&&!locked&&<label className="desktop-launch-approval">
            <input type="checkbox" checked={launchApproved} onChange={event=>setLaunchApproved(event.target.checked)} disabled={dirty||working}/>
            <span><strong>允许后台启动 {job.application.name}</strong><code>{job.application.executable}</code>授权本版计划编辑与保存本次新建文本。</span>
          </label>}
        </section>
        {current&&<section className="desktop-node-editor" aria-labelledby="desktop-node-heading">
          <div className="desktop-node-editor-heading"><h2 id="desktop-node-heading">节点详情</h2><code title={current.id}>{current.id}</code></div>
          <label className="desktop-field">业务名称<input aria-label="业务节点名称" value={current.title} onChange={e=>change('title',e.target.value)} disabled={locked||working}/></label>
          <label className="desktop-field">当前子目标<textarea aria-label="业务节点子目标" value={current.goal} onChange={e=>change('goal',e.target.value)} disabled={locked||working}/></label>
          <dl className="desktop-node-ports">
            <dt>输入</dt><dd>{current.inputs.join('、')||'当前应用状态'}</dd>
            <dt>输出</dt><dd>{current.outputs.join('、')||'节点完成证据'}</dd>
          </dl>
          <details><summary>完成条件</summary><textarea className="desktop-checks-editor" aria-label="节点完成条件" value={conditions} onChange={e=>{setConditions(e.target.value);setDirty(true);}} disabled={locked||working}/></details>
          {!locked&&<button className="button secondary" onClick={()=>void savePlan()} disabled={!dirty||working}>{pendingRequest==='save'?<LoaderCircle size={14} className="spin"/>:<Save size={14}/>}保存计划修改</button>}
          {dirty&&<p className="desktop-edit-hint">先保存修改，再切换节点或执行。修改子目标时，请同步完成条件。</p>}
        </section>}
      </aside>
      {job&&<section className="desktop-business-main" aria-labelledby="desktop-plan-heading">
        <div className="desktop-plan-toolbar">
          <div className="desktop-plan-heading">
            <div><h2 id="desktop-plan-heading">{draft?.name||'业务计划'}</h2><span role="status">{job&&<StatusChip state={job.state}/>}</span></div>
            {job&&<details className="desktop-run-meta"><summary>版本与用量</summary>
              <small>版本 <code>{job.version.slice(0,10)}</code> · 运行 <code>{job.run_id.slice(0,8)}</code></small>
              <small className="desktop-meter">{model} · 模型 {job.runtime.model_calls} 次 · 动作 {job.runtime.actions} 次 · {job.runtime.tokens_charged} tokens</small>
            </details>}
          </div>
          <div className="desktop-plan-actions">
            {dirty?<span className="desktop-unsaved">有未保存的修改</span>:
              job?.presented&&!hasExecution&&<span className="desktop-presented"><Check size={14}/>可核对计划</span>}
            {running?<button className="button secondary" disabled={stopRequested} onClick={()=>void cancel()}><Square size={14}/>{stopRequested?'正在取消…':'取消执行'}</button>:
              <button className="button primary" onClick={()=>void execute()} disabled={!job?.presented||dirty||working||locked||!!job?.application&&!launchApproved}>
                {pendingRequest==='run'?<LoaderCircle size={15} className="spin"/>:<Play size={15}/>}执行此计划
              </button>}
            {job?.report?.passed&&<button className="button secondary" onClick={()=>void download()}><Download size={14}/>下载结果</button>}
          </div>
        </div>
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
            {running&&<p className="desktop-current-phase" role="status">{[draft?.nodes.find(n=>n.id===job.workflow?.current_node)?.title,PHASES[job.workflow?.phase||'']||'准备后台会话'].filter(Boolean).join(' · ')}</p>}
            {job?.workflow?.history.length?<ol>
              {job.workflow.history.map(row=>{
                const rowFrame=row.after_frame_id||row.before_frame_id;
                return <li key={row.action_id} data-testid={`business-action-${row.node_id}`}>
                  <div className="desktop-action-title"><strong>{ACTIONS[row.action.action]||row.action.action}</strong><StatusChip state={row.state}/></div>
                  <div className="desktop-action-meta"><span>{draft?.nodes.find(n=>n.id===row.node_id)?.title||row.node_id}</span>
                    <button className="desktop-text-button" aria-pressed={frame===rowFrame} onClick={()=>setFrame(rowFrame)}>查看动作帧</button></div>
                  {row.verification&&<code>{VERIFICATIONS[row.verification]||row.verification}</code>}
                </li>;
              })}
            </ol>:<p className="desktop-evidence-empty">{running?'正在等待首条动作记录。':'执行后可按节点查看动作与核验结果。'}</p>}
            {job?.report&&<p className="desktop-final-result" data-state={job.state}>
              {job.report.passed?'任务与资源核验通过':`本次执行：${LABELS[job.state]||job.state}`} · {job.report.cleanup?.confirmed?'应用已回收':'请查看资源核对结果'}
            </p>}
          </section>
          <section className="desktop-live-frame" aria-labelledby="desktop-frame-heading">
            <header className="desktop-evidence-heading"><h3 id="desktop-frame-heading"><Monitor size={16}/>{frame?'动作历史帧':'后台窗口实况'}</h3>
              {frame&&<button className="desktop-text-button" onClick={()=>setFrame(null)}>返回实时画面</button>}
            </header>
            {screenshot&&!imageFailed?<button className="desktop-frame-image" aria-label="查看完整后台窗口截图" aria-haspopup="dialog" onClick={()=>frameDialog.current?.showModal()}>
              <img src={screenshot} alt={frame?'所选动作的后台窗口截图':'当前桌面任务的后台窗口截图'} onError={markFrameFailed}/>
              <span><Maximize2 size={13}/>查看大图</span>
            </button>:<div className="desktop-frame-placeholder" role="status">
              {frameId&&!imageFailed?<LoaderCircle className="spin" size={20}/>:<Image size={22}/>}
              <span>{imageFailed?'截图暂不可用，仍可查看动作记录。':frameId?'正在加载后台截图…':'执行开始后显示本次后台窗口。'}</span>
            </div>}
          </section>
        </div>}
      </section>}
    </main>
    <dialog className="desktop-frame-dialog" ref={frameDialog} aria-labelledby="desktop-frame-dialog-heading">
      <header className="desktop-evidence-heading"><h3 id="desktop-frame-dialog-heading">{frame?'动作历史帧':'后台窗口实况'}</h3>
        <button className="icon-button" type="button" aria-label="关闭后台截图" autoFocus onClick={()=>frameDialog.current?.close()}><X size={19}/></button>
      </header>
      {screenshot&&!imageFailed?<img src={screenshot} alt="后台窗口截图" onError={markFrameFailed}/>:<p className="desktop-evidence-empty">{imageFailed?'截图暂不可用。':'正在加载后台截图…'}</p>}
    </dialog>
  </div>;
}
