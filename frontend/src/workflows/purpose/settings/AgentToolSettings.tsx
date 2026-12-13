import {TOOLS, type ToolName} from '../../tools';
import type {AgentOptions, AgentTool} from '../types';

const initialScope:AgentTool[] = ['data.transform','json.select'];
const choices:AgentTool[] = [...initialScope,'text.search','artifact.read_slice'];
const budgets = [
  {key:'max_model_calls', label:'模型调用上限', defaultValue:4, min:1, max:8},
  {key:'max_tool_calls', label:'工具调用上限', defaultValue:2, min:1, max:4},
  {key:'max_tokens', label:'节点 token 上限', defaultValue:16384, min:1024, max:65536},
] as const;

export default function AgentToolSettings({value,disabled,onChange}:{
  value?:AgentOptions|null;disabled?:boolean;onChange:(value:AgentOptions|undefined)=>void;
}) {
  return <fieldset disabled={disabled}><legend>执行方式</legend>
    <label><select aria-label="执行方式" value={value?'tools':'content'} onChange={e=>
      onChange(e.target.value==='tools'?{tools:[...initialScope],initial_tools:[]}:undefined)}>
      <option value="content">根据材料生成内容</option><option value="tools">根据材料选择工具，交付 JSON</option>
    </select></label>
    {value&&<>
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
