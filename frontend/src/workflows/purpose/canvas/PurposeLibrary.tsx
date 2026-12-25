import {useEffect,useRef,useState} from 'react';
import {Archive,ChartColumn,ChevronDown,ChevronRight,FileSearch,FileText,FolderOpen,Globe,Grid2X2,
  Images,Layers,LayoutGrid,ListFilter,Monitor,PackageOpen,Plus,Search,Sparkles,Table2,Target,Upload,X,
  type LucideIcon} from 'lucide-react';
import './purpose-library.css';
import {EXPORT_FORMAT_LABELS} from '../nodeLabels';
import {PURPOSE_OPERATIONS} from '../operationCatalog';
import type {PurposeFixedNode, PurposeCapability, ChooseDesktopApplication} from '../types';
import type {WorkspaceFileInput} from '../../../workspace/fileReference';
import {TOOL_ICONS, TOOLS} from '../../tools';

const groups=[
  {name:'文件与归档', icon:FolderOpen, families:['file','fs','artifact','archive']},
  {name:'表格与数据', icon:Table2, families:['data','json','excel','xlsx']},
  {name:'文本与文档', icon:FileText, families:['text','document','pdf','docx','word']},
  {name:'网页操作', icon:Globe, families:['browser','web']},
  {name:'图像与影音', icon:Images, families:['image','ocr','media']},
  {name:'AI 与应用', icon:Sparkles, families:['content','computer']},
  {name:'其他工具', icon:PackageOpen, families:[]},
];
const favorites='常用节点', all='全部节点', goal='按目标组织多个步骤';
const categoryOf=(id:string)=>groups.find(group=>group.families.includes(id.split('.')[0]))?.name ?? '其他工具';
type Tool=PurposeFixedNode['tool'];
type Method=[Tool,string];

type Choice={purpose:string}|{tool:PurposeFixedNode['tool']}|{computer:PurposeCapability|null;source?:WorkspaceFileInput}|{content:true};

const common = [
  {label:'读取文件', methods:[['file.inspect','项目文件'],['text.read','文本文件']]},
  {label:'提取信息', methods:[['data.transform','表格选列、筛选和排序'],['json.select','JSON 字段'],
    ['document.extract_text','文档正文'],['document.extract_structure','段落和表格']]},
  {label:'导出结果', methods:[['data.export_xlsx','Excel'],['word.compose','Word'],
    ['data.export_csv','CSV'],['word.export_pdf','从 Word 导出 PDF']]},
  {label:'压缩文件', methods:[['archive.create','单个文件'],['archive.pack','文件集合']]},
] satisfies {label:string;methods:[PurposeFixedNode['tool'],string][]}[];
const familyIcons:Record<string,LucideIcon>={'读取文件':FileSearch,'提取信息':ListFilter,'导出结果':Upload,'压缩文件':Archive};
const captions:Record<string,string>={
  'file.inspect':'检查项目文件并传给下一步','text.read':'读取纯文本或 Markdown 正文',
  'data.transform':'选择列、筛选记录或排序','json.select':'从 JSON 数据中选择字段',
  'document.extract_text':'读取文档中的文字','document.extract_structure':'获取段落和表格',
  'data.export_xlsx':'将表格保存为 Excel 工作簿','data.export_csv':'将表格保存为 CSV 文件',
  'word.compose':'用文字、图片或表格生成文档','word.export_pdf':'将 Word 文档转成 PDF',
  'archive.create':'将单个文件打包为 ZIP','archive.pack':'将多个文件打包为 ZIP',
  'data.chart':'把表格数据绘制成图表','data.join':'按共同列合并两张表','data.query':'查询数据快照中的记录',
  'browser.browse':'访问网页并查看内容','browser.interact':'在网页上完成交互',
  'browser.collect':'提取网页上的列表数据','browser.collect_pages':'批量读取详情页',
  'file.find':'按文件名定位项目资料','file.collect':'按条件收集多份材料',
  'text.edit':'替换或追加指定内容','text.write':'将文字保存为文件',
  'excel.combine':'合并多份表格的记录','excel.analyze':'分析表格中的数据',
  'excel.export_csv':'把 Excel 汇总表导出为 CSV','word.report':'用汇总表生成 Word 报告',
};
const popular=['读取文件','提取信息','data.chart','导出结果','browser.browse','压缩文件','content','computer'];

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

type Entry = {
  key:string; group:string; title:string; detail:string; icon:LucideIcon; operation:string;
  action:()=>void; accessible?:string; options?:Method[]; warning?:string;
};

