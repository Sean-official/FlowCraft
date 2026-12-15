import {useId, useState} from 'react';
import {Plus, Trash2} from 'lucide-react';
import {nextName} from '../../names';
import {
  invalidControl, invalidSection, ValidationFieldMessage, type ValidationFieldProblem,
} from '../../ValidationField';
import WorkspaceFileField from '../../../workspace/WorkspaceFileField';
import {PURPOSE_PORT_LABELS, formatInputValue, defaultPortLabel} from '../nodeLabels';
import {isFilePortKind} from '../operationCatalog';
import {listInputSources} from '../graph';
import type {
  PurposeGraph, PurposeInputChoice, PurposeNode, PurposePortKind, PurposePortOptions, PurposeValue,
} from '../types';
import {InputSourcePicker} from './InputSourcePicker';
import {getNodeProblemPath, omitEntry} from './fieldHelpers';

function NewEntryName({label, disabled, onAdd}: {
  label: string;
  disabled?: boolean;
  onAdd: (name: string) => void;
}) {
  const [value, setValue] = useState('');
  const name = value.trim();
  const valid = !!name;
  const add = () => {
    if (!valid || disabled) return;
    onAdd(name);
    setValue('');
  };
  return <div className="purpose-entry-name">
    <input aria-label={label==='完成条件'?'新增完成条件':label+'名称'}
      placeholder={label==='完成条件'?'例如，核对总金额':label==='输入端口'?'填材料名称，例如本月订单':'填结果名称，例如客户明细'}
      maxLength={label==='完成条件'?4000:120} value={value} disabled={disabled}
      onChange={event => setValue(event.target.value)} onKeyDown={event => {
        if (event.key === 'Enter') {event.preventDefault(); add();}
      }} />
    <button type="button" className="button secondary" aria-label={`添加${label}`} disabled={disabled || !valid} onClick={add}><Plus size={15} /></button>
  </div>;
}

function KindPicker({label, kind, readOnly, problem, problemId, onChange}: {
  label: string;
  kind: PurposePortKind;
  readOnly?: boolean;
  problem?: string;
  problemId: string;
  onChange: (kind: PurposePortKind) => void;
}) {
  return <select aria-label={label} value={kind} disabled={readOnly} {...invalidControl(problem, problemId)}
    onChange={event => onChange(event.target.value as PurposePortKind)}>
    {Object.entries(PURPOSE_PORT_LABELS).filter(([value]) => value !== 'sha256' || kind === value)
      .map(([value, name]) => <option key={value} value={value}>{name}</option>)}
  </select>;
}

