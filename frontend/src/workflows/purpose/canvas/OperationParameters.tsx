import {ChevronRight, FolderOpen} from 'lucide-react';
import {purposeNodeDetail, formatInputValue} from '../nodeLabels';
import type {PurposeFixedNode} from '../types';
import {
  formatJsonPath, parseJsonSelection, resolveTableColumnSource, parseTableProjection,
} from '../extractionRules';
import {TableExtractionFields} from '../settings/ExtractionFieldSettings';
import {tableRuleSummary} from '../tableRowRules';
import {type OperationEditorProps, isExportTool, hasInputBinding, OperationModePicker} from '../settings/OperationModePicker';

export function OperationParameters(props:OperationEditorProps & {onConfigure:()=>void; onPickFile?:()=>void}) {
  const {node,readOnly,onConfigure,onPickFile} = props;
  const {tool,inputs} = node;
  if (isExportTool(tool)) return <OperationModePicker {...props} compact/>;
  const reading = tool === 'file.inspect' || tool === 'text.read';
  const isTable = tool === 'data.transform';
  const path = formatInputValue(inputs.path);
  if (reading && hasInputBinding(props,'path')) return null;
  if (!reading && !isTable && tool !== 'json.select') return null;
  const projection = isTable && parseTableProjection(inputs.rules);
  const ruleSummary = projection ? tableRuleSummary(projection) : '';
  const source = isTable && resolveTableColumnSource(node,props.graph,props.parent,props.subflow,props.outerGraph);
  if (isTable && projection && !hasInputBinding(props,'rules') && !hasInputBinding(props,'record_mapping') &&
    (source || projection.fields) && !inputs.record_mapping && !projection.rules.group) {
    return <div className="operation-fields">
      <div><span>保留字段</span>{!readOnly && <button type="button" className="purpose-text-button" onClick={onConfigure}>配置表格</button>}</div>
      {readOnly && !projection.fields && <span>全部字段</span>}
      <TableExtractionFields compact value={inputs.rules} source={source||undefined} readOnly={readOnly}
        onChange={rules=>props.onChange({...node,inputs:{...inputs,rules}})}/>
      {ruleSummary && <small>{ruleSummary}</small>}
    </div>;
  }
  const selection = tool === 'json.select' && parseJsonSelection(inputs.selection);
  const title = reading ? '来源文件' : isTable ? '表格处理' : '字段路径';
  const label = reading ? path.split(/[\\/]/).at(-1) || '选择项目文件'
    : isTable ? projection ? [ruleSummary, projection.fields?.join('、')].filter(Boolean).join(' · ') ||
      (readOnly ? '保留全部字段' : '设置选列、筛选和排序') : '查看处理规则'
    : selection ? formatJsonPath(selection) : readOnly ? '按已确认的路径提取' : '配置字段路径';
  const configure = reading && onPickFile ? onPickFile : onConfigure;
  return <div className="operation-param">
    <span>{title}</span>
    <button type="button" disabled={readOnly} onClick={configure} aria-label={title+' · '+label} title={path || label}>
      {reading && <FolderOpen size={14} aria-hidden="true"/>}
      <span>{label}</span>
      {!readOnly && <ChevronRight size={14} aria-hidden="true"/>}
    </button>
  </div>;
}

export function operationCaption(node:PurposeFixedNode) {
  if (node.goal && String(node.tool) !== 'data.join') return node.goal;
  if (isExportTool(node.tool)) return formatInputValue(node.inputs.target) || formatInputValue(node.inputs.title);
  if (node.tool === 'text.read' || node.tool === 'file.inspect') return '';
  if (node.tool === 'data.transform' || node.tool === 'json.select') return formatInputValue(node.inputs.target);
  return purposeNodeDetail(node);
}
