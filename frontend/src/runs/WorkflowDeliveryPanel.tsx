import {useEffect,useState} from 'react';
import {History,Pin,RotateCcw,Trash2} from 'lucide-react';
import {api} from '../shared/api';
import {errorFailure} from '../shared/failures';
import {CONTENT_TYPES} from '../workflows/content';
import {isManagedArtifactPath,artifactDownloadName,purposeSourceLabel,runHistoryLabels,resolveRunStep} from './runLabels';
import {nodeArtifact,type CleanupDelivery,type DeliverySnapshot,type Run,type RunSummary,type WorkflowDeliveries} from './types';
import RunOutputValue from './RunOutputValue';

const states:Record<DeliverySnapshot['state'],string>={
  pending:'交付快照待归档',available:'快照可用',failed:'交付快照归档失败',cleaned:'快照已清理',unavailable:'历史内容不可用',none:'此运行没有声明交付物',
};
const runPath=(id:string)=>`deliveries/runs/${encodeURIComponent(id)}`;

function SnapshotItems({snapshot,run}:{snapshot:DeliverySnapshot;run?:Run}){
  return <div className="delivery-snapshot-items">
    {snapshot.items.map(item=>{
      const ref=item.author_source??item.source;
      const source=run&&(purposeSourceLabel(run.purpose_document,run.purpose_trace,ref)||resolveRunStep(run,item.source.node)?.label);
      const artifact=run?.outputs[item.source.node];
      const managed=nodeArtifact(artifact)?isManagedArtifactPath(artifact.path):item.file?.name.replace(/\.[^.]+$/,'')===item.source.node;
      const file=item.file&&managed?{...item.file,name:artifactDownloadName(item.file.name,item.name)}:item.file;
      return <article key={item.name} className="run-output-item">
        <h4>{item.name}</h4>
        <small>{CONTENT_TYPES[item.kind]}{source&&` · 来自${source}`}</small>
        {snapshot.state==='available'&&<RunOutputValue kind={item.kind} label={item.name} value={item.value} file={file}
          path={file?`${runPath(snapshot.run_id)}/outputs/${encodeURIComponent(item.source.node)}/${encodeURIComponent(item.source.output)}`:undefined}/>}
        <details className="intermediate-files"><summary>技术详情</summary><p>执行步骤 <code>{item.source.node}</code> · 输出 <code>{item.source.output}</code></p></details>
      </article>;
    })}
  </div>;
}

function CleanupPreview({preview,busy,label,onCancel,onConfirm}:{
  preview:CleanupDelivery;busy:boolean;label:(id:string)=>string;onCancel:()=>void;onConfirm:(ids:string[])=>void;
}){
  const [selected,setSelected]=useState(()=>new Set(preview.candidates.map(candidate=>candidate.run_id)));
  const candidates=preview.candidates.filter(candidate=>selected.has(candidate.run_id));
  const totals=candidates.reduce((sum,item)=>({files:sum.files+item.files,bytes:sum.bytes+item.bytes}),{files:0,bytes:0});
  return <section className="delivery-cleanup-preview" aria-label="清理预览">
    {preview.candidates.length?<>
      <strong>待清理 {totals.files} 个受管文件 · {totals.bytes.toLocaleString()} B</strong>
      <ul>{preview.candidates.map(item=><li key={item.run_id}><label>
        <input type="checkbox" checked={selected.has(item.run_id)} disabled={busy} onChange={event=>{
          const next=new Set(selected);
          if(event.target.checked)next.add(item.run_id);
          else next.delete(item.run_id);
          setSelected(next);
        }}/>{label(item.run_id)} · {item.files} 个文件 · {item.bytes.toLocaleString()} B
      </label></li>)}</ul>
    </>:<p>暂无可清理的受管文件。</p>}
    <div className="delivery-actions">
      <button type="button" className="button secondary" disabled={busy} onClick={onCancel}>关闭预览</button>
      {!!preview.candidates.length&&<button type="button" className="button secondary" disabled={busy||!candidates.length}
        onClick={()=>onConfirm(candidates.map(item=>item.run_id))}>确认清理</button>}
    </div>
  </section>;
}

