import {EXPORT_FORMAT_LABELS} from '../nodeLabels';
import {isOperationAvailable} from '../operationCatalog';
import {getBindingError, replaceGraphNode} from '../graph';
import type {PurposeFixedNode, PurposeGraph, PurposeNode, PurposeSubflow} from '../types';
import {resolveTableColumnSource, parseTableProjection} from '../extractionRules';

type Tool = PurposeFixedNode['tool'];
export type OperationEditorProps = {
  node: PurposeFixedNode;
  graph: PurposeGraph;
  subflow?: PurposeSubflow;
  parent?: PurposeNode;
  outerGraph?: PurposeGraph;
  readOnly?: boolean;
  onChange: (next: PurposeFixedNode) => void;
};
const exportTools = ['data.export_xlsx','data.export_csv','word.compose'] as const;
const suffixes = {'data.export_xlsx':'.xlsx','data.export_csv':'.csv','word.compose':'.docx'};
type ExportTool = typeof exportTools[number];
export const isExportTool = (tool:Tool):tool is ExportTool => Object.hasOwn(suffixes,tool);
const wordTitle = '数据明细';

export function hasInputBinding({node,graph,subflow}:OperationEditorProps, key:string) {
  return graph.bindings.some(({target}) => target.node === node.id && target.input === key)
    || subflow?.input_map.some(target => target.node === node.id && target.input === key);
}

function getWordSwitchError(editor:OperationEditorProps) {
  const {node,graph,subflow} = editor;
  if (graph.bindings.some(link => link.source.node === node.id) ||
      Object.values(subflow?.output_map ?? {}).some(ref => ref.node === node.id)) {
    return '该结果已连接到下游或分组输出。切换文档与表格前，请先核对并断开这些连接。';
  }
  if (hasInputBinding(editor,'target') || hasInputBinding(editor,'title')) return '标题或输出位置由分组提供，请先在分组中调整。';
  if (node.tool !== 'word.compose') {
    if (node.inputs.record_mapping || hasInputBinding(editor,'record_mapping')) return '请先在「提取信息」中完成列映射，再导出 Word 文档。';
  } else if (['intro','text','image','source'].some(key => node.inputs[key] || hasInputBinding(editor,key))
    || (node.inputs.title && node.inputs.title !== wordTitle)) {
    return '此文档包含专用设置。请保留文档，另加导出节点，或先清空自定义标题、导语和非表格材料。';
  }
  return '';
}

function switchExportFormat(node:PurposeFixedNode, tool:ExportTool):PurposeFixedNode {
  const inputs = {...node.inputs};
  if (tool === 'word.compose') {
    if (inputs.source) inputs.table = inputs.source;
    delete inputs.source;
    delete inputs.record_mapping;
    inputs.title = wordTitle;
  } else if (node.tool === 'word.compose') {
    if (inputs.table) inputs.source = inputs.table;
    delete inputs.table;
    delete inputs.title;
  }
  if (typeof inputs.target === 'string' && inputs.target) {
    inputs.target = inputs.target.replace(/\.(xlsx|csv|docx)$/i,'') + suffixes[tool];
  }
  return {...node,tool,inputs};
}

export function OperationModePicker(props:OperationEditorProps & {compact?:boolean}) {
  const {node,readOnly,onChange,compact} = props;
  if (node.tool === 'data.transform' || node.tool === 'json.select') {
    if (compact) return null;
    const table = node.tool === 'data.transform';
    const alternative = table ? 'json.select' : 'data.transform';
    if (!isOperationAvailable(alternative)) return null;
    const projection = parseTableProjection(node.inputs.rules);
    const configured = table ? !projection || Object.keys(projection.rules).some(key=>key!=='select'||projection.fields!==null) || !!node.inputs.record_mapping
      || hasInputBinding(props,'rules') || hasInputBinding(props,'record_mapping') : !!node.inputs.selection || hasInputBinding(props,'selection');
    const source = table && resolveTableColumnSource(node,props.graph,props.parent,props.subflow,props.outerGraph);
    const candidate=replaceGraphNode(props.graph,{...node,tool:alternative});
    const mismatch=(source && !source.path.toLowerCase().endsWith('.json')) || props.graph.bindings.some(binding=>
      binding.target.node===node.id && !!getBindingError(candidate,binding));
    return <label className="parameter">提取方式
      <select value={node.tool} disabled={readOnly || configured || mismatch || !!node.goal_checks?.length} onChange={()=>{
        const inputs = {...node.inputs};
        if (table) {delete inputs.rules; delete inputs.record_mapping;}
        else {delete inputs.selection; inputs.rules = '{}';}
        onChange({...node,tool:alternative,inputs});
      }}>
        <option value="data.transform">按表格字段</option>
        <option value="json.select">按 JSON 路径</option>
      </select>
      {!readOnly && (mismatch ? <small>{table?'切换到按 JSON 路径提取时，需要兼容的 JSON 来源。':'切换到按表格字段提取时，需要兼容的表格来源。'}</small>
        : configured && !node.goal_checks?.length && <small>切换前请清空当前提取规则，或另加一个提取节点。</small>)}
    </label>;
  }
  if (!isExportTool(node.tool)) return null;
  const reason = getWordSwitchError(props);
  const options = exportTools.filter(tool=>tool===node.tool || isOperationAvailable(tool));
  const unavailable = (tool:ExportTool) => !!reason && ((node.tool==='word.compose') !== (tool==='word.compose'));
  return <label className={compact?'operation-param':'parameter'}>
    <span>导出格式</span>
    <select aria-label={compact?'画布导出格式':'导出格式'} title={reason || undefined} value={node.tool} disabled={readOnly}
      onChange={event=>{
        const tool = options.find(item=>item===event.target.value);
        if (tool && !unavailable(tool) && tool!==node.tool) onChange(switchExportFormat(node,tool));
      }}>
      {options.map(tool=><option key={tool} value={tool} disabled={unavailable(tool)}>{EXPORT_FORMAT_LABELS[tool]}</option>)}
    </select>
    {!compact && reason && !readOnly && <small>{reason}</small>}
  </label>;
}
