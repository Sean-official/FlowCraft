import {useState} from 'react';
import {Monitor,Plus,Search,Sparkles,Target} from 'lucide-react';
import {EXPORT_FORMAT_LABELS} from '../nodeLabels';
import {PURPOSE_OPERATIONS} from '../operationCatalog';
import type {PurposeFixedNode, PurposeCapability} from '../types';
import {TOOL_ICONS, TOOLS} from '../../tools';

const groups=[
  {name:'文件',names:['file','fs','artifact']},
  {name:'文本',names:['text']},
  {name:'归档',names:['archive']},
  {name:'浏览器',names:['browser','web']},
  {name:'图片',names:['image','ocr']},
  {name:'文档',names:['document','pdf','docx']},
  {name:'数据',names:['data','json']},
  {name:'Excel',names:['excel','xlsx']},
  {name:'Word',names:['word']},
  {name:'音视频',names:['media']},
  {name:'日历',names:['calendar']},
];

type Choice={purpose:string}|{tool:PurposeFixedNode['tool']}|{computer:PurposeCapability|null}|{content:true};

const common = [
  {label:'读取文件', methods:[['file.inspect','项目文件'],['text.read','文本文件']]},
  {label:'提取信息', methods:[['data.transform','表格选列、筛选和排序'],['json.select','JSON 字段'],
    ['document.extract_text','文档正文'],['document.extract_structure','段落和表格']]},
  {label:'导出结果', methods:[['data.export_xlsx','Excel'],['word.compose','Word'],
    ['data.export_csv','CSV'],['word.export_pdf','从 Word 导出 PDF']]},
  {label:'压缩文件', methods:[['archive.create','单个文件'],['archive.pack','文件集合']]},
] satisfies {label:string;methods:[PurposeFixedNode['tool'],string][]}[];
const commonTools = new Set<string>(common.flatMap(group=>group.methods.map(([tool])=>tool)));

// Keep format names and earlier labels searchable without putting them on every card.
const searchTerms:Record<string,string> = {
  'data.transform':'保留字段 筛数据 行数 选列 升序 降序 汇总',
  'data.join':'按键关联两份表格 匹配列 联表', 'data.query':'查询 SQLite 快照 SQL',
  'data.chart':'生成条形图 饼图', 'excel.combine':'整合数据', 'excel.analyze':'数据分析',
  'xlsx.read_range':'读取工作表区域', 'xlsx.update_cells':'定点更新工作簿',
  'docx.update_text':'定位修改 Word 文本', 'document.pdf_info':'检查 PDF 页数与尺寸',
  'pdf.assemble':'PDF 选页与合并', 'pdf.render_page':'渲染 PDF 页面 PNG',
  'media.probe':'检查 WAV 音频属性', 'media.extract_frame':'从视频抽取一帧 截图',
  'media.clip_video':'截取本地视频 MP4', 'media.transcribe':'本机语音转写 WAV',
  'calendar.query':'查询项目日历', 'file.find':'查找唯一文件', 'artifact.reuse':'复用历史交付文件',
  'text.edit':'局部编辑文本', 'archive.create':'生成归档 ZIP', 'archive.pack':'归档文件集合 ZIP',
  'archive.list':'读取 ZIP 成员清单', 'archive.extract':'提取 ZIP 成员', 'archive.inspect':'检查 ZIP 归档',
};

