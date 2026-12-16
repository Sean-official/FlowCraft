import {useEffect,useState} from 'react';
import {History,Pin,RotateCcw,Trash2} from 'lucide-react';
import {api} from '../shared/api';
import {errorFailure} from '../shared/failures';
import {CONTENT_TYPES} from '../workflows/content';
import {artifactDownloadName,isManagedArtifactPath,purposeSourceLabel,runHistoryLabels,resolveRunStep,resultLocation} from './runLabels';
import {nodeArtifact,type CleanupDelivery,type DeliverySnapshot,type Run,type RunSummary,type WorkflowDeliveries} from './types';
import RunOutputValue,{resultFileSize} from './RunOutputValue';

const states:Record<DeliverySnapshot['state'],string>={
  pending:'尚未保存',available:'可查看和下载',failed:'保存失败',cleaned:'已清理',unavailable:'文件或内容已无法读取',none:'没有设置要交付的成果',
};
const runPath=(id:string)=>`deliveries/runs/${encodeURIComponent(id)}`;

function deliveryItems(snapshot:DeliverySnapshot,run:Run|null,workspace?:string){
  const current=run?.run_id===snapshot.run_id?run:null;
  return snapshot.items.map(item=>{
    const ref=item.author_source??item.source;
    const source=current&&(purposeSourceLabel(current.purpose_document,current.purpose_trace,ref)||resolveRunStep(current,item.source.node)?.label);
    const stepOutput=current?.outputs[item.source.node];
    const artifact=nodeArtifact(stepOutput)?stepOutput:stepOutput?.[item.source.output];
    const local=nodeArtifact(artifact)?resultLocation(artifact.path,workspace):undefined;
    const original=local&&!isManagedArtifactPath(local)?local:undefined;
    const file=item.file&&!original?{...item.file,name:artifactDownloadName(item.file.name,item.name)}:item.file;
    return {item,source,artifact,original,file};
  });
}

function CleanupPreview({preview,busy,label,onCancel,onConfirm}:{
  preview:CleanupDelivery;busy:boolean;label:(id:string)=>string;onCancel:()=>void;onConfirm:(ids:string[])=>void;
}){
  const [selected,setSelected]=useState(()=>new Set(preview.candidates.map(candidate=>candidate.run_id)));
  const candidates=preview.candidates.filter(candidate=>selected.has(candidate.run_id));
  const totals=candidates.reduce((sum,item)=>({files:sum.files+item.files,bytes:sum.bytes+item.bytes}),{files:0,bytes:0});
  return <section className="delivery-cleanup-preview" aria-label="清理预览">
    {preview.candidates.length?<>
      <strong>选中了 {totals.files} 个文件（{resultFileSize(totals.bytes)}）</strong>
      <ul>{preview.candidates.map(item=><li key={item.run_id}><label>
        <input type="checkbox" checked={selected.has(item.run_id)} disabled={busy} onChange={event=>{
          const next=new Set(selected);
          if(event.target.checked)next.add(item.run_id);
          else next.delete(item.run_id);
          setSelected(next);
        }}/>{label(item.run_id)} · {item.files} 个文件 · {resultFileSize(item.bytes)}
      </label></li>)}</ul>
    </>:<p>暂无可清理的文件。</p>}
    <div className="delivery-actions">
      <button type="button" className="button secondary" disabled={busy} onClick={onCancel}>关闭预览</button>
      {!!preview.candidates.length&&<button type="button" className="button secondary" disabled={busy||!candidates.length}
        onClick={()=>onConfirm(candidates.map(item=>item.run_id))}>确认清理选中的文件</button>}
    </div>
  </section>;
}

