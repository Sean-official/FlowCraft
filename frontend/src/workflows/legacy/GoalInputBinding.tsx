import {useEffect,useState} from 'react';
import {api} from '../../shared/api';
import {CONTENT_TYPES} from '../content';
import type {ContentKind} from '../content';
import type {DeliverySnapshot,RunSummary} from '../../runs/types';
import type {GoalNodeSpec,GoalOutputRef,InputValue,V3WorkflowSpec} from './types';
import type {OutputRef} from '../types';
import {referenceProblem} from './authoring';
import {outputContent} from './outputs';

const keyOf=(ref:OutputRef)=>`${ref.node}.${ref.output}`;
const historyTime=new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});

function TableColumns({name,columns,selected,locked,onChange}:{
  name:string;columns:string[];selected:string[];locked:boolean;onChange:(columns:string[])=>void;
}){
  const joined=selected.join('\n');
  const [typed,setTyped]=useState(joined);
  useEffect(()=>{setTyped(joined);},[joined]);
  return <details className="goal-input-columns">
    <summary>{selected.length?`表格列（${selected.length}）`:'选择表格列'}</summary>
    {columns.length?<fieldset aria-label={`输入 ${name} 的表格列`} className="table-column-options">
      {[...new Set([...columns,...selected])].map(column=><label key={column}>
        <input type="checkbox" disabled={locked} checked={selected.includes(column)} onChange={event=>{
          onChange(event.target.checked?[...selected,column]:selected.filter(item=>item!==column));
        }}/>{column}
      </label>)}
    </fieldset>:<textarea aria-label={`输入 ${name} 的表格列`} rows={3} value={typed} disabled={locked}
      placeholder="每行填写一个列名" onChange={event=>setTyped(event.target.value)} onBlur={()=>{
        const names=[...new Set(typed.split(/\r?\n/).map(line=>line.trim()).filter(Boolean))];
        setTyped(names.join('\n'));onChange(names);
      }}/>}
  </details>;
}

function ArchivePicker({name,value,expected,history,locked,onChoose,onColumns}:{
  name:string;value?:GoalOutputRef;expected?:ContentKind;history:RunSummary[];locked:boolean;
  onChoose:(value:GoalOutputRef)=>void;onColumns:(columns:string[])=>void;
}){
  const savedId=value?.run_id||'';
  const [runId,setRunId]=useState(savedId);
  const [snapshot,setSnapshot]=useState<DeliverySnapshot|null>(null);
  const [status,setStatus]=useState('');
  useEffect(()=>{setRunId(savedId);},[savedId]);
  useEffect(()=>{
    setSnapshot(null);setStatus('');
    if(!runId)return;
    const request=new AbortController();
    setStatus('正在读取交付清单…');
    void api<DeliverySnapshot>(`deliveries/runs/${encodeURIComponent(runId)}`,undefined,request.signal).then(result=>{
      if(request.signal.aborted)return;
      setSnapshot(result);
      setStatus(result.state==='available'?'':'此运行的交付快照暂不可用。');
    }).catch(()=>{if(!request.signal.aborted)setStatus('无法读取此运行的交付快照。');});
    return ()=>request.abort();
  },[runId]);
  const runs=history.filter(item=>item.status==='SUCCEEDED');
  const items=snapshot?.state==='available'?snapshot.items.filter(item=>!expected||item.kind===expected):[];
  const current=value&&savedId===runId?items.find(item=>keyOf(item.source)===keyOf(value)):undefined;
  return <>
    <select aria-label={`输入 ${name} 的历史运行`} value={runId} disabled={locked} onChange={event=>setRunId(event.target.value)}>
      <option value="">选择历史运行</option>
      {savedId&&!runs.some(run=>run.run_id===savedId)&&<option value={savedId}>{savedId.slice(0,8)}</option>}
      {runs.map(run=>{
        const date=Date.parse(run.started_utc);
        return <option key={run.run_id} value={run.run_id}>{Number.isNaN(date)?'执行记录':historyTime.format(date)} · {run.run_id.slice(0,8)}</option>;
      })}
    </select>
    {!!items.length&&<select aria-label={`输入 ${name} 的历史交付物`} disabled={locked} value={current?keyOf(current.source):''}
      onChange={event=>{
        const choice=items.find(item=>keyOf(item.source)===event.target.value);
        if(choice)onChoose({...choice.source,run_id:runId});
      }}>
      <option value="">选择交付物</option>
      {items.map(item=><option value={keyOf(item.source)} key={item.name}>{item.name} · {CONTENT_TYPES[item.kind]}</option>)}
    </select>}
    {status&&<small className="field-help" role="status">{status}</small>}
    {snapshot?.state==='available'&&!items.length&&<small className="field-help">此运行没有符合输入类型的交付物。</small>}
    {current?.kind==='table'&&<TableColumns name={name} columns={current.file?.preview?.columns||[]} selected={value?.columns||[]}
      locked={locked} onChange={onColumns}/>}
  </>;
}

