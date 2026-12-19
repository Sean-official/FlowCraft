import {useState} from 'react';
import {ListChecks, PencilLine, Plus, Trash2, X} from 'lucide-react';
import type {BusinessGoal, PurposeFixedNode} from '../types';
import './goal-checks.css';

type Kind = BusinessGoal['kind'];
type Segment = {index:boolean;text:string};
const titles:Record<Kind,string>={filter_eq:'筛选条件',sum:'求和列',selection:'提取路径',match_once:'逐行匹配'};
const choices:Record<string,Kind[]>={'data.transform':['filter_eq','sum'],'data.join':['match_once'],'json.select':['selection']};
const emptySegment=():Segment=>({index:false,text:''});

export function businessGoalLabel(goal:BusinessGoal) {
  switch(goal.kind){
    case 'filter_eq':return `只保留「${goal.column}」等于「${goal.value}」的行`;
    case 'sum':return `按「${goal.column}」求和`;
    case 'selection':return '提取 '+goal.path.map(p=>typeof p==='number'?`第 ${p+1} 项`:`「${p}」`).join(' › ');
    case 'match_once':return '左表每行在右表恰好匹配一行'+(goal.row_id?`，且「${goal.row_id}」非空且唯一`:'');
  }
}

function CheckForm({kind,initial,save,cancel}:{kind:Kind;initial?:BusinessGoal;save:(g:BusinessGoal)=>void;cancel:()=>void}){
  const [column,setColumn]=useState(initial&&'column' in initial?initial.column:initial?.kind==='match_once'?initial.row_id??'':'');
  const [value,setValue]=useState(initial?.kind==='filter_eq'?initial.value:'');
  const [path,setPath]=useState<Segment[]>(()=>initial?.kind==='selection'?initial.path.map(p=>
    ({index:typeof p==='number',text:typeof p==='number'?String(p+1):p})):[emptySegment()]);
  const setSegment=(index:number,segment:Segment)=>setPath(path.map((p,i)=>i===index?segment:p));
  const valid=(s:string)=>!!s.trim()&&!/[\p{Cc}\p{Cf}]|(?:sk|rk)-[\w-]{10,}|[0-9a-f]{48,}|https?:\/\/|[\\]|^\/|\bbearer\s+\S+|\b(?:password|secret|token|api[_-]?key)\s*[:=]\s*\S+/iu.test(s.trim());
  const ready=kind==='selection'?path.every(p=>p.index?/^[1-9]\d*$/.test(p.text)&&Number(p.text)<=2147483648:valid(p.text))
    :valid(column)&&(kind!=='filter_eq'||valid(value));
  const submit=()=>{
    if (!ready) return;
    if(kind==='selection')save({kind,path:path.map(p=>p.index?Number(p.text)-1:p.text.trim())});
    if(kind==='sum')save({kind,column:column.trim()});
    if(kind==='match_once')save({kind,row_id:column.trim()});
    if(kind==='filter_eq')save({kind,column:column.trim(),value:value.trim()});
  };
  return <div className="goal-field-edit" role="group" aria-label={`设置${titles[kind]}要求`}>
    {kind==='selection'?<>
      {path.map((p,i)=><div key={i} className="goal-path-segment">
        <select aria-label={`第 ${i+1} 层类型`} value={p.index?'index':'key'}
          onChange={e=>setSegment(i,{index:e.target.value==='index',text:''})}>
          <option value="key">字段</option><option value="index">第几项</option>
        </select>
        <input aria-label={`第 ${i+1} 层${p.index?'序号':'字段名'}`} maxLength={p.index?10:120}
          inputMode={p.index?'numeric':'text'} value={p.text} placeholder={p.index?'从 1 开始':'字段名'}
          onChange={e=>setSegment(i,{...p,text:e.target.value})}/>
        {path.length>1&&<button type="button" className="button secondary" aria-label={`移除第 ${i+1} 层`}
          onClick={()=>setPath(path.filter((_,k)=>i!==k))}><X size={14}/></button>}
      </div>)}
      {path.length<16&&<button type="button" className="button secondary" onClick={()=>setPath([...path,emptySegment()])}>
        <Plus size={13}/>下一层</button>}
    </>:<>
      <label>{kind==='sum'?'要求求和的列':kind==='match_once'?'左表的记录编号列':'要求筛选的列'}
        <input value={column} maxLength={120} placeholder={kind==='sum'?'如 预计分钟':kind==='match_once'?'如 作业编号':'如 提交状态'} onChange={e=>setColumn(e.target.value)}/>
      </label>
      {kind==='match_once'&&<small>用这列区分每条记录。空白或重复时暂停，不会自动去重。</small>}
      {kind==='filter_eq'&&<label>应等于的文字
        <input value={value} maxLength={120} placeholder="如 待提交" onChange={e=>setValue(e.target.value)}/>
      </label>}
    </>}
    {!ready&&(column.trim()&&value.trim()||kind==='sum'&&column.trim()||kind==='selection'&&path.every(p=>p.text))&&
      <small role="status">{kind==='selection'?'请填写字段名称或从 1 开始的序号。':'请使用简短的文字，避免填写路径或凭据。'}</small>}
    <div className="goal-actions">
      <button type="button" className="button primary" onClick={submit} disabled={!ready}>保存要求</button>
      <button type="button" className="button secondary" onClick={cancel}>取消</button>
    </div>
  </div>;
}

