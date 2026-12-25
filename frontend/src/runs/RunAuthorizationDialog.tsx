import {useId,useLayoutEffect,useRef,useState} from 'react';
import {Play,ShieldCheck,X} from 'lucide-react';
import type {RunAuthorization} from './types';
import ExecutionPlan from './plan/ExecutionPlan';
import {businessGoalLabel} from '../workflows/purpose/settings/GoalCheckSettings';
import type {PurposeWorkflowSpec} from '../workflows/purpose/types';
import {CONTENT_TYPES,type ContentKind} from '../workflows/content';
import type {BrowserCollectionAuthorization,BrowserCollectionMode,BrowserSiteGrant,ContentAuthorization,Validation,WebModelConsent} from '../workflows/editor/types';
import {isManagedArtifactPath,purposeExecutionLabel,resolveExecutionStep,purposeSourceLabel,runToolLabel} from './runLabels';

const BROWSER_LABELS:Record<BrowserCollectionMode,string> = {
  public_interactive:'动态网页搜索',public_snapshot:'公开网页快照',isolated_fixture:'隔离测试网页',
};

export default function RunAuthorizationDialog({plan,hasGoal,browserUrls,browserSites,computerSteps=[],contentProcessing,browserCollection,webModelConsent,modelConfigured,version,onClose,onExecute}:{
  plan?: {workflow:PurposeWorkflowSpec; checked:Validation};
  hasGoal:boolean;browserUrls:string[];modelConfigured:boolean;version:string;onClose:()=>void;
  browserSites?:BrowserSiteGrant[];
  computerSteps?:{task:string;capability:string;name?:string;visual?:boolean}[];
  contentProcessing?:ContentAuthorization|null;
  browserCollection?:BrowserCollectionAuthorization|null;
  webModelConsent?:WebModelConsent;
  onExecute:(authorization:RunAuthorization)=>void;
}) {
  const id=useId();
  const dialog=useRef<HTMLDialogElement>(null);
  const [pauseBefore,setPauseBefore]=useState<Set<string>>(()=>new Set(
    plan?.workflow.schema_version===5 ? plan.checked.schedule.filter(id=>{
      const {operation}=resolveExecutionStep(plan.workflow,plan.checked.purpose_trace,id);
      return operation&&!operation.kind&&operation.suggest_pause_before;
    }):[]
  ));
  const [model,setModel]=useState(false);
  const [workspace,setWorkspace]=useState('');
  const [browser,setBrowser]=useState(false);
  const [fixedBrowser,setFixedBrowser]=useState(false);
  const [computer,setComputer]=useState(false);
  const [content,setContent]=useState(false);
  const [collection,setCollection]=useState(false);
  const [collectionMode,setCollectionMode]=useState(browserCollection?.mode);
  const collectionModes=browserCollection?.available_modes??(browserCollection?[browserCollection.mode]:[]);
  const fixtureCollection=collectionMode==='isolated_fixture';
  const hasFixedBrowser=browserUrls.length>0;
  const optionalContent=!!contentProcessing?.optional;
  const contentConfigured=contentProcessing?.configured??modelConfigured;
  const hasDispatch=optionalContent||!!contentProcessing?.requests?.some(request=>request.agent?.dispatch);
  const requiredContent=!!contentProcessing&&!optionalContent;
  const needsGrant=hasGoal||hasFixedBrowser||computerSteps.length>0||!!contentProcessing||!!browserCollection;
  const webContent=hasFixedBrowser&&requiredContent&&!hasDispatch&&!!webModelConsent?.content;
  const webCollection=hasFixedBrowser&&!!browserCollection&&!!webModelConsent?.collection;
  const webModels=[...new Set([webContent&&contentProcessing?.model,webCollection&&!fixtureCollection&&browserCollection?.model].filter(Boolean))];
  const canExecute=(!hasGoal||model)&&(!hasFixedBrowser||fixedBrowser)&&(!computerSteps.length||computer)&&
    (!requiredContent||content||webContent)&&(!browserCollection||((collection||webCollection)&&!!collectionModes.length))&&(!webModels.length||modelConfigured);
  const stepLabel=(step:string)=>purposeExecutionLabel(plan?.workflow,plan?.checked.purpose_trace,step);
  const writes=plan?.workflow.schema_version===5?plan.checked.schedule.flatMap(id=>{
    const {operation}=resolveExecutionStep(plan.workflow,plan.checked.purpose_trace,id);
    const path=operation?.kind===undefined&&operation?.inputs.target;
    return typeof path==='string'&&path.trim()&&!isManagedArtifactPath(path)?[{id,path}]:[];
  }):[];
  const fileSteps=writes.map(write=>write.id);
  const modelNeeded=hasGoal||requiredContent||!!browserCollection&&!fixtureCollection;
  const grantsNeeded=hasGoal||hasFixedBrowser||computerSteps.length>0||requiredContent||!!browserCollection||content;
  const missingModel=modelNeeded&&!modelConfigured;
  const reviewPermissions=()=>{
    const input=dialog.current?.querySelector<HTMLInputElement>('.authorization-option input:enabled:not(:checked)');
    const target=input??dialog.current?.querySelector<HTMLElement>('.authorization-heading');
    target?.scrollIntoView({block:'center'});
    target?.focus({preventScroll:true});
  };
  const toggleBreakpoint=(step:string,checked:boolean)=>setPauseBefore(previous=>{
    const next=new Set(previous);
    if(checked)next.add(step);
    else next.delete(step);
    return next;
  });
  useLayoutEffect(()=>{
    const layer=dialog.current;
    layer?.showModal();
    return ()=>layer?.close();
  },[]);
  return <dialog className="studio-layer-dialog goal-authorization" ref={dialog} aria-labelledby={id+'-heading'} onCancel={event=>{event.preventDefault();onClose();}}>
    <header><h2 id={id+'-heading'}>{!needsGrant||optionalContent?'确认执行计划':contentProcessing?'本次内容处理的授权':computerSteps.length?'本次应用操作的授权':hasGoal?'本次目标运行的授权':'本次网页浏览的授权'}</h2><button className="icon-button" type="button" aria-label={needsGrant?'关闭运行授权':'关闭执行计划'} onClick={onClose}><X size={18}/></button></header>
    <form className="studio-layer-body" onSubmit={event=>{
      event.preventDefault();
      if(!canExecute||missingModel)return;
      const authorization:RunAuthorization={};
      if(plan){
        authorization.review_plan_changes=true;
        const selected=plan.checked.schedule.filter(step=>pauseBefore.has(step));
        if(selected.length)authorization.pause_before=selected;
      }
      if(hasGoal)authorization.goal_authorization={model,workspace:[...new Set(workspace.split(/\r?\n/).map(path=>path.trim()).filter(Boolean))],browser};
      if(hasFixedBrowser){
        authorization.browser_authorized=true;
        if(browserSites?.length)authorization.browser_site_policy=browserSites[0].scope.version;
      }
      if(computerSteps.length)authorization.computer_authorized=true;
      if(contentProcessing&&(content||webContent)){
        if(!webContent)authorization.allow_model_content=true;
        authorization.content_model=contentProcessing.model;
        if(contentProcessing.scope)authorization.content_scope=contentProcessing.scope;
      }
      if(browserCollection){
        authorization.browser_collection_model=browserCollection.model;
        authorization.browser_collection_mode=collectionMode;
        if(collectionMode==='public_interactive')authorization.browser_collection_policy=browserCollection.policy;
      }
      onExecute(authorization);
    }}>
      {plan&&<section className="plan-brief" aria-label="运行前核对">
        <h3>{plan.workflow.name}</h3>
        {!!plan.workflow.deliverables.length&&<p>交付结果 · {plan.workflow.deliverables.map(item=>item.name).join('、')}</p>}
        {!!writes.length&&<div className="plan-write-list"><strong>将保存到项目中的位置</strong>
          {writes.map(({id,path})=><code key={id}>{path}</code>)}
        </div>}
        <p>校验通过，尚未执行。{needsGrant?'请先核对所需权限。':''}</p>
      </section>}
      {plan?.workflow.schema_version===5&&<section className="stop-presets" aria-label="设置停点">
        <div><strong>设置停点（可选）</strong><p>勾选下方步骤，运行到这一步前会暂停一次。</p></div>
        {!!fileSteps.length&&<button type="button" className="button secondary"
          onClick={()=>setPauseBefore(previous=>new Set([...previous,...fileSteps]))}>
          选中保存文件的步骤（{fileSteps.length}）</button>}
        {pauseBefore.size>0&&<button type="button" className="button secondary" onClick={()=>setPauseBefore(new Set())}>清除停点</button>}
      </section>}
      {plan&&<ExecutionPlan workflow={plan.workflow} schedule={plan.checked.schedule} trace={plan.checked.purpose_trace}
        breakpoints={plan.workflow.schema_version===5?{selected:pauseBefore,onChange:toggleBreakpoint}:undefined}/>}
      {needsGrant&&<section className="authorization-heading" tabIndex={-1} aria-label="本次运行所需权限">
        <h3>本次运行所需权限</h3>
        <p>只勾选你同意的操作。这些授权仅用于本次运行。</p>
        {(modelNeeded||content)&&<p>{missingModel?'本机尚未配置运行这些步骤所需的模型。AI 规划与执行需要分别配置。':'调用模型可能产生费用，请核对将发送的材料和处理要求。'}</p>}
        {!!computerSteps.length&&<p>后台应用操作仍在实验中。请使用文件副本，保存结果不明确时先核对文件，避免重复操作。</p>}
      </section>}
      {hasGoal&&<>
        <label className="authorization-option"><input type="checkbox" checked={model} disabled={!modelConfigured}
          onChange={event=>setModel(event.target.checked)}/><span>允许调用模型处理本次目标<small>{modelConfigured?'允许把本次获准资料的相关内容交给模型。':'本地服务尚未配置模型。'}</small></span></label>
        <label className="authorization-paths" htmlFor={id+'-paths'}>允许读取的项目文件或目录</label>
        <textarea id={id+'-paths'} value={workspace} rows={3} maxLength={8192} onChange={event=>setWorkspace(event.target.value)} placeholder="例如 inputs/orders.csv"/>
        <p className="authorization-note">每行一个项目相对路径。留空时不授予项目读取权限。输入 <code>.</code> 授权整个项目。</p>
        <label className="authorization-option"><input type="checkbox" checked={browser} onChange={event=>setBrowser(event.target.checked)}/>
          <span>允许只读访问公开网页</span></label>
      </>}
      {hasFixedBrowser&&<>
        <label className="authorization-option"><input type="checkbox" checked={fixedBrowser} disabled={!!webModels.length&&!modelConfigured} onChange={event=>setFixedBrowser(event.target.checked)}/>
          <span>{fixtureCollection?'允许本次运行从以下隔离测试地址开始只读浏览':'允许本次运行从以下 HTTPS 地址开始只读浏览'}
            {!!webModels.length&&<small>{modelConfigured?`本次读取的公开网页内容将发送给 OpenAI 的 ${webModels.join('、')}。`:'本地服务尚未配置模型。'}</small>}
          </span></label>
        <ul className="authorization-urls">{browserSites?.length?browserSites.map(({url,scope})=><li key={url}>
          <code>{url}</code><br/>{scope.kind==='site'?'授权站点':'授权主机'} <code>{scope.value}</code>
        </li>):browserUrls.map(url=><li key={url}><code>{url}</code></li>)}</ul>
        {!!browserSites?.length&&<p className="authorization-note">只跟随在授权范围内实际出现的 HTTPS 跳转、链接和只读搜索入口。</p>}
      </>}
      {browserCollection&&collectionModes.length>0&&<>
        <label className="authorization-paths" htmlFor={id+'-collection-mode'}>网页采集方式</label>
        <select id={id+'-collection-mode'} value={collectionMode} onChange={event=>setCollectionMode(event.target.value as BrowserCollectionMode)}>
          {collectionModes.map(mode=><option key={mode} value={mode}>{BROWSER_LABELS[mode]}</option>)}
        </select>
        {fixtureCollection&&<p className="authorization-note">网页数据和操作决策由本机测试环境提供。</p>}
        {collectionMode==='public_interactive'&&<p className="authorization-note">站内搜索将在独立浏览器中运行网页脚本。浏览器只可提交本工作流绑定的关键词，网页读取受授权站点和资源策略限制。</p>}
        {collectionMode==='public_interactive'&&!!browserCollection.search_steps?.length&&<ul className="authorization-urls" aria-label="本次授权的搜索关键词">
          {browserCollection.search_steps.map(({step,query},index)=><li key={step}>{stepLabel(step)||`第 ${index+1} 组关键词`} · {query}</li>)}
        </ul>}
      </>}
      {browserCollection&&!webCollection&&<label className="authorization-option">
        <input type="checkbox" checked={collection} disabled={!fixtureCollection&&!modelConfigured} onChange={event=>setCollection(event.target.checked)}/>
        <span>{fixtureCollection?'允许采集隔离测试网页':'允许模型读取网页并采集记录'}
          {!fixtureCollection&&<small>{modelConfigured?`本次网页内容和可操作元素将发送给 OpenAI 的 ${browserCollection.model}。`:'本地服务尚未配置模型。'}</small>}
        </span>
      </label>}
      {!!computerSteps.length&&<>
        <label className="authorization-option"><input type="checkbox" checked={computer} onChange={event=>setComputer(event.target.checked)}/>
          <span>允许本次运行使用以下后台应用能力</span></label>
        <ul className="authorization-urls">{computerSteps.map((step,index)=><li key={index}><strong>{step.name||'操作应用界面'}</strong> · {step.task}</li>)}</ul>
        {computerSteps.some(step=>step.visual)&&<p className="authorization-note">优先在本机核对。需要模型时先提供控件信息，必要时还会发送已授权的合成任务截图。</p>}
      </>}
      {contentProcessing&&<>
        {!webContent&&<label className="authorization-option">
          <input type="checkbox" checked={content} disabled={!contentConfigured} onChange={event=>setContent(event.target.checked)}/>
          <span>{optionalContent?'允许 AI 在本地规则无法匹配时提出建议':'允许模型读取本次内容处理的材料'}
            <small>{optionalContent
              ?contentConfigured?`可选。仅在需要建议时，将处理要求和候选字段名或路径发给 ${contentProcessing.model}。材料正文留在本机。`:'本地服务尚未配置模型，仍可由本地工具或人工处理。'
              :modelConfigured?`本次绑定的普通内容处理材料和要求将发送给 OpenAI 的 ${contentProcessing.model}。`:'本地服务尚未配置模型。'}</small>
            {hasDispatch&&!optionalContent&&<small>同时授权按需委派步骤在规则无法匹配时发送处理要求和候选字段名或路径，材料正文留在本机。</small>}
          </span>
        </label>}
        {optionalContent&&<p className="authorization-note">不勾选也可以运行，规则无法匹配时由你确认处理依据。</p>}
        {!!contentProcessing.requests?.length&&<ul className="authorization-materials" aria-label={hasDispatch?'内容处理材料和授权范围':'提交给内容模型的材料和处理要求'}>
          {contentProcessing.requests.map((request,index)=>{
            const {operation}=resolveExecutionStep(plan?.workflow,plan?.checked.purpose_trace,request.node);
            return <li key={request.node}>
              <strong>{stepLabel(request.node)||`第 ${index+1} 项内容处理`}</strong>
            <p>{request.instruction}</p>
            {request.agent?.dispatch&&<p>{businessGoalLabel(request.agent.dispatch)}。本地优先，最多请求 1 次 AI 建议。</p>}
              {request.agent&&!request.agent.dispatch&&<p>允许使用{request.agent.tools.map(runToolLabel).join('、')}。
                最多 {request.agent.max_model_calls} 次模型调用、{request.agent.max_tool_calls} 次工具调用。
                {request.agent.max_tokens && <>本步骤的模型用量上限为 {request.agent.max_tokens.toLocaleString()} 个词元（token）。</>}</p>}
              <ul>{request.materials.map((material,materialIndex)=>{
                const {producer,filename}=material;
                const explicitLabel=material.label?.trim();
                const authored=operation?.kind==='content'?operation.inputs[material.name]?.label?.trim():undefined;
                const label=authored||(explicitLabel===material.name?undefined:explicitLabel);
                const kind=CONTENT_TYPES[material.kind as ContentKind]??'材料';
                const source=producer&&purposeSourceLabel(plan?.workflow,plan?.checked.purpose_trace,producer);
                const visibleFilename=producer&&filename?.replace(/\.[^.]+$/,'')===producer.node?undefined:filename;
                return <li key={material.name}>
                  {label||`${kind} ${materialIndex+1}`}
                  {material.workspace_path&&<> · <code>{material.workspace_path}</code></>}
                  {producer&&<> · 来自{source||'前序步骤'}{visibleFilename&&` · ${visibleFilename}`}</>}
                  {!!material.mime_types?.length&&<> · {material.mime_types.map(type=>type.replace(/^image\//,'').toUpperCase()).join(' / ')}</>}
                </li>;
              })}</ul>
            </li>;
          })}
        </ul>}
      </>}
      <details className="authorization-version">
        <summary>技术详情</summary>
        <p>执行版本 <code>{plan?.checked.execution_version??version}</code></p>
        {computerSteps.length>0&&<p>应用能力编号 <code>{computerSteps.map(step=>step.capability).join('、')}</code></p>}
        {contentProcessing?.requests?.map((request,index)=>!!request.agent?.max_tokens&&<p key={request.node}>
          {stepLabel(request.node)||`第 ${index+1} 项内容处理`} · 模型用量上限 {request.agent.max_tokens} token</p>)}
      </details>
      <div className="authorization-actions">
        {pauseBefore.size>0&&<span role="status">已选 {pauseBefore.size} 个停点</span>}
        <button className="button secondary" type="button" onClick={onClose}>取消</button>
        {(!canExecute||missingModel)&&<button type="button" className="button secondary permission-jump"
          onClick={reviewPermissions}>{missingModel?'查看缺少的配置':'查看待确认权限'}</button>}
        <button className="button primary" disabled={!canExecute||missingModel}>{grantsNeeded
          ? <><ShieldCheck size={15}/>授权并执行</> : <><Play size={15}/>按计划执行</>}</button></div>
    </form>
  </dialog>;
}