export default function PurposeLibrary({disabled,nested,available,capabilities,contentAvailable,onSelect,onChooseApplication}:{
  disabled:boolean;nested:boolean;available:Record<string,unknown>;capabilities:PurposeCapability[];contentAvailable:boolean;
  onSelect:(choice:Choice)=>void;
  onChooseApplication:()=>void;
}){
  const [query,setQuery]=useState(''),[purpose,setPurpose]=useState('');
  const [addingGoal,setAddingGoal]=useState(false);
  const [method,setMethod]=useState<Record<string,string>>({});
  const term=query.trim().toLowerCase();
  const matches=(text:string)=>text.toLowerCase().includes(term);
  const matchesTool=(tool:PurposeFixedNode['tool'],...labels:string[])=>
    tool in available && matches([...labels,TOOLS[tool].title,searchTerms[tool],tool].join(' '));
  const choose=(choice:Choice)=>{onSelect(choice);setQuery('');setPurpose('');setAddingGoal(false);};
  const knownGroups=new Set(groups.flatMap(group=>group.names));
  const other=[...new Set(Object.keys(available).map(tool=>tool.split('.')[0]).filter(name=>!knownGroups.has(name)))];
  const operations=[...groups,{name:'其他工具',names:other}].map(group=>({...group,tools:PURPOSE_OPERATIONS.filter(tool=>
    !commonTools.has(tool)&&group.names.includes(tool.split('.')[0])&&matchesTool(tool,group.name))})).filter(group=>group.tools.length);
  const matchesApplications=matches('操作应用界面 选择应用 后台操作 电脑操作');
  const computers=capabilities.map((capability,index)=>({
    capability,label:capability.name?.trim()||`应用 ${index+1} · ${capability.format.toUpperCase()}`,
  })).filter(({capability,label})=>matchesApplications||matches(`${label} ${capability.id}`));
  const showContent=contentAvailable&&matches('AI 内容处理 归纳 比较 提取 改写');
  const showApplications=computers.length>0||matchesApplications;
  const showGoal=!nested&&matches('按目标组织多个步骤 添加目标 分组');
  const showCommon=common.some(({label,methods})=>methods.some(([tool,title])=>matchesTool(tool,label,title,EXPORT_FORMAT_LABELS[tool]||'')));
  return <section aria-label="可添加节点">
    <label className="studio-node-search"><Search size={15}/><input aria-label="搜索节点" autoComplete="off" type="search"
      value={query} onFocus={event=>event.target.select()} onChange={event=>setQuery(event.target.value)} placeholder="搜索节点，例如读取文件、筛选、导出 Excel"/></label>
    {showGoal&&<details className="library-goal" open={addingGoal} onToggle={event=>setAddingGoal(event.currentTarget.open)}>
      <summary>按目标组织多个步骤</summary>
      <form className="library-goal-form" onSubmit={event=>{event.preventDefault();if(!disabled)choose({purpose:purpose.trim()});}}>
        <label htmlFor="capability-description">工作目标</label>
        <textarea id="capability-description" value={purpose} disabled={disabled} maxLength={4000} rows={2}
          onChange={event=>setPurpose(event.target.value)} placeholder="例如，汇总本月订单并导出 Excel"/>
        <button className="button primary" disabled={disabled}><Target size={15}/>添加目标</button>
      </form>
    </details>}
    {term && !showGoal && !showCommon && !showContent && !showApplications && !operations.length && <p role="status">
      没有找到相关操作。试试搜索文件格式或您要做的事。
    </p>}
    <div className="operation-library">
      {common.map(({label,methods})=>{
        const choices=methods.filter(([tool,title])=>matchesTool(tool,label,title,EXPORT_FORMAT_LABELS[tool]||''));
        if(!choices.length)return null;
        const [tool]=choices.find(([tool])=>tool===method[label])||choices[0];
        const Icon=TOOL_ICONS[tool];
        const backend=(available[tool] as {backend?:{status:string;name:string}})?.backend;
        return <div key={label}>
          <button type="button" className="tool-button" data-operation={tool} aria-label={'添加'+label} title={TOOLS[tool].description} disabled={disabled} onClick={()=>choose({tool})}>
            <span className="tool-symbol"><Icon size={16}/></span><strong>{label}</strong><Plus size={15}/>
          </button>
          {choices.length===1?<span className="library-method">{EXPORT_FORMAT_LABELS[tool]||choices[0][1]}</span>
          :<select aria-label={label+'方式'} value={tool} disabled={disabled}
            onChange={event=>setMethod({...method,[label]:event.target.value})}>
            {choices.map(([id,title])=><option key={id} value={id}>{EXPORT_FORMAT_LABELS[id]||title}</option>)}
          </select>}
          {backend&&['unavailable','unconfigured'].includes(backend.status)&&<small>{backend.name} 待配置</small>}
        </div>;
      })}
    </div>
    {showContent&&<section className="capability-group" aria-label="内容处理">
      <button type="button" className="tool-button" data-operation="content" aria-label="添加 AI 内容处理" disabled={disabled} onClick={()=>choose({content:true})}>
        <span className="tool-symbol"><Sparkles size={16}/></span><strong>AI 内容处理</strong><Plus size={15}/>
      </button>
    </section>}
    {showApplications&&<section className="capability-group">
      <h3>操作应用界面</h3>
      {computers.map(({capability,label})=><button key={capability.id} type="button" className="tool-button" data-operation="computer" disabled={disabled} onClick={()=>choose({computer:capability})}>
        <span className="tool-symbol"><Monitor size={16}/></span><strong>{label}</strong><Plus size={15}/>
      </button>)}
      {!capabilities.length&&<p className="section-hint">选择要操作的本机应用，确认它可使用的项目材料。</p>}
      <button type="button" className="button secondary" disabled={disabled} onClick={onChooseApplication}>
        <Monitor size={15}/>选择应用
      </button>
      {!capabilities.length&&<button type="button" className="tool-button" data-operation="computer" disabled={disabled} onClick={()=>choose({computer:null})}>
        <span className="tool-symbol"><Monitor size={16}/></span><strong>先添加节点，稍后选择应用</strong><Plus size={15}/>
      </button>}
    </section>}
    {operations.map(group=><section key={group.name} className="capability-group" aria-label={group.name}>
      <h3>{group.name}</h3>
      {group.tools.map(tool=>{
        const Icon=TOOL_ICONS[tool];
        const backend=(available[tool] as {backend?:{status:string;name:string}})?.backend;
        const unavailable=backend && ['unavailable','unconfigured'].includes(backend.status);
        return <button key={tool} type="button" className="tool-button" data-operation={tool} aria-label={`添加${TOOLS[tool].title}`}
          title={TOOLS[tool].description} disabled={disabled} onClick={()=>choose({tool})}>
          <span className="tool-symbol"><Icon size={16}/></span><strong>{TOOLS[tool].title}
            {unavailable && <small> · {backend.name} 待配置</small>}</strong><Plus size={15}/>
        </button>;
      })}
    </section>)}
  </section>;
}
