import {CONTENT_TYPES, type ContentKind} from '../content';
import {TOOLS, TOOL_ICONS, type ToolName} from '../tools';
import {Database, File, Globe, Table2, Terminal} from 'lucide-react';
import type {
  PurposePortOptions, PurposePortKind, PurposeTool, PurposeOperation, PurposeGraphNode, PurposePort,
} from './types';
import {defaultPortLabel} from './nodeLabels';

export const PURPOSE_OPERATIONS = (Object.keys(TOOLS) as ToolName[])
  .filter((tool): tool is PurposeTool => !['app.background_artifact', 'app.save_text', 'text.summarize'].includes(tool));

const staticOperations = new Set<string>(Object.keys(TOOLS));
let availableOperations: Set<string> | undefined;
export function isOperationAvailable(tool: ToolName) {
  return !availableOperations || availableOperations.has(tool);
}
const extensionInputs = new Map<string, PurposePort[]>();
const extensionIcons:Record<string,typeof File> = {'data.join':Table2,'data.query':Database};
const extensionFiles = new Map<string, Set<string>>();
type ExtensionParameter = {description?:string;default?:string;choices?:string[];maxLength?:number};
const extensionParameters = new Map<string,Record<string,ExtensionParameter>>();
export function extensionParameter(tool:string, field:string) { return extensionParameters.get(tool)?.[field]; }
const fieldNames:Record<string,string> = {source:'来源文件', target:'输出路径', url:'公开 HTTPS 地址',
  format:'文件格式', query:'查询内容', match:'链接文字或网址片段', rules:'处理规则',
  transfers:'移动清单（JSON）', locations:'片段位置（JSON）', expand_collection:'读取集合成员',
  start_file:'起始文件序号', start:'起始片段', limit:'返回条数上限', mode:'操作方式',
  heading:'限定章节标题', first_line:'起始行', last_line:'结束行', find:'查找原文', body:'修订文字',
  before:'紧邻的前文', after:'紧邻的后文', second_source:'第二个文件', record_mapping:'记录列映射',
  summary:'日程标题', location:'地点', description:'日程说明', uid:'日程标识（可选）',
  check_id:'检查方式', selector:'替换范围（JSON）', replacement:'替换为', program:'计算程序',
  start_ms:'开始时间（毫秒）', end_ms:'结束时间（毫秒）', at_ms:'截取时间（毫秒）',
  language:'语言', engine:'转写引擎', page:'页码', sheet:'工作表名称', range:'单元格范围', cells:'单元格地址与新值（JSON）'};
const calendarRange = {start:'开始时间（含时区）',end:'结束时间（含时区）'};
const operationFields:Record<string,Record<string,string>> = {
  'calendar.query':calendarRange, 'calendar.draft':calendarRange,
  'code.check':{second_source:'测试用例文件'}, 'code.diff':{source:'原文件',second_source:'对比文件'},
  'data.join':{source:'第一张表',second_source:'第二张表',left_key:'第一张表的匹配列',right_key:'第二张表的匹配列',
    record_mapping:'第一张表的列映射',second_mapping:'第二张表的列映射'},
  'data.query':{source:'SQLite 数据库文件',query:'只读 SQL 语句',parameters:'查询参数（可选）'},
  'pdf.assemble':{source:'第一份 PDF',pages:'第一份的页码',second_source:'第二份 PDF（可选）',second_pages:'第二份的页码'},
};

