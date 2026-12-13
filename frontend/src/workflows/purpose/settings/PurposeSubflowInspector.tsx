import {useId, useState} from 'react';
import {Trash2} from 'lucide-react';
import {PurposeOperationSettings} from './PurposeOperationSettings';
import {TOOLS} from '../../tools';
import type {OutputRef} from '../../types';
import type {ValidationFieldProblem} from '../../ValidationField';
import {PURPOSE_PORT_LABELS, purposeNodeTitle, defaultPortLabel, formatInputValue} from '../nodeLabels';
import {choosePurposeStepInput, replacePurposeStep} from '../subflow';
import {arePortKindsCompatible, purposeOutputs} from '../operationCatalog';
import type {PurposeGraph, PurposeNode, PurposeOperation, PurposePortOptions, PurposeSubflow} from '../types';
import {sameOutputReference} from '../subflowReview';

function withoutOperation(graph: PurposeSubflow, id: string): PurposeSubflow {
  const refersToOther = ([, ref]: [string, OutputRef]) => ref.node !== id;
  return {...graph, nodes: graph.nodes.filter(node => node.id !== id),
    bindings: graph.bindings.filter(binding => binding.source.node !== id && binding.target.node !== id),
    order: graph.order.filter(edge => edge.source !== id && edge.target !== id),
    input_map: graph.input_map.filter(item => item.node !== id),
    output_map: Object.fromEntries(Object.entries(graph.output_map).filter(refersToOther)),
    evidence: Object.fromEntries(Object.entries(graph.evidence).filter(refersToOther))};
}

function operationDescription(operation: PurposeOperation) {
  if (operation.kind === 'computer') return operation.task;
  if (operation.kind === 'content') return operation.instruction;
  return formatInputValue(operation.inputs.target || operation.inputs.url || operation.inputs.path);
}

function StepDiff({before, after, portOptions}: {before: PurposeOperation; after: PurposeOperation; portOptions:PurposePortOptions}) {
  const fields = (operation: PurposeOperation) => {
    if (operation.kind === 'content') {
      const inputs = Object.fromEntries(Object.values(operation.inputs).map((value,index) => [value.label || '材料 '+(index+1), formatInputValue(value.value)]));
      return {...inputs, '处理指令': operation.instruction, '结果类型': PURPOSE_PORT_LABELS[operation.output.kind],
        '必需字段': operation.output.required_fields?.join('、')};
    }
    const tool = operation.kind === 'computer' ? 'app.background_artifact' : operation.tool;
    const inputs = Object.fromEntries(Object.entries(operation.inputs).map(([key, value]) => [TOOLS[tool].fields[key]?.label || key, formatInputValue(value)]));
    if (operation.kind === 'computer') {
      const index = portOptions.capabilities?.findIndex(item=>item.id===operation.capability) ?? -1;
      return {...inputs, '后台应用能力': index<0 ? '原应用不可用' : portOptions.capabilities?.[index].name || '应用 '+(index+1),
        '操作任务': operation.task, '产物类型': PURPOSE_PORT_LABELS[operation.output.kind], '产物格式': operation.output.format};
    }
    return {...inputs, '操作': purposeNodeTitle(operation), '处理方式': TOOLS[tool].title};
  };
  const old: Record<string, string | undefined> = fields(before);
  const next: Record<string, string | undefined> = fields(after);
  const keys = [...new Set([...Object.keys(old), ...Object.keys(next)])].filter(key => old[key] !== next[key]);
  if (!keys.length) return null;
  return <dl className="purpose-field-diff">{keys.map(key => <div key={key}>
    <dt>{key}</dt><dd><del>{old[key] || '空'}</del><ins>{next[key] || '空'}</ins></dd>
  </div>)}</dl>;
}

