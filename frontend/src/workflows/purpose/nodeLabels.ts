import {CONTENT_TYPES} from '../content';
import {TOOLS, type ToolName} from '../tools';
import type {PurposePortKind, PurposeValue, PurposeFixedNode, PurposeGraphNode, PurposeGraph} from './types';

export const PURPOSE_PORT_LABELS = {
  ...CONTENT_TYPES, path: '文件路径', sha256: '内容指纹', integer: '整数',
  directory: '目录', url: '网页地址', filename_pattern: '文件名模式',
} as const satisfies Record<PurposePortKind, string>;

export const EXTRACTION_LABEL = '提取信息';

// An operation's job stays visible when its implementation or destination format changes.
export const EXPORT_FORMAT_LABELS: Partial<Record<ToolName,string>> = {
  'word.compose':'Word 文档', 'word.report':'Word 报告', 'word.export_pdf':'PDF 文档',
  'data.export_xlsx':'Excel 工作簿', 'data.export_csv':'CSV 表格', 'excel.export_csv':'CSV 汇总表',
};
export function defaultOperationTitle(node: PurposeFixedNode): string {
  if (EXPORT_FORMAT_LABELS[node.tool]) return '导出结果';
  switch (node.tool) {
    case 'file.inspect': case 'text.read': return '读取文件';
    case 'json.select': case 'document.extract_text': case 'document.extract_structure': return EXTRACTION_LABEL;
    case 'data.transform': {
      try {
        const rules = JSON.parse(formatInputValue(node.inputs.rules) || '{}');
        if (rules.group && rules.where?.length) return '筛选并汇总';
        if (rules.group) return '汇总数据';
        if (rules.where?.length) return '筛选数据';
        if (rules.ratios?.length) return '计算比率';
        if (rules.distinct_by?.length) return '去除重复记录';
        if (rules.sort?.length) return '排序数据';
        if (rules.select?.length || !Object.keys(rules).length) return EXTRACTION_LABEL;
      } catch { /* Keep an unfinished rule editable. */ }
      return '处理表格';
    }
    default:return TOOLS[node.tool]?.title || '未配置的操作';
  }
}

export function purposeNodeTitle(node: PurposeGraphNode): string {
  if (node.kind === 'purpose') return node.name.trim() || node.purpose.trim().slice(0, 45) || '目的节点';
  if (node.kind === 'computer') return '操作应用界面';
  if (node.kind === 'content') return node.agent?.dispatch ? (node.agent.dispatch.kind==='filter_eq'?'筛选记录':EXTRACTION_LABEL)
    : node.agent ? '按材料选择工具' : 'AI 内容处理';
  return node.name?.trim() || defaultOperationTitle(node);
}

export function purposeNodeDetail(node: PurposeGraphNode): string {
  if (node.kind === 'purpose') return node.purpose;
  if (node.kind === 'content') return node.instruction;
  if (node.kind === 'computer') return node.task;
  const {tool,inputs} = node;
  if(tool==='file.find')return formatInputValue(inputs.pattern)||node.goal?.trim()||'请指定要查找的文件';
  if (String(tool) === 'data.join') {
    const left = formatInputValue(inputs.left_key), right = formatInputValue(inputs.right_key);
    const match = left && right ? (left === right ? `按「${left}」匹配` : `按「${left}」和「${right}」匹配`) : '';
    return [match, node.goal?.trim()].filter(Boolean).join(' · ') || '请为两张表各选一列进行匹配';
  }
  const filename = formatInputValue(inputs.path || inputs.source).split(/[\\/]/).at(-1);
  const method = EXPORT_FORMAT_LABELS[tool] || ({
    'json.select':'按字段路径', 'document.extract_text':'文档正文', 'document.extract_structure':'段落和表格',
    'text.read':'文本', 'data.transform':'表格记录',
    'archive.create':'单个文件', 'archive.pack':'文件集合',
  } as Partial<Record<ToolName,string>>)[tool];
  return [method, node.goal?.trim() || filename || formatInputValue(inputs.url || inputs.pattern || inputs.title)]
    .filter(Boolean).join(' · ');
}

export function purposeNodeLabel(graph: Pick<PurposeGraph,'nodes'>, node: PurposeGraphNode) {
  const title = purposeNodeTitle(node);
  const similar = graph.nodes.filter(item => purposeNodeTitle(item) === title);
  if (similar.length < 2) return title;
  const describe=(item:PurposeGraphNode)=>(!item.kind&&formatInputValue(item.inputs.target).split(/[\\/]/).at(-1))||purposeNodeDetail(item);
  const detail = describe(node);
  return detail && similar.filter(item => describe(item) === detail).length === 1
    ? title + ' · ' + detail : title + '（第 ' + (graph.nodes.indexOf(node) + 1) + ' 个节点）';
}

export function defaultPortLabel(name: string, index: number, kind: PurposePortKind, direction: '输入'|'输出') {
  if (!/^[A-Za-z0-9_.-]+$/.test(name)) return name;
  const type = kind === 'file' || kind === 'path' ? '文件' : PURPOSE_PORT_LABELS[kind];
  return type + direction + ' ' + (index + 1);
}

export function formatInputValue(value: PurposeValue | undefined) {
  return typeof value === 'string' ? value : value?.path || '';
}