/** Install descriptors from the project's trusted bootstrap, before restoring a saved graph. */
export function installPurposeCatalog(catalog:Record<string,unknown> = {}) {
  availableOperations = new Set(Object.keys(catalog));
  for (const [id, value] of Object.entries(catalog)) {
    if (staticOperations.has(id) || !/^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$/.test(id) || !value || typeof value!=='object') continue;
    const spec=value as {title?:string;description?:string;inputs?:Record<string,PurposePortKind>;effect?:string;
      output_content?:ContentKind;inputs_from_outputs?:string[];workspace_file_inputs?:string[];
      input_content_alternates?:Record<string,PurposePortKind[]>;literal_parameters?:Record<string,ExtensionParameter>};
    if (!spec.inputs) continue;
    const tool=id as PurposeTool;
    const files=new Set(spec.workspace_file_inputs||[]);
    const fields:typeof TOOLS[ToolName]['fields']={};
    const ports:PurposePort[]=[];
    for (const [name,kind] of Object.entries(spec.inputs)) {
      const parameter=spec.literal_parameters?.[name];
      const label=operationFields[id]?.[name]||fieldNames[name]||name;
      const type = files.has(name)?'path':kind==='text' && (parameter?.maxLength||0)>1024?'textarea':kind;
      fields[name]={label,type,placeholder:parameter?.choices?.join(' / ')||parameter?.default||''};
      ports.push({name,label,kind,connectable:spec.inputs_from_outputs?.includes(name)??false,
        alternates:spec.input_content_alternates?.[name]});
    }
    TOOLS[tool]={title:spec.title||spec.description||'扩展操作',description:spec.description||spec.title||'扩展操作',kind:spec.effect==='browser'?'BROWSER':'ACTION',fields};
    TOOL_ICONS[tool]=extensionIcons[id] ?? (spec.effect==='browser'?Globe:spec.effect==='command'?Terminal:File);
    if (!PURPOSE_OPERATIONS.includes(tool)) PURPOSE_OPERATIONS.push(tool);
    extensionInputs.set(id,ports);
    extensionFiles.set(id,files);
    extensionParameters.set(id,spec.literal_parameters||{});
    if (spec.output_content) fileKinds[tool]=spec.output_content;
  }
}

const fileKinds: Partial<Record<ToolName, ContentKind>> = {
  'json.select': 'json',
  'data.transform': 'json', 'data.export_csv': 'table', 'data.export_xlsx': 'table',
  'file.collect': 'json', 'archive.inspect': 'json', 'archive.list': 'json',
  'document.extract_text': 'text', 'document.extract_structure': 'json',
  'image.crop': 'image', 'image.resize': 'image', 'image.convert': 'image',
  'fs.list': 'json', 'browser.browse': 'json', 'browser.interact': 'json', 'browser.collect': 'table', 'browser.collect_pages': 'json', 'text.read': 'text', 'text.index': 'text',
  'text.write': 'text', 'text.edit': 'text', 'text.summarize': 'text', 'app.save_text': 'text', 'excel.summarize': 'table',
  'excel.orders_summary': 'table', 'excel.export_csv': 'table', 'excel.combine': 'table', 'excel.analyze': 'table',
};
const sourceKinds: Partial<Record<ToolName, ContentKind>> = {
  'json.select': 'json',
  'data.transform': 'table', 'data.export_csv': 'table', 'data.export_xlsx': 'table',
  'archive.pack': 'json',
  'image.crop': 'image', 'image.resize': 'image', 'image.convert': 'image',
  'text.index': 'json', 'text.edit': 'text', 'text.summarize': 'text', 'app.save_text': 'text',
  'excel.summarize': 'table', 'excel.orders_summary': 'table', 'excel.export_csv': 'table',
  'excel.combine': 'table', 'excel.analyze': 'table', 'word.report': 'table',
};
const outputLabels: Record<string, string> = {
  'data.join': '关联结果', 'data.query': '查询结果',
  'json.select': '提取结果',
  'data.transform': '结果表格', 'data.export_csv': 'CSV 表格', 'data.export_xlsx': 'Excel 表格',
  'archive.list': '归档成员清单', 'archive.extract': '已提取文件',
  'file.collect': '已收集文件', 'archive.pack': '文件集合归档', 'archive.inspect': '已核验归档成员',
  'document.extract_text': '正文', 'document.extract_structure': '文档结构',
  'image.crop': '裁剪后的图片', 'image.resize': '缩放后的图片', 'image.convert': '转换后的图片',
  'file.find': '匹配文件', 'file.inspect': '文件内容', 'file.copy': '副本', 'file.verify': '已校验文件',
  'fs.list': '文件清单', 'text.read': '文本', 'text.index': '索引', 'text.write': '文本', 'text.edit': '编辑后文本',
  'archive.create': '归档', 'archive.verify': '已校验归档', 'artifact.reuse': '历史交付文件',
  'browser.browse': '网页内容', 'browser.interact': '网页结果', 'browser.collect': '记录表格', 'browser.collect_pages': '原始网页资料',
  'excel.summarize': '汇总表', 'excel.orders_summary': '订单汇总表', 'excel.export_csv': 'CSV 表格',
  'excel.combine': '整合表', 'excel.analyze': '分析结果', 'word.report': '报告', 'word.compose': '文档', 'word.export_pdf': 'PDF',
};