export default function WorkflowDeliveryPanel({workflowId,run,active,history=[],workspace,onCurrent,currentOnly}:{
  workflowId?:string;run:Run|null;active:boolean;history?:RunSummary[];workspace?:string;
  onCurrent?:(snapshot:DeliverySnapshot|null)=>void;currentOnly?:boolean;
}){
  const [catalog,setCatalog]=useState<WorkflowDeliveries|null>(null);
  const [current,setCurrent]=useState<DeliverySnapshot|null>(null);
  const [selection,setSelection]=useState<{runId?:string;deliveryId:string}>();
  const [refresh,setRefresh]=useState(0);
  const [error,setError]=useState(''),[busy,setBusy]=useState(false),[notice,setNotice]=useState('');
  const [cleanup,setCleanup]=useState<CleanupDelivery|null>(null);
  const runId=run?.run_id;
  const selected=selection?.runId===runId?selection?.deliveryId??'':'';
  const hasDeclarations=!!(run?.workflow?.deliverables?.length||run?.purpose_document?.deliverables.length);
  const refreshFeed=()=>setRefresh(value=>value+1);
  useEffect(()=>{
    if(!active)return;
    const request=new AbortController();
    const reads:Promise<unknown>[]=[];
    setError('');
    if(workflowId)reads.push(api<WorkflowDeliveries>(`deliveries/workflows/${encodeURIComponent(workflowId)}`,undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setCatalog(result);})
      .catch(error=>{if(!request.signal.aborted)setCatalog(null);throw error;}));
    if(runId&&hasDeclarations)reads.push(api<DeliverySnapshot>(runPath(runId),undefined,request.signal)
      .then(result=>{if(!request.signal.aborted)setCurrent(result);})
      .catch(error=>{if(!request.signal.aborted)setCurrent(null);throw error;}));
    if(reads.length)void Promise.allSettled(reads).then(results=>{
      if(request.signal.aborted)return;
      if(results.some(result=>result.status==='rejected'))setError('部分交付记录暂时无法读取。');
    });
    return ()=>request.abort();
  },[active,workflowId,runId,run?.status,hasDeclarations,refresh]);

  const deliveries=catalog?.workflow_id===workflowId?catalog:null;
  const latest=deliveries?.latest??null;
  const records=new Map<string,DeliverySnapshot>();
  for(const item of deliveries?.history??[])records.set(item.run_id,item);
  if(latest)records.set(latest.run_id,latest);
  const currentRun=current?.run_id===runId?current:null;
  const currentSnapshot=hasDeclarations&&runId?(currentRun??records.get(runId)??null):null;
  useEffect(()=>{
    if(active&&runId)onCurrent?.(currentSnapshot);
  },[active,runId,currentSnapshot,onCurrent]);
  const defaultSnapshot=runId?currentSnapshot:latest??records.values().next().value??null;
  if(defaultSnapshot)records.delete(defaultSnapshot.run_id);
  const snapshot=records.get(selected)??defaultSnapshot;
  const items=snapshot?.state==='available'?deliveryItems(snapshot,run,workspace):[];
  const runs=run&&!history.some(item=>item.run_id===run.run_id)?[...history,{...run,
    workflow_name:run.purpose_document?.name??run.workflow?.name,started_utc:run.started_utc??''}]:history;
  const runLabels=runHistoryLabels(runs);
  const deliveryIds=new Set([...(defaultSnapshot?[defaultSnapshot.run_id]:[]),...records.keys(),...(cleanup?.candidates.map(item=>item.run_id)??[])]);
  const deliveryLabels=new Map([...deliveryIds].map((id,index)=>[id,runLabels.get(id)||`历史记录 ${index+1}`]));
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
  return <section className="workflow-delivery-results" aria-label="交付成果">
    {(snapshot||hasDeclarations||records.size>0)&&<>
      <header><History size={16} aria-hidden="true"/><h3>交付成果</h3></header>
      {records.size>0&&<label className="delivery-version-selector">
        <span>查看哪次交付</span>
        <select value={records.has(selected)?selected:''} disabled={busy}
          onChange={event=>setSelection({runId,deliveryId:event.target.value})}>
          <option value="">{runId?'本次运行':'最新交付记录'}</option>
          {[...records.values()].map(item=><option key={item.run_id} value={item.run_id}>
            {deliveryLabel(item.run_id)} · {states[item.state]}{item.pinned?' · 已保留':''}
          </option>)}
        </select>
      </label>}
      {snapshot?<>
        <p className="delivery-version-status" role="status">
          {snapshot.run_id===runId?'本次运行':deliveryLabel(snapshot.run_id)} · {snapshot.state==='available'
            ?`已保存 ${snapshot.items.length} 项成果`:states[snapshot.state]}{snapshot.pinned?' · 已保留':''}
        </p>
        {snapshot.state==='available'&&<div className="delivery-snapshot-items" key={snapshot.run_id}>
          {items.map(({item,source,file,original})=><article key={item.name} className="run-output-item">
            <h4>{item.name}</h4>
            <small>{source?`来自${source}`:CONTENT_TYPES[item.kind]}</small>
            <RunOutputValue kind={item.kind} label={item.name} value={item.value} file={file}
              path={file?`${runPath(snapshot.run_id)}/outputs/${encodeURIComponent(item.source.node)}/${encodeURIComponent(item.source.output)}`:undefined}
              location={file?(original||'已保存到本次交付记录'):undefined}/>
          </article>)}
        </div>}
        {!!snapshot.items.length&&snapshot.state!=='available'&&<ul className="delivery-expected-items" aria-label="此记录中的成果">
          {snapshot.items.map(item=><li key={item.name}>{item.name}</li>)}
        </ul>}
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
          {snapshot.can_retry&&<button type="button" className="button secondary" disabled={busy} onClick={()=>retry(snapshot)}><RotateCcw size={14}/>重新保存交付成果</button>}
        </div>
        <details key={`details-${snapshot.run_id}`} className="intermediate-files">
          <summary>交付技术详情</summary>
          <p>运行编号 <code>{snapshot.run_id}</code></p>
          {items.map(({item,artifact,original,file})=><div key={item.name}>
            <strong>{item.name}</strong>
            <p>执行步骤 <code>{item.source.node}</code> · 输出 <code>{item.source.output}</code></p>
            {nodeArtifact(artifact)&&artifact.path!==original&&<p>记录路径 <code>{artifact.path}</code></p>}
            {file?.name!==item.file?.name&&<p>记录中的文件名 <code>{item.file?.name}</code></p>}
          </div>)}
        </details>
      </>:!error&&<p className="delivery-version-status" role="status">{hasDeclarations?'正在读取交付成果…':'这次运行没有设置要交付的成果。'}</p>}
    </>}
    {!currentOnly&&<details className="intermediate-files"><summary>管理历史文件</summary>
      <div className="delivery-actions">
        <button type="button" className="button secondary" disabled={busy||!!cleanup} onClick={()=>void mutate(
          ()=>api<CleanupDelivery>('deliveries/cleanup'),setCleanup)}><Trash2 size={14}/>查看可清理的文件</button>
      </div>
      {cleanup&&<CleanupPreview preview={cleanup} busy={busy} label={deliveryLabel} onCancel={()=>setCleanup(null)} onConfirm={ids=>void mutate(
        ()=>api<CleanupDelivery>('deliveries/cleanup',{run_ids:ids}),result=>{
          setCleanup(null);setNotice(`已清理 ${result.files} 个文件，释放 ${resultFileSize(result.bytes)}。`);refreshFeed();
        })}/>}
      {notice&&<small role="status">{notice}</small>}
    </details>}
    {error&&<div className="delivery-actions"><small className="goal-name-error" role="alert">{error}</small>
      <button type="button" className="button secondary" disabled={busy} onClick={refreshFeed}>重新读取交付记录</button>
    </div>}
  </section>;
}