export default function GoalCheckSettings({node,readOnly,onChange}:{
  node:PurposeFixedNode;readOnly?:boolean;onChange:(node:PurposeFixedNode)=>void;
}) {
  const [editing,setEditing]=useState<Kind>();
  const goals=node.goal_checks??[];
  const match=goals.find(g=>g.kind==='match_once');
  const available=choices[node.tool];
  if(!available||readOnly&&!goals.length)return null;
  const update=(kind:Kind,replacement?:BusinessGoal)=>{
    const next=goals.filter(item=>item.kind!==kind);
    if(replacement)next.push(replacement);
    onChange({...node,goal_checks:next.length?next:undefined});
    setEditing(undefined);
  };
  const missing=available.filter(kind=>!goals.some(g=>g.kind===kind));
  return <details className="goal-settings" open={goals.length>0||undefined}>
    <summary><ListChecks size={15} aria-hidden/>核对要求{goals.length?` · ${goals.length}`:'（可选）'}</summary>
    <div className="goal-body">
      {!readOnly&&<p>写下任务的要求。执行前发现不符会暂停，修改处理参数不会改变这里的要求。</p>}
      {String(node.tool)==='data.join'&&!readOnly?<><label className="goal-join-choice">
          <input type="checkbox" checked={goals.length>0}
            onChange={e=>update('match_once',e.target.checked?{kind:'match_once'}:undefined)}/>
          <span>{businessGoalLabel({kind:'match_once'})}</span>
        </label>
        {match&&(editing==='match_once'
          ?<CheckForm kind="match_once" initial={match} save={g=>update(g.kind,g)} cancel={()=>setEditing(undefined)}/>
          :<div className="goal-requirement">
            {match.row_id&&<span>「{match.row_id}」非空且唯一</span>}
            <div className="goal-actions">
              <button type="button" className="button secondary" onClick={()=>setEditing('match_once')}>
                {match.row_id?'编辑编号列':'核对记录编号（可选）'}</button>
              {match.row_id&&<button type="button" className="button secondary"
                onClick={()=>update('match_once',{kind:'match_once'})}>移除编号核对</button>}
            </div>
          </div>)}
      </>:<>
        {goals.map(g=><div key={g.kind} className="goal-requirement">
          <span>{businessGoalLabel(g)}</span>
          {!readOnly&&!editing&&<div className="goal-actions">
            <button type="button" className="button secondary" aria-label={`编辑${titles[g.kind]}要求`}
              onClick={()=>setEditing(g.kind)}><PencilLine size={13}/>编辑</button>
            <button type="button" className="button secondary" aria-label={`移除${titles[g.kind]}要求`}
              onClick={()=>update(g.kind)}><Trash2 size={13}/>移除</button>
          </div>}
        </div>)}
        {!readOnly&&(editing?<CheckForm kind={editing} initial={goals.find(g=>g.kind===editing)}
          save={g=>update(g.kind,g)} cancel={()=>setEditing(undefined)}/>
          :!!missing.length&&<div className="goal-actions">{missing.map(kind=>
            <button key={kind} type="button" className="button secondary" onClick={()=>setEditing(kind)}>
              <Plus size={13}/>{titles[kind]}</button>)}</div>)}
      </>}
    </div>
  </details>;
}