export function PurposeNodeSettings({node, graph, readOnly, portOptions, problem, materialInput, onChange, onInputSource}: {
  node: PurposeNode;
  graph: PurposeGraph;
  readOnly?: boolean;
  portOptions?: PurposePortOptions;
  problem?: ValidationFieldProblem;
  materialInput?: string;
  onChange: (node: PurposeNode) => void;
  onInputSource: (input: string, choice: PurposeInputChoice) => void;
}) {
  const problemId = useId();
  const [locatedSection, port, attribute] = getNodeProblemPath(problem);
  const field = problem?.field;
  const isInput = !!field && locatedSection === undefined && Object.hasOwn(node.inputs, field);
  const section = locatedSection ?? (isInput ? 'inputs' : field);
  const entry = typeof port === 'string' ? port : isInput ? field : undefined;
  const nameProblem = section === 'name' ? problem?.message : undefined;
  const purposeProblem = section === 'purpose' ? problem?.message : undefined;
  const inputsProblem = section === 'inputs' && (!entry || !Object.hasOwn(node.inputs, entry)) ? problem?.message : undefined;
  const outputsProblem = section === 'outputs' && (!entry || !Object.hasOwn(node.outputs, entry)) ? problem?.message : undefined;
  const completionProblem = section === 'completion' && (!entry || !Object.hasOwn(node.completion, entry)) ? problem?.message : undefined;
  const sectionProblem = !['name', 'purpose', 'inputs', 'outputs', 'completion'].includes(String(section)) ? problem?.message : undefined;
  const removeInput = (name: string) => onChange({...node, inputs: omitEntry(node.inputs, name),
    ...(node.subflow && {subflow: {...node.subflow, input_map: node.subflow.input_map.filter(entry => entry.port !== name)}})});
  const removeOutput = (name: string) => onChange({...node, outputs: omitEntry(node.outputs, name),
    ...(node.subflow && {subflow: {...node.subflow, output_map: omitEntry(node.subflow.output_map, name)}})});
  const removeCriterion = (name: string) => onChange({...node, completion: omitEntry(node.completion, name),
    ...(node.subflow && {subflow: {...node.subflow, evidence: omitEntry(node.subflow.evidence, name)}})});
  const updateInput = (name: string, kind: PurposePortKind, value?: PurposeValue, label?: string) => onChange({...node,
    inputs: {...node.inputs, [name]: {kind, ...(label ? {label} : {}), ...(value === undefined ? {} : {value})}}});
  const updateOutput = (name: string, kind: PurposePortKind, label?: string) => onChange({...node,
    outputs: {...node.outputs, [name]: {kind, ...(label ? {label} : {})}}});
  const remove = (label: string, action: () => void) => <button type="button" disabled={readOnly} className="button secondary"
    aria-label={`移除${label}`} onClick={action}><Trash2 size={13} /></button>;
  // A removed port may still be referenced by a wire or a delivery. Never recycle that identity.
  const newKey = (prefix:string,entries:object) => {
    const taken = [...Object.keys(entries),...graph.bindings.flatMap(item=>[item.source.output,item.target.input])];
    if ('deliverables' in graph && Array.isArray(graph.deliverables)) {
      for (const item of graph.deliverables) taken.push(item.source.output);
    }
    return nextName(prefix,taken.map(key=>key.toLowerCase()));
  };

  return <div className="purpose-settings" role={sectionProblem ? 'group' : undefined} {...invalidSection(sectionProblem, problemId)}>
    <ValidationFieldMessage id={problemId} message={sectionProblem} />
    <label className="parameter" data-purpose-config="purpose">预期结果
      <textarea rows={3} maxLength={4000} required value={node.purpose} disabled={readOnly} {...invalidControl(purposeProblem, problemId)}
        onChange={event => onChange({...node, purpose: event.target.value})} />
    </label>
    <ValidationFieldMessage id={problemId} message={purposeProblem} />
    <details className="purpose-optional-settings" open={nameProblem ? true : undefined}>
      <summary>目的卡名称</summary>
      <input aria-label="目的卡名称" maxLength={120} value={node.name} disabled={readOnly} {...invalidControl(nameProblem, problemId)}
        onChange={event => onChange({...node, name: event.target.value})}
        onBlur={event => {if (!readOnly && !event.target.value.trim()) onChange({...node, name: '目的节点'});}} />
      <ValidationFieldMessage id={problemId} message={nameProblem} />
    </details>
    <details className="purpose-optional-settings" open={Object.keys(node.inputs).length > 0 || section === 'inputs'}>
      <summary>输入材料</summary>
      <fieldset aria-label="输入端口" data-purpose-config="inputs" tabIndex={-1} {...invalidSection(inputsProblem, problemId)}>
        <ValidationFieldMessage id={problemId} message={inputsProblem} />
        {Object.entries(node.inputs).map(([name, {kind, value, label}],index) => {
          const title=label||defaultPortLabel(name,index,kind,'输入');
          const binding = graph.bindings.find(({target}) => target.node === node.id && target.input === name);
          const usedAsMaterial = materialInput === name || node.subflow?.input_map.some(entry => entry.port === name &&
            node.subflow?.nodes.some(step => step.id === entry.node && step.kind === 'content'));
          const target = {node: node.id, input: name};
          const options = listInputSources(graph, target, portOptions);
          const message = section === 'inputs' && entry === name ? problem?.message : undefined;
          const kindProblem = attribute === 'kind' ? message : undefined;
          const labelProblem = attribute === 'label' ? message : undefined;
          const valueProblem = !kindProblem && !labelProblem ? message : undefined;
          const focusSource = !!binding || (value === undefined && options.length > 0);
          const literalProblem = focusSource ? undefined : valueProblem;
          return <div className="purpose-setting-entry" key={name} data-purpose-config-input={name}>
            <div className="purpose-setting-line"><span>材料</span><KindPicker label={`${title} 输入类型`} kind={kind} readOnly={readOnly}
              problem={kindProblem} problemId={problemId} onChange={next => updateInput(name, next, isFilePortKind(next) ? value : undefined, label)} />
              {remove(`输入 ${title}`, () => removeInput(name))}</div>
            <ValidationFieldMessage id={problemId} message={kindProblem} />
            <input aria-label={`输入 ${index+1} 显示名`} placeholder={title} value={label ?? ''} maxLength={120} disabled={readOnly}
              {...invalidControl(labelProblem, problemId)} onChange={event => updateInput(name, kind, value, event.target.value)} />
            <ValidationFieldMessage id={problemId} message={labelProblem} />
            <div data-purpose-material>
              <InputSourcePicker graph={graph} label={title} portOptions={portOptions} target={target} options={options}
                readOnly={readOnly} problem={focusSource ? valueProblem : undefined} onChange={choice => onInputSource(name, choice)} />
              {!binding && (isFilePortKind(kind) && (kind !== 'text' || usedAsMaterial) && !portOptions?.historical || typeof value === 'object'
                ? <WorkspaceFileField label={title} value={value} readOnly={readOnly} problem={literalProblem}
                  kind={kind==='image'&&usedAsMaterial?'image':undefined}
                  onChange={next => updateInput(name, kind, next, label)} />
                : <><input aria-label={title} placeholder="填写内容，或选择其他步骤的结果" value={formatInputValue(value)} disabled={readOnly}
                  {...invalidControl(literalProblem, problemId)} onChange={event => updateInput(name, kind, event.target.value || undefined, label)} />
                  <ValidationFieldMessage id={problemId} message={literalProblem} /></>)}
            </div>
          </div>;
        })}
        {!readOnly && <NewEntryName label="输入端口" onAdd={title => updateInput(newKey('input',node.inputs),'file',undefined,title)} />}
      </fieldset>
    </details>
    <details className="purpose-optional-settings" open={Object.keys(node.outputs).length > 0 || section === 'outputs'}>
      <summary>输出要求</summary>
      <fieldset aria-label="输出端口" {...invalidSection(outputsProblem, problemId)}>
        <ValidationFieldMessage id={problemId} message={outputsProblem} />
        {Object.entries(node.outputs).map(([name, {kind, label}], index) => {
          const title=label||defaultPortLabel(name,index,kind,'输出');
          const message = section === 'outputs' && entry === name ? problem?.message : undefined;
          const labelProblem = attribute === 'label' ? message : undefined;
          return <div className="purpose-setting-entry" key={name}>
            <div className="purpose-setting-line"><span>结果</span><KindPicker label={`${title} 输出类型`} kind={kind} readOnly={readOnly}
              problem={labelProblem ? undefined : message} problemId={problemId} onChange={next => updateOutput(name, next, label)} />
              {remove(`输出 ${title}`, () => removeOutput(name))}</div>
            <input aria-label={`输出 ${index+1} 显示名`} placeholder={title} value={label ?? ''} maxLength={120} disabled={readOnly}
              {...invalidControl(labelProblem, problemId)} onChange={event => updateOutput(name, kind, event.target.value)} />
            <ValidationFieldMessage id={problemId} message={message} />
          </div>;
        })}
        {!readOnly && <NewEntryName label="输出端口" onAdd={title=>updateOutput(newKey('output',node.outputs),'file',title)}/>}
      </fieldset>
    </details>
    <details className="purpose-optional-settings" open={Object.keys(node.completion).length > 0 || section === 'completion'}>
      <summary>额外业务要求</summary>
      <fieldset aria-label="完成条件" data-purpose-config="completion" tabIndex={-1} {...invalidSection(completionProblem, problemId)}>
        <ValidationFieldMessage id={problemId} message={completionProblem} />
        {Object.entries(node.completion).map(([name, condition],index) => {
          const message = section === 'completion' && entry === name ? problem?.message : undefined;
          return <div className="purpose-setting-entry" key={name}>
            <div className="purpose-setting-line"><span>条件 {index+1}</span>{remove(`条件 ${index+1}`, () => removeCriterion(name))}</div>
            <textarea aria-label={`完成条件 ${index+1}`} rows={2} maxLength={4000} value={condition} disabled={readOnly}
              {...invalidControl(message, problemId)} onChange={event => onChange({...node, completion: {...node.completion, [name]: event.target.value}})} />
            <ValidationFieldMessage id={problemId} message={message} />
          </div>;
        })}
        {!readOnly && <NewEntryName label="完成条件" onAdd={condition => onChange({...node,
          completion: {...node.completion,[newKey('check',node.completion)]:condition}})} />}
      </fieldset>
    </details>
  </div>;
}