export function purposeInputs(node: PurposeGraphNode, historical = false): PurposePort[] {
  if (node.kind === 'purpose' || node.kind === 'content') {
    return Object.entries(node.inputs).map(([name, port], index) => ({name, label: port.label?.trim() || defaultPortLabel(name,index,port.kind,'输入'), kind: port.kind}));
  }
  const tool = node.kind === 'computer' ? 'app.background_artifact' : node.tool;
  const extension = extensionInputs.get(tool);
  if (extension) return extension;
  return Object.entries(TOOLS[tool].fields).flatMap(([name, field]) => {
    if (!historical && field.type === 'sha256') return [];
    const wordMaterial = tool === 'word.compose' && (name === 'text' || name === 'table' || name === 'image') ? name : undefined;
    const sourceKind = wordMaterial || (tool === 'excel.combine' && name === 'second_source' ? 'table' : name === 'source' ? sourceKinds[tool] : undefined);
    const reference = !!wordMaterial || field.type === 'sha256' || field.type === 'path' && ['source', 'second_source', 'path'].includes(name)
      || historical && name === 'path';
    const kind = field.type === 'textarea' ? 'text' : field.type as PurposePortKind;
    const label = !historical && name === 'source'
      ? node.kind === 'computer' ? '输入文件'
      : ['data.transform','data.export_csv','data.export_xlsx'].includes(tool) ? '输入表格' : field.label
      : field.label;
    const alternates: PurposePortKind[] | undefined = sourceKind === 'table' &&
      (tool === 'excel.combine' || tool.startsWith('data.') || tool === 'word.compose') ? ['json'] : undefined;
    return [{name, label, kind: sourceKind || kind, connectable: reference, alternates}];
  });
}

export function purposeOutputs(node: PurposeGraphNode, {historical, capabilities}: PurposePortOptions = {}): PurposePort[] {
  if (node.kind === 'content') return [{name: 'path', label: '处理结果', kind: node.output.kind}];
  if (node.kind !== 'purpose') {
    if (!historical && node.kind === 'computer' && !node.capability) return [];
    const kind = node.kind === 'computer' ? node.output.kind : fileKinds[node.tool] || 'file';
    const terminal = node.kind === 'computer' && capabilities?.some(item => item.id === node.capability && item.terminal_only);
    let label = '产物';
    if (!historical) {
      if (terminal) label = '界面核验结果';
      else if (node.kind === 'computer') label = `导出的${kind === 'file' ? '文件' : CONTENT_TYPES[kind]}`;
      else label = outputLabels[node.tool] || '文件';
    }
    const file = {name: 'path', label, kind};
    return historical ? [file, {name: 'sha256', label: '内容指纹', kind: 'sha256'},
      {name: 'size', label: '文件大小', kind: 'integer'}] : [file];
  }
  return Object.entries(node.outputs).flatMap(([name, entry], index): PurposePort[] => {
    const {kind} = entry;
    const label = entry.label?.trim() || defaultPortLabel(name,index,kind,'输出');
    const port = {name, label, kind};
    if (!historical || !isFilePortKind(kind)) return [port];
    return [port, {name: `${name}.path`, label: `${label} · 路径`, kind},
      {name: `${name}.sha256`, label: `${label} · 内容指纹`, kind: 'sha256'},
      {name: `${name}.size`, label: `${label} · 文件大小`, kind: 'integer'}];
  });
}

export function isFilePortKind(kind: PurposePortKind) {
  return kind === 'path' || Object.hasOwn(CONTENT_TYPES, kind);
}

export function requiresWorkspaceFile(node: PurposeOperation, input: string) {
  if (node.kind === 'content') return input in node.inputs;
  const tool = node.kind === 'computer' ? 'app.background_artifact' : node.tool;
  if (extensionFiles.has(tool)) return extensionFiles.get(tool)!.has(input);
  if (input === 'path') return tool === 'file.verify' || tool === 'archive.verify';
  return input === 'source' && 'expected_sha256' in TOOLS[tool].fields ||
    input === 'second_source' && 'second_sha256' in TOOLS[tool].fields ||
    TOOLS[tool].fields[`${input}_sha256`]?.type === 'sha256';
}

export function arePortKindsCompatible(actual: PurposePortKind, expected: PurposePortKind, fixedInput = false) {
  if (actual === expected) return true;
  if (!isFilePortKind(actual) || !isFilePortKind(expected)) return false;
  return expected === 'path' || expected === 'file' || (fixedInput && (actual === 'file' || actual === 'path'));
}

export function portAcceptsKind(actual: PurposePortKind, input: PurposePort, fixedInput = true) {
  return arePortKindsCompatible(actual, input.kind, fixedInput) || !!input.alternates?.includes(actual);
}
