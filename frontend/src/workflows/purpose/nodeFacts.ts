import {formatInputValue, purposeNodeDetail, purposeNodeTitle} from './nodeLabels';
import {parseJsonSelection, parseTableProjection, validProjectionColumn} from './extractionRules';
import {describeTableFilter, readTableFilters, readTableLimit, readTableSorts, sortDirections,type TableFilter} from './tableRowRules';
import type {PurposeGraph, PurposeGraphNode, PurposeValue} from './types';

export type NodeFact={label:string;value:string;detail?:string;applicationStep?:{phase?:string;readback?:boolean};
  dispatch?:{route:'local'|'agent'|'human';label:string}};

const record=(item:unknown):item is Record<string,unknown>=>!!item&&typeof item==='object'&&!Array.isArray(item);
const text=(value:PurposeValue|undefined)=>typeof value==='string'?value.trim():'';

function shortCondition(filter:TableFilter){
  if(filter.op==='is_null'||filter.op==='is_not_null')return describeTableFilter(filter);
  const sign={eq:'=',ne:'≠',lt:'<',lte:'≤',gt:'>',gte:'≥'}[filter.op];
  return filter.type==='number'?filter.column+' '+sign+' '+filter.value:describeTableFilter(filter);
}

// Summaries are display-only. Never use them to reconstruct or modify the original rules.
function tableFacts(raw:PurposeValue|undefined):NodeFact[]{
  const parsed=parseTableProjection(raw);
  const advanced={label:'规则',value:'在节点配置中核对高级规则'};
  if(!parsed)return [advanced];
  const filters=readTableFilters(parsed),sorts=readTableSorts(parsed),limit=readTableLimit(parsed);
  const {group,ratios,distinct_by:unique}=parsed.rules;
  const facts:NodeFact[]=[];
  if(filters===null||sorts===null||limit===null||parsed.unknownRules.length)return [advanced];
  if(Array.isArray(ratios)&&ratios.length){
    const formulas=ratios.map(item=>{
      if(!record(item)||!validProjectionColumn(item.numerator)||!validProjectionColumn(item.denominator)||
        !validProjectionColumn(item.name)||(item.unit!=='ratio'&&item.unit!=='percent'))return null;
      return {name:item.name,value:item.numerator+' ÷ '+item.denominator+(item.unit==='percent'?' × 100':'')};
    });
    if(!formulas[0]||formulas.some(item=>!item))return [advanced];
    facts.push({label:'计算',value:formulas[0].value,
      detail:formulas.map(item=>item?.name+' = '+item?.value).join('，')});
  }else if(ratios!=null&&!Array.isArray(ratios))return [advanced];
  if(group){
    if(!record(group)||!Array.isArray(group.measures)||!group.measures.length)return [advanced];
    const keys=group.by===undefined?[]:group.by;
    if(!Array.isArray(keys)||!keys.every(validProjectionColumn))return [advanced];
    const metrics=group.measures.map(metric=>{
      if(!record(metric)||!validProjectionColumn(metric.name))return '';
      if(metric.operation==='count')return '统计条数';
      if(!validProjectionColumn(metric.column))return '';
      switch(metric.operation){
        case 'sum':return metric.column+'求和';
        case 'avg':return metric.column+'平均值';
        case 'max':return metric.column+'最大值';
        case 'min':return metric.column+'最小值';
        default:return '';
      }
    });
    if(metrics.some(item=>!item))return [advanced];
    facts.push({label:'汇总',value:(keys.length?'按'+keys.join('、'):'全部记录')+' · '+metrics.join('、')});
  }
  if(unique!=null){
    if(!Array.isArray(unique)||!unique.length||!unique.every(validProjectionColumn))return [advanced];
    facts.push({label:'去重',value:'按'+unique.join('、')+'保留首条'});
  }
  if(filters.length){
    const visible=filters.slice(0,2).map(({draft})=>shortCondition(draft)).join('，');
    facts.push({label:'筛选',value:visible+(filters.length>2?' 等 '+filters.length+' 项':''),
      detail:filters.map(({draft})=>describeTableFilter(draft)).join('，且 ')});
  }
  if(sorts.length){
    const order=sorts.map(({draft})=>draft.column+' '+sortDirections[draft.direction]);
    const cap=limit?' · 取前 '+limit+' 行':'';
    facts.push({label:'排序',value:order[0]+cap,detail:order.join('、')+cap});
  }else if(limit)facts.push({label:'保留',value:'最多 '+limit+' 行'});
  if(parsed.fields)facts.push({label:'保留',value:parsed.fields.join('、'),detail:'保留 '+parsed.fields.length+' 列 · '+parsed.fields.join('、')});
  if(!facts.length&&Object.keys(parsed.rules).some(k=>['types','date_order'].includes(k)))return [advanced];
  return facts.length?facts:[{label:'字段',value:'保留全部字段'}];
}

export function visibleFilename(path:PurposeValue|undefined){
  const parts=formatInputValue(path).split(/[\\/]/);
  if(parts.some(part=>['.flowcraft-artifacts','.runtime'].includes(part.toLowerCase())))return '';
  return parts.at(-1)||'';
}