export default function GoalInputBinding({name,value,goal,workflow,options,columnsFor,history,locked,onChange,onBlur}:{
  name:string;value:InputValue;goal:GoalNodeSpec;workflow:V3WorkflowSpec;options:OutputRef[];
  columnsFor:(ref:OutputRef)=>string[];history:RunSummary[];locked:boolean;
  onChange:(value:InputValue,text?:boolean)=>void;onBlur:()=>void;
}){
  const [pickingArchive,setPickingArchive]=useState(false);
  const ref=typeof value==='string'?undefined:value;
  const origin=pickingArchive||ref?.run_id?'archive':ref?'reference':'literal';
  const content=(ref:OutputRef)=>{
    const producer=workflow.nodes.find(node=>node.id===ref.node);
    return producer&&outputContent(producer,ref.output);
  };
  const expected=goal.input_types?.[name];
  const candidates=options.filter(choice=>!expected||content(choice)===expected);
  const currentMissing=ref&&!ref.run_id&&!candidates.some(choice=>keyOf(choice)===keyOf(ref));
  const problem=ref?referenceProblem(workflow,goal,name,ref):'';
  const setColumns=(columns:string[])=>{
    if(!ref)return;
    const {columns:old,...source}=ref;
    if(JSON.stringify(old||[])!==JSON.stringify(columns))onChange(columns.length?{...source,columns}:source);
  };
  return <>
    {(options.length>0||history.length>0||ref)&&<select aria-label={`输入 ${name} 的来源`} value={origin} disabled={locked}
      onBlur={onBlur} onChange={event=>{
        const kind=event.target.value;
        setPickingArchive(kind==='archive');
        if(kind==='literal')onChange('');
        else if(kind==='reference'&&candidates[0])onChange(candidates[0]);
      }}>
      <option value="literal">直接填写</option>
      {(options.length>0||origin==='reference')&&<option value="reference" disabled={!candidates.length&&origin!=='reference'}>引用节点输出</option>}
      {(history.length>0||origin==='archive')&&<option value="archive">历史交付物</option>}
    </select>}
    {origin==='archive'?<ArchivePicker name={name} value={ref?.run_id?ref:undefined} expected={expected} history={history} locked={locked}
      onChoose={choice=>{setPickingArchive(false);onChange(choice);}} onColumns={setColumns}/>:
      origin==='reference'&&ref?<>
        <select aria-label={`输入 ${name}`} aria-invalid={!!problem||undefined} disabled={locked} onBlur={onBlur} value={keyOf(ref)}
          onChange={event=>{
            const choice=candidates.find(item=>keyOf(item)===event.target.value);
            if(choice)onChange(choice);
          }}>
          {currentMissing&&<option value={keyOf(ref)} disabled>{ref.node} → {ref.output} · {problem||'来源已不可用'}</option>}
          {candidates.map(choice=>{
            const kind=content(choice);
            return <option value={keyOf(choice)} key={keyOf(choice)}>{choice.node} → {choice.output}{kind?` · ${CONTENT_TYPES[kind]}`:''}</option>;
          })}
        </select>
        {problem&&<small role="alert" className="goal-name-error">{problem}</small>}
        {content(ref)==='table'&&!ref.output.includes('.')&&<TableColumns name={name} columns={columnsFor(ref)} selected={ref.columns||[]}
          locked={locked} onChange={setColumns}/>}
      </>:<input aria-label={`输入 ${name}`} value={typeof value==='string'?value:''} maxLength={2048} disabled={locked}
        placeholder="项目文件相对路径或文本" onBlur={onBlur} onChange={event=>onChange(event.target.value,true)}/>}
  </>;
}
