import {useState} from 'react';
import FieldPathEditor, {fieldPath, fieldSegments, validFieldText} from './FieldPathEditor';
import {TOOLS, type ToolName} from '../../tools';
import type {AgentOptions, AgentTool, MaterialDispatch, MaterialKind} from '../types';

const initialScope:AgentTool[] = ['data.transform','json.select'];
const choices:AgentTool[] = [...initialScope,'text.search','artifact.read_slice'];
const budgets = [
  {key:'max_model_calls', label:'模型调用上限', defaultValue:4, min:1, max:8},
  {key:'max_tool_calls', label:'工具调用上限', defaultValue:2, min:1, max:4},
  {key:'max_tokens', label:'节点 token 上限', defaultValue:16384, min:1024, max:65536},
] as const;

export default function AgentToolSettings({value,materials,adaptEmpty,disabled,onChange}:{
  value?:AgentOptions|null;materials:MaterialKind[];adaptEmpty:boolean;disabled?:boolean;onChange:(value:AgentOptions|undefined)=>void;
}) {
  const saved=value?.dispatch;
  const [draftMode,setDraftMode]=useState(false);
  const mode=(draftMode||saved)?'dispatch':value?'tools':'content';
  const [kind,setKind]=useState<MaterialDispatch['kind']>(saved?.kind??'filter_eq');
  const [column,setColumn]=useState(saved?.kind==='filter_eq'?saved.column:'');
  const [target,setTarget]=useState(saved?.kind==='filter_eq'?saved.value:'');
  const [path,setPath]=useState(()=>fieldSegments(saved?.kind==='selection'?saved.path:undefined));
  const selection=fieldPath(path);
  const validMaterial=adaptEmpty||materials.length===1&&(materials[0]==='json'||kind==='filter_eq'&&materials[0]==='table');
  const dispatch:MaterialDispatch|undefined=kind==='selection'
    ? selection&&{kind,path:selection}
    : validFieldText(column)&&validFieldText(target)?{kind,column:column.trim(),value:target.trim()}:undefined;
  const hasChanges=draftMode||JSON.stringify(dispatch)!==JSON.stringify(saved);
  return <fieldset disabled={disabled}><legend>执行方式</legend>
    <label><select aria-label="执行方式" value={mode} onChange={e=>{
      if(e.target.value==='dispatch'){setDraftMode(true);return;}
      setDraftMode(false);
      if(draftMode&&!saved&&e.target.value===(value?'tools':'content'))return;
      onChange(e.target.value==='tools'?{tools:[...initialScope],initial_tools:[]}:undefined);
    }}>
      <option value="content">根据材料生成内容</option><option value="tools">根据材料选择工具，交付 JSON</option>
      <option value="dispatch">本地优先，按需委派</option>
    </select></label>
    {mode==='dispatch'&&<>
      <label>处理方式<select value={kind} onChange={event=>setKind(event.target.value as MaterialDispatch['kind'])}>
        <option value="filter_eq">筛选记录</option><option value="selection">提取 JSON 路径</option>
      </select></label>
      {kind==='filter_eq'?<>
        <label>目标列名<input placeholder="如 提交状态" value={column} maxLength={120} onChange={event=>setColumn(event.target.value)}/></label>
        <label>目标值<input placeholder="如 待提交" value={target} maxLength={120} onChange={event=>setTarget(event.target.value)}/></label>
      </>:<div className="goal-field-edit" role="group" aria-label="JSON 路径">
        <span>提取路径</span><FieldPathEditor path={path} onChange={setPath}/>
      </div>}
      <p>先按规则在本机处理。无法匹配时，可让 AI 推荐字段，由你确认。材料正文留在本机。</p>
      {!dispatch&&(kind==='selection'?path.every(p=>p.text):column.trim()&&target.trim())&&
        <small role="status">请填写简短的字段名或有效序号，不要填写凭据和文件路径。</small>}
      {!validMaterial&&<p role="status">请先保留一份{kind==='selection'?' JSON':'表格或 JSON'}材料，再应用委派设置。</p>}
      {!disabled&&hasChanges&&<button type="button" className="button primary" disabled={!dispatch||!validMaterial}
        onClick={()=>{
          if(!dispatch)return;
          const tool=dispatch.kind==='filter_eq'?'data.transform':'json.select';
          setDraftMode(false);
          onChange({tools:[tool],initial_tools:[tool],max_model_calls:1,max_tool_calls:1,max_tokens:value?.max_tokens??16384,dispatch});
        }}>应用委派设置</button>}
      {hasChanges&&!disabled&&<small>应用后才会保存本次设置。</small>}
      {!hasChanges&&<small>最多 1 次模型调用、1 次工具调用。</small>}
    </>}
    {mode==='tools'&&value&&<>
      {choices.map(tool=><label key={tool}>{TOOLS[tool as ToolName]?.title || tool}
        <select value={!value.tools.includes(tool)?'off':value.initial_tools?.includes(tool)?'initial':'search'}
          onChange={event=>{
            const mode=event.target.value;
            onChange({...value,tools:choices.filter(t=>t===tool?mode!=='off':value.tools.includes(t)),
              initial_tools:choices.filter(t=>t===tool?mode==='initial':value.initial_tools?.includes(t))});
          }}>
          <option value="off" disabled={value.tools.length===1&&value.tools.includes(tool)}>不允许</option>
          <option value="search">允许按需检索</option><option value="initial" disabled={!value.initial_tools?.includes(tool)&&(value.initial_tools?.length??0)>=2}>开始时加载</option>
        </select></label>)}
      {budgets.map(({key,label,defaultValue,min,max})=><label key={key}>{label}
        <input type="number" min={min} max={max} step={1} defaultValue={value[key]??defaultValue}
          key={value[key]??defaultValue} onBlur={e=>{
            const n=e.currentTarget.valueAsNumber;
            if(Number.isInteger(n)&&n>=min&&n<=max)onChange({...value,[key]:n});
            else e.currentTarget.value=String(value[key]??defaultValue);
          }}/>
      </label>)}
    </>}
  </fieldset>;
}
