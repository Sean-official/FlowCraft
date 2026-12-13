import {useState} from 'react';
import {Plus,Search,Target} from 'lucide-react';
import {TOOL_ICONS,TOOLS} from '../tools';
import type {ContentKind} from '../content';
import type {ToolName} from '../tools';

const GROUPS=[
  {id:'files',name:'文件',tools:['file.inspect','file.find','file.copy','fs.list','archive.create']},
  {id:'text',name:'文本与 AI',tools:['text.read','text.index','text.summarize']},
  {id:'browser',name:'浏览器',tools:['browser.browse']},
  {id:'office',name:'Office',tools:['excel.orders_summary','excel.export_csv','excel.summarize','word.report','word.export_pdf']},
  {id:'apps',name:'应用',tools:['app.save_text']},
] as const;

export type GoalSeed={goal?:string;completion?:string;kind?:ContentKind};
const starters=[
  {goal:'提取资料',kind:'text',completion:'提取所需信息，注明对应来源和缺失项。'},
  {goal:'对照分析',kind:'text',completion:'列出有依据的相同与不同之处，并指出暂时无法核对的内容。'},
  {goal:'整理表格',kind:'table',completion:'按任务要求整理实际字段和数据，说明来源。'},
  {goal:'撰写内容',kind:'text',completion:'按指定读者和用途完成内容，注明采用的材料。'},
] satisfies GoalSeed[];

export default function LegacyNodeLibrary({disabled,onAdd,onAddGoal}:{disabled:boolean;onAdd:(tool:ToolName)=>void;onAddGoal:(seed:GoalSeed)=>void}){
  const [category,setCategory]=useState('all');
  const [query,setQuery]=useState('');
  const [description,setDescription]=useState('');
  const term=query.trim().toLowerCase();
  const matches=(tool:ToolName)=>`${TOOLS[tool].title} ${tool}`.toLowerCase().includes(term);
  const groups=GROUPS.filter(group=>category==='all'||group.id===category)
    .map(group=>({...group,tools:group.tools.filter(matches)})).filter(group=>group.tools.length);
  const advanced=(['file.verify','archive.verify'] as const).filter(matches);
  const matchingStarters=starters.filter(seed=>`${seed.goal} ${seed.completion}`.includes(term));
  const button=(tool:ToolName)=>{const Icon=TOOL_ICONS[tool];return <button key={tool} className="tool-button" disabled={disabled} onClick={()=>{onAdd(tool);setQuery('');}} aria-label={`添加${TOOLS[tool].title}`} title={TOOLS[tool].description}><span className={`tool-symbol ${tool.split('.')[1]}`}><Icon size={16}/></span><strong>{TOOLS[tool].title}</strong><Plus size={15}/></button>;};
  return <section className="tool-section" aria-label="可添加节点">
    <form className="library-goal-form" onSubmit={event=>{event.preventDefault();if(!disabled){onAddGoal({goal:description.trim()||undefined});setDescription('');setQuery('');}}}>
      <label htmlFor="capability-description">描述这一步要完成的事</label>
      <textarea id="capability-description" value={description} maxLength={2000} rows={3} disabled={disabled}
        onChange={event=>setDescription(event.target.value)} placeholder="写下目标、可用材料或需要交付的结果"/>
      <button type="submit" className="button primary" disabled={disabled}><Target size={15}/>添加目标节点</button>
    </form>
    <div className="studio-node-search"><Search size={15} aria-hidden="true"/><input type="search" id="capability-search" aria-label="搜索节点" placeholder="搜索节点" value={query} onChange={event=>setQuery(event.target.value)}/></div>
    {!!matchingStarters.length&&<div className="library-goal-starters" aria-label="任务起点">{matchingStarters.map(seed=>
      <button type="button" key={seed.goal} className="button secondary" disabled={disabled}
        onClick={()=>{onAddGoal(seed);setDescription('');setQuery('');}}>{seed.goal}</button>)}</div>}
    <details className="fixed-capabilities" open={term?true:undefined}>
      <summary>固定操作</summary>
    <div className="capability-filters" aria-label="能力分类">{[{id:'all',name:'全部'},...GROUPS].map(group=><button key={group.id} aria-pressed={category===group.id} onClick={()=>setCategory(group.id)}>{group.name}</button>)}</div>
    {groups.map(group=><section className="capability-group" key={group.id} aria-label={`${group.name}能力`}><h3>{group.name}</h3>{group.tools.map(button)}</section>)}
    {!!advanced.length&&<details className="advanced-capabilities" data-testid="advanced-capabilities" open={term ? true : undefined}>
      <summary>高级能力</summary><p>执行工具已内置产物校验。需要单独比对文件指纹或核验归档时，添加独立校验节点。</p>{advanced.map(button)}
    </details>}
    {!groups.length&&!advanced.length&&<p className="section-hint">没有匹配的节点。可以清空搜索或切换类别。</p>}
    </details>
  </section>;
}