function LibraryTile({entry, disabled, setMethod}:{
  entry:Entry; disabled:boolean; setMethod:(group:string,id:string)=>void;
}){
  const {icon:Icon,options,operation,title,detail}=entry;
  return <div className="catalog-tile" data-operation={operation}>
    <button type="button" className="catalog-add" aria-label={entry.accessible||'添加'+title}
      title={detail} onClick={entry.action} disabled={disabled}>
      <span className="tool-symbol"><Icon size={19} aria-hidden="true"/></span>
      <strong>{title}</strong><Plus className="catalog-plus" size={17} aria-hidden="true"/>
      {!options&&<span className="catalog-description">{detail}</span>}
    </button>
    {options&&<label className="catalog-method">
      <span>{detail}</span><ChevronDown size={14} aria-hidden="true"/>
      <select value={operation} aria-label={title+'方式'} disabled={disabled}
        onChange={event=>setMethod(title,event.target.value)}>
        {options.map(([id,name])=><option key={id} value={id}>{EXPORT_FORMAT_LABELS[id]||name}</option>)}
      </select>
    </label>}
    {entry.warning&&<small className="catalog-warning">{entry.warning}</small>}
  </div>;
}

export default function PurposeLibrary({disabled,nested,available,capabilities,contentAvailable,onSelect,onChooseApplication}:{
  disabled:boolean;nested:boolean;available:Record<string,unknown>;capabilities:PurposeCapability[];contentAvailable:boolean;
  onSelect:(choice:Choice)=>void;onChooseApplication:ChooseDesktopApplication;
}){
  const [query,setQuery]=useState(''),[purpose,setPurpose]=useState('');
  const [category,setCategory]=useState(favorites);
  const [method,setMethod]=useState<Record<string,string>>({});
  const search=useRef<HTMLInputElement>(null);
  useEffect(()=>{
    const dialog=search.current?.closest('dialog');
    const reset=()=>{setQuery('');setCategory(favorites);};
    dialog?.addEventListener('close',reset);
    return ()=>dialog?.removeEventListener('close',reset);
  },[]);
  const term=query.trim().toLowerCase();
  const words=term.split(/\s+/);
  const matches=(text:string)=>words.every(word=>text.toLowerCase().includes(word));
  const navigate=(next:string)=>{setQuery('');setCategory(next);};
  const choose=(choice:Choice)=>{onSelect(choice);navigate(favorites);setPurpose('');};
  const entries:Entry[]=[];
  const grouped=new Set<string>();
  function addTool(tool:Tool,title:string,detail:string,key:string=tool,options?:Method[],accessible?:string){
    const backend=(available[tool] as {backend?:{status:string;name:string}})?.backend;
    entries.push({key,group:categoryOf(tool),title,detail,operation:tool,options,accessible,
      icon:familyIcons[key]||(tool==='data.chart'?ChartColumn:TOOL_ICONS[tool]),
      action:()=>choose({tool}),
      warning:backend&&['unavailable','unconfigured'].includes(backend.status)?backend.name+' 待配置':undefined});
  }

  // Common tasks have a compact method chooser. In search and categories
  // every matching format can be added directly.
  const selected=term?'搜索结果':nested&&category===goal?favorites:category;
  const browseCommon=selected===favorites;
  for(const {label,methods} of common){
    const choices:Method[]=methods.filter(([id])=>id in available);
    if(!choices.length) continue;
    for(const [id] of choices) grouped.add(id);
    if(browseCommon){
      const [id,name]=choices.find(([id])=>id===method[label])||choices[0];
      addTool(id,label,EXPORT_FORMAT_LABELS[id]||name,label,choices.length>1?choices:undefined);
    }else{
      for(const [id,name] of choices){
        const variant=EXPORT_FORMAT_LABELS[id]||name;
        if(!matches([label,variant,name,categoryOf(id),TOOLS[id].title,captions[id],searchTerms[id],id].join(' ')))continue;
        const display=label==='导出结果'?'导出 '+variant:label==='压缩文件'?label+' · '+variant:
          id==='data.transform'?'处理表格':label;
        addTool(id,display,captions[id]||variant,id,undefined,display===label?'添加'+label+' · '+variant:undefined);
      }
    }
  }
  for(const tool of PURPOSE_OPERATIONS){
    if(grouped.has(tool)||!(tool in available)) continue;
    const {title,description}=TOOLS[tool];
    if(matches([categoryOf(tool),title,captions[tool],searchTerms[tool],tool].join(' '))) addTool(tool,title,captions[tool]||description);
  }
  const ai='AI 与应用';
  if(contentAvailable&&matches('AI 内容处理 归纳 比较 提取 改写 本地优先 按需委派 动态分派')){
    entries.push({key:'content',group:ai,title:'AI 内容处理',detail:'归纳、改写或按需委派材料处理',icon:Sparkles,
      operation:'content',accessible:'添加 AI 内容处理',action:()=>choose({content:true})});
  }
  const showApps=matches('操作应用界面 选择应用 后台操作 电脑操作');
  const apps:Entry[]=capabilities.flatMap((capability,index)=>{
    const label=capability.choiceLabel||capability.name?.trim()||'应用 '+(index+1);
    if(!showApps&&!matches(label+' '+capability.id))return [];
    return [{key:'app-'+capability.id,group:ai,title:label,detail:'使用已配置的应用',icon:Monitor,
      operation:'computer',accessible:label,action:()=>choose({computer:capability})}];
  });
  if(showApps||apps.length){
    entries.push({key:'computer',group:ai,title:'操作应用界面',detail:'选择应用，操作菜单和控件',icon:Monitor,
      operation:'computer',accessible:'选择应用',action:()=>onChooseApplication((computer,source)=>choose({computer,source}))});
    if(!capabilities.length&&!browseCommon)entries.push({key:'later',group:ai,title:'稍后配置应用',
      accessible:'先添加节点，稍后选择应用',detail:'先添加节点，稍后选择应用',operation:'computer',icon:Monitor,action:()=>choose({computer:null})});
  }

  if(term&&!nested&&matches(goal+' 添加目标 分组'))entries.push({key:'goal',group:goal,title:goal,detail:'把相关节点放到同一组',
    icon:Layers,operation:'purpose',action:()=>navigate(goal)});
  const commonEntries=popular.flatMap(key=>entries.filter(entry=>entry.key===key));
  const items=browseCommon?[...commonEntries,...apps]:[...entries,...apps].filter(entry=>
    term||category===all||category===entry.group);
  const enabledGroups=new Set(PURPOSE_OPERATIONS.filter(id=>id in available).map(categoryOf));
  enabledGroups.add(ai);
  const categories=[{name:favorites,icon:LayoutGrid},{name:all,icon:Grid2X2},
    ...groups.filter(group=>enabledGroups.has(group.name))];
  return <section className="node-catalog" aria-label="可添加节点">
    <div className="catalog-search">
      <Search size={17} aria-hidden="true"/>
      <input ref={search} type="search" aria-label="搜索节点" placeholder="搜索节点名称、用途或文件格式" autoComplete="off"
        value={query} onFocus={event=>event.target.select()} onChange={event=>setQuery(event.target.value)}
        onKeyDown={event=>{
          if(event.nativeEvent.isComposing||disabled)return;
          if(event.key==='Enter'&&term&&items.length===1){event.preventDefault();items[0].action();}
          if(event.key==='ArrowDown'){
            event.preventDefault();
            event.currentTarget.closest('.node-catalog')?.querySelector<HTMLButtonElement>('.catalog-add')?.focus();
          }
        }}/>
      {query&&<button aria-label="清空搜索" type="button" onClick={()=>{setQuery('');search.current?.focus();}}><X size={16}/></button>}
    </div>
    <nav className="catalog-categories" aria-label="节点分类">
      {categories.map(({name,icon:Icon})=><button type="button" key={name} aria-pressed={selected===name}
        onClick={()=>navigate(name)}><Icon size={17} aria-hidden="true"/>{name}</button>)}
      {!nested&&<button type="button" className="catalog-goal" aria-pressed={selected===goal}
        onClick={()=>navigate(goal)}><Layers size={17} aria-hidden="true"/><span>{goal}</span></button>}
    </nav>
    <section className="catalog-content" key={selected+'-'+term} aria-label={selected}>
      <div className="catalog-heading"><h3>{selected}</h3>
        {selected!==goal&&<span role="status">{items.length} 个节点</span>}
      </div>
      {selected===goal&&!nested?<form className="library-goal-form" onSubmit={e=>{
        e.preventDefault();if(!disabled)choose({purpose:purpose.trim()});
      }}>
        <label htmlFor="capability-description">工作目标</label>
        <textarea id="capability-description" value={purpose} disabled={disabled} maxLength={4000} rows={4}
          onChange={e=>setPurpose(e.target.value)} placeholder="例如，汇总本月订单并导出 Excel"/>
        <button className="button primary" disabled={disabled}><Target size={15}/>添加目标</button>
      </form>:<>
        <div className="catalog-tiles">{items.map(entry=><LibraryTile key={entry.key} entry={entry} disabled={disabled}
          setMethod={(key,id)=>setMethod(prev=>({...prev,[key]:id}))}/>)}</div>
        {!items.length&&<div className="catalog-empty"><Search size={24}/><strong>没有找到相关操作</strong>
          <span>试试搜索“表格”“网页”或“导出”。</span>
          <button type="button" onClick={()=>navigate(all)}>查看全部节点<ChevronRight size={15}/></button>
        </div>}
      </>}
    </section>
  </section>;
}