export default function WorkflowDeliveryPanel({workflowId,run,active,history=[]}:{workflowId?:string;run:Run|null;active:boolean;history?:RunSummary[]}){
  const [catalog,setCatalog]=useState<WorkflowDeliveries|null>(null);
  const [current,setCurrent]=useState<DeliverySnapshot|null>(null);
  const [selected,setSelected]=useState('');
  const [refresh,setRefresh]=useState(0);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[notice,setNotice]=useState('');
  const [cleanup,setCleanup]=useState<CleanupDelivery|null>(null);
  const runId=run?.run_id;
  const hasDeclarations=!!run?.workflow?.deliverables?.length;
  const refreshFeed=()=>setRefresh(value=>value+1);
  useEffect(()=>{
    if(!active)return;
    const request=new AbortController();
    const failures:Promise<unknown>[]=[];
    if(workflowId)failures.push(api<WorkflowDeliveries>(`deliveries/workflows/${encodeURIComponent(workflowId)}`,undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setCatalog(result);}));
    if(runId&&hasDeclarations)failures.push(api<DeliverySnapshot>(runPath(runId),undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setCurrent(result);}));
    if(failures.length)void Promise.allSettled(failures).then(results=>{
      if(request.signal.aborted)return;
      const failed=results.find(result=>result.status==='rejected');
      setError(failed?.status==='rejected'?errorFailure(failed.reason).message:'');
    });
    return ()=>request.abort();
  },[active,workflowId,runId,run?.status,hasDeclarations,refresh]);

  const latest=catalog?.workflow_id===workflowId?catalog?.latest||null:null;
  const others=new Map<string,DeliverySnapshot>();
  if(catalog?.workflow_id===workflowId)for(const item of catalog?.history||[])if(item.run_id!==latest?.run_id)others.set(item.run_id,item);
  const currentRun=current?.run_id===runId?current:null;
  if(currentRun&&currentRun.run_id!==latest?.run_id)others.set(currentRun.run_id,currentRun);
  const snapshot=others.get(selected)||latest||currentRun;
  const currentStatus=currentRun&&currentRun.run_id!==snapshot?.run_id&&currentRun.state!=='available'&&currentRun.state!=='none'?currentRun:null;
  const runs=run&&!history.some(item=>item.run_id===run.run_id)?[...history,{...run,
    workflow_name:run.purpose_document?.name??run.workflow?.name,started_utc:run.started_utc??''}]:history;
  const runLabels=runHistoryLabels(runs);
  const deliveryIds=new Set([...(latest?[latest.run_id]:[]),...others.keys(),...(cleanup?.candidates.map(item=>item.run_id)??[])]);
  const deliveryLabels=new Map([...deliveryIds].map((id,index)=>[id,runLabels.get(id)||`交付记录 ${index+1}`]));
  const deliveryLabel=(id:string)=>deliveryLabels.get(id)||'交付记录';

  async function mutate<T>(action:()=>Promise<T>,complete:(result:T)=>void){
    if(busy)return;
    setBusy(true);setError('');setNotice('');
    try{complete(await action());}
    catch(failure){setError(errorFailure(failure).message);}
    finally{setBusy(false);}
  }
  function retry(item:DeliverySnapshot){
    void mutate(()=>api<DeliverySnapshot>(`${runPath(item.run_id)}/retry`,{}),result=>{
      if(result.run_id===runId)setCurrent(result);
      refreshFeed();
    });
  }
  if(!active||(!workflowId&&!runId))return null;
  return <section className="workflow-delivery-results" aria-label="交付快照">
    {(snapshot||hasDeclarations)&&<>
      <header><History size={16} aria-hidden="true"/><h3>{snapshot?.run_id===latest?.run_id&&latest?'最近成功交付':'交付快照'}</h3></header>
      {others.size>0&&(others.size>1||latest)&&<label className="delivery-version-selector">
        <span>交付版本</span>
        <select aria-label="交付版本" value={others.has(selected)?selected:''} disabled={busy} onChange={event=>setSelected(event.target.value)}>
          <option value="">{latest?`最近成功 · ${deliveryLabel(latest.run_id)}`:'本次运行'}</option>
          {[...others.values()].map(item=><option key={item.run_id} value={item.run_id}>
            {deliveryLabel(item.run_id)} · {states[item.state]}{item.pinned?' · 已保留':''}
          </option>)}
        </select>
      </label>}
      {snapshot?<>
        <p className="delivery-version-status" role="status">{deliveryLabel(snapshot.run_id)} · {states[snapshot.state]}{snapshot.pinned?' · 已保留':''}</p>
        <div className="delivery-actions">
          {snapshot.state==='available'&&<button type="button" className="button secondary" disabled={busy} onClick={()=>{
            const id=snapshot.run_id;
            void mutate(()=>api<DeliverySnapshot>(`${runPath(id)}/pin`,{pinned:!snapshot.pinned}),result=>{
              if(result.run_id===runId)setCurrent(result);
              setCatalog(value=>value?{...value,latest:value.latest?.run_id===id?result:value.latest,
                history:value.history.map(item=>item.run_id===id?result:item)}:value);
              refreshFeed();
            });
          }}><Pin size={14}/>{snapshot.pinned?'取消保留':'保留此版本'}</button>}
          {snapshot.can_retry&&<button type="button" className="button secondary" disabled={busy} onClick={()=>retry(snapshot)}><RotateCcw size={14}/>重试归档</button>}
        </div>
        <SnapshotItems snapshot={snapshot} run={run?.run_id===snapshot.run_id?run:undefined}/>
        <details className="intermediate-files"><summary>运行标识</summary><code>{snapshot.run_id}</code></details>
      </>:!error&&<p className="delivery-version-status" role="status">正在读取交付快照…</p>}
      {currentStatus&&<div className="delivery-version-status"><span>本次运行 · {states[currentStatus.state]}</span>
        {currentStatus.can_retry&&<button type="button" className="button secondary" disabled={busy} onClick={()=>retry(currentStatus)}>重试本次归档</button>}
      </div>}
    </>}
    <div className="delivery-actions">
      <button type="button" className="button secondary" disabled={busy||!!cleanup} onClick={()=>void mutate(
        ()=>api<CleanupDelivery>('deliveries/cleanup'),setCleanup)}><Trash2 size={14}/>清理可回收的临时文件</button>
    </div>
    {cleanup&&<CleanupPreview preview={cleanup} busy={busy} label={deliveryLabel} onCancel={()=>setCleanup(null)} onConfirm={ids=>void mutate(
      ()=>api<CleanupDelivery>('deliveries/cleanup',{run_ids:ids}),result=>{
        setCleanup(null);setNotice(`已清理 ${result.files} 个受管文件，释放 ${result.bytes.toLocaleString()} B。`);refreshFeed();
      })}/>}
    {notice&&<small role="status">{notice}</small>}
    {error&&<small className="goal-name-error" role="alert">{error}</small>}
  </section>;
}