export function publicSite(url:PurposeValue|undefined){
  try{
    const parsed=new URL(text(url));
    return parsed.protocol==='https:'?parsed.hostname:'';
  }catch{return '';}
}

// Translate only the built-in join result. An uploaded JSON file can have
// an unrelated field with the very same name.
export function joinResultLabel(graph:PurposeGraph,node:PurposeGraphNode){
  if(node.kind||node.tool!=='json.select')return;
  const path=parseJsonSelection(node.inputs.selection);
  if(path?.length!==1)return;
  const source=graph.bindings.find(link=>link.target.node===node.id&&link.target.input==='source')?.source;
  const producer=source&&graph.nodes.find(item=>item.id===source.node);
  if(!producer||producer.kind||String(producer.tool)!=='data.join')return;
  switch(path[0]){
    case 'joined':return '匹配成功的记录';
    case 'unmatched_left':return '左表未匹配的记录';
    case 'unmatched_right':return '右表未匹配的记录';
    case 'audit':return '关联核对结果';
  }
}

export function nodeFacts(node:PurposeGraphNode,application?:string,selectionLabel?:string):NodeFact[]{
  const title=purposeNodeTitle(node);
  if(node.kind==='purpose'){
    const facts:NodeFact[]=[];
    if(node.purpose&&node.purpose!==title)facts.push({label:'目标',value:node.purpose});
    const checks=Object.values(node.completion).filter(Boolean);
    if(checks.length)facts.push({label:'核对',value:checks.join('、')});
    return facts;
  }
  if(node.kind==='content'){
    const rule=node.agent?.dispatch;
    const task={label:'任务',value:node.instruction.trim().split(/[。！？\n]/,1)[0]||'请填写处理要求'};
    if(!rule)return [task];
    const parameter=rule.kind==='filter_eq'?`${rule.column} = ${rule.value}`
      :rule.path.map(part=>typeof part==='number'?`第 ${part+1} 项`:part).join(' › ');
    return [{label:'规则',value:parameter,detail:node.instruction},{label:'执行',value:'本地优先，按需委派'}];
  }
  if(node.kind==='computer')return [
    {label:'应用',value:application||'待选择应用'},
    {label:'操作',value:node.task||'请填写操作要求'},
  ];
  const {tool,inputs}=node;
  const file=visibleFilename(inputs.target);
  const target=file?[{label:'保存至',value:file}]:[];
  if(tool==='data.transform')return tableFacts(inputs.rules);
  if(tool==='file.find'){
    const pattern=text(inputs.pattern),directory=text(inputs.directory);
    return [{label:'文件',value:pattern||'请选择文件',detail:directory?directory+'/'+pattern:undefined}];
  }
  if(tool==='json.select'){
    if(selectionLabel)return [{label:'提取',value:selectionLabel}];
    const parts=parseJsonSelection(inputs.selection);
    const field=parts?.map(part=>typeof part==='number'?'第 '+(part+1)+' 项':part||'未命名字段').join(' › ');
    return [{label:'提取',value:field||(parts?'整份数据':'请指定要提取的信息')}];
  }
  if(tool==='file.inspect'||tool==='text.read'){
    const name=visibleFilename(inputs.path);
    return name?[{label:'来源',value:name}]:[];
  }
  if(tool.startsWith('browser.')){
    const site=publicSite(inputs.url),query=text(inputs.query);
    const collecting=tool==='browser.collect'||tool==='browser.collect_pages';
    const max=text(inputs.max_records)||(collecting?'10':'');
    const limit=/^\d+$/.test(max)?'最多 '+max+(tool==='browser.collect_pages'?' 页':' 条记录'):'';
    const facts:NodeFact[]=[];
    if(query)facts.push({label:'搜索',value:query});
    if(site||limit)facts.push({label:site?'网站':'上限',value:[site,limit].filter(Boolean).join(' · ')});
    if(!query&&text(inputs.task))facts.push({label:'采集',value:text(inputs.task)});
    return facts.length?facts:[{label:'网站',value:'请设置网页地址'}];
  }
  if(tool==='data.chart'){
    const category=text(inputs.label_column),metric=text(inputs.value_column);
    const format=text(inputs.chart_type);
    const label=format==='pie'?'饼图':!format||format==='bar'?'条形图':'图表';
    return [{label,value:category&&metric?'按'+category+'对比'+metric:text(inputs.title)||'请设置分类和数值'},...target];
  }
  const detail=purposeNodeDetail(node);
  if(String(tool)==='data.join'){
    const left=text(inputs.left_key),right=text(inputs.right_key);
    const keys=left&&right?(left===right?'按「'+left+'」匹配':left+' ↔ '+right):detail;
    const checks=node.goal_checks?.some(check=>check.kind==='match_once')
      ?[{label:'核对',value:'左表每行恰好匹配一条记录'}]:[];
    return [{label:'关联',value:keys,detail},...checks,...target];
  }
  if(target.length)return target;
  if(!detail||detail===title||detail.includes('.flowcraft-artifacts'))return [];
  return [{label:'内容',value:detail}];
}