function BoundaryMappings({node, subflow, readOnly, portOptions, onChange}: {
  node: PurposeNode;
  subflow: PurposeSubflow;
  readOnly: boolean;
  portOptions: PurposePortOptions;
  onChange: (subflow: PurposeSubflow) => void;
}) {
  const id = useId();
  const [activeRow, setActiveRow] = useState<string | null>(null);
  const offers = subflow.nodes.flatMap((step, index) => {
    const title = purposeNodeTitle(step);
    const description = operationDescription(step).trim().slice(0, 55);
    const verification = step.kind === 'computer'
      ? portOptions.capabilities?.some(capability => capability.id === step.capability && capability.terminal_only)
      : step.kind !== 'content' && (step.tool === 'file.verify' || step.tool === 'archive.verify');
    return purposeOutputs(step, portOptions).filter(port => !portOptions.historical || port.name === 'path').map(port => {
      const reference = {node: step.id, output: port.name};
      const primary = verification || Object.values(subflow.output_map).some(value => sameOutputReference(value, reference));
      return {reference, port, index, primary, key: `${step.id}.${port.name}`,
        label: `${title} · ${description || port.label}`};
    });
  });
  const rows = [
    ...Object.entries(node.outputs).map(([name, {kind, label}],index) => ({name, title: `「${label?.trim() || defaultPortLabel(name,index,kind,'输出')}」来自哪一步`, field: 'output_map' as const,
      options: offers.filter(item => arePortKindsCompatible(item.port.kind, kind))})),
    ...Object.entries(node.completion).filter(([, text]) => text.trim()).map(([name, text]) => ({name,
      title: `核对「${text.trim()}」的依据`, field: 'evidence' as const, options: offers})),
  ].map(row => {
    const ref = subflow[row.field][row.name];
    const value = ref ? `${ref.node}.${ref.output}` : '';
    const key = `${row.field}.${row.name}`;
    return {...row, value, key, missing: !value || !row.options.some(option => option.key === value)};
  });
  if (!rows.length) return null;
  const needsChoice = (row: typeof rows[number]) => row.missing || row.key === activeRow;
  const pending = rows.filter(needsChoice);
  const configured = rows.filter(row => !needsChoice(row));
  function renderRow(row: typeof rows[number], unresolved: boolean) {
    const guidance = !row.options.length ? '添加能提供此结果的步骤。'
      : row.missing ? row.value ? '原来源已失效。请选择可用的步骤结果。' : '请选择要使用的步骤结果。' : undefined;
    const messageId = `${id}-${row.key}`;
    const renderOption = (item: typeof offers[number]) => <option key={item.key} value={item.key}>
      {item.label}{row.options.some(other => other.key !== item.key && other.label === item.label) ? `（第 ${item.index + 1} 步）` : ''}
    </option>;
    const primary = row.field === 'evidence' ? row.options.filter(option => option.primary) : [];
    return <label className="parameter" key={row.key}>
      <span>{row.title}</span>
      {!!row.options.length && <select aria-label={row.title} value={row.missing ? '' : row.value} disabled={readOnly}
        aria-invalid={row.missing || undefined} aria-describedby={guidance ? messageId : undefined}
        onFocus={unresolved ? () => setActiveRow(row.key) : undefined}
        onBlur={unresolved ? () => setActiveRow(null) : undefined} onChange={event => {
          const refs = {...subflow[row.field]};
          const match = row.options.find(item => item.key === event.target.value);
          if (match) refs[row.name] = match.reference;
          else delete refs[row.name];
          onChange({...subflow, [row.field]: refs});
        }}>
        <option value="">选择步骤结果</option>
        {primary.length && primary.length < row.options.length ? <>
          <optgroup label="对外输出与核验结果">{primary.map(renderOption)}</optgroup>
          <optgroup label="其他步骤结果">{row.options.filter(option => !option.primary).map(renderOption)}</optgroup>
        </> : row.options.map(renderOption)}
      </select>}
      {guidance && <small id={messageId} className="purpose-mapping-guidance">{guidance}</small>}
    </label>;
  }
  return <div className="purpose-mappings">
    {!!pending.length && <div className="purpose-settings">{pending.map(row => renderRow(row, true))}</div>}
    {!!configured.length && <details>
      <summary>结果来源与完成依据</summary>
      <div className="purpose-settings">{configured.map(row => renderRow(row, false))}</div>
    </details>}
  </div>;
}

export function PurposeSubflowInspector({node, outerGraph, subflow, baseline, selected, readOnly, portOptions, problem, onRemove, onChange}: {
  node: PurposeNode;
  outerGraph?: PurposeGraph;
  subflow: PurposeSubflow;
  baseline?: PurposeSubflow | null;
  selected?: string;
  readOnly: boolean;
  portOptions: PurposePortOptions;
  problem?: ValidationFieldProblem;
  onRemove: () => void;
  onChange: (subflow: PurposeSubflow, fieldEdit?: boolean) => void;
}) {
  const actual = subflow.nodes.find(step => step.id === selected);
  const before = baseline?.nodes.find(step => step.id === selected);
  const current = actual || before;
  return <>
    {current && <section className="purpose-step-settings" aria-label="内部步骤配置">
      <header><strong>{purposeNodeTitle(current)}</strong>
        {actual && !readOnly && <button type="button" className="purpose-icon-button" aria-label={`移除步骤 ${purposeNodeTitle(current)}`}
          onClick={() => {onChange(withoutOperation(subflow, current.id)); onRemove();}}><Trash2 size={15} /></button>}
      </header>
      {before && actual && <StepDiff before={before} after={actual} portOptions={portOptions}/>}
      <PurposeOperationSettings key={current.id} node={current} graph={actual ? subflow : baseline || subflow}
        portOptions={portOptions} parent={node} outerGraph={outerGraph} subflow={subflow} readOnly={readOnly || !actual} problem={problem}
        onChange={operation => onChange(replacePurposeStep(subflow, operation), true)}
        onInputSource={(input, choice) => {if (actual) onChange(choosePurposeStepInput(subflow, actual, input, choice));}} />
    </section>}
    {!!subflow.nodes.length && <BoundaryMappings node={node} subflow={subflow} readOnly={readOnly} portOptions={portOptions} onChange={onChange} />}
  </>;
}
