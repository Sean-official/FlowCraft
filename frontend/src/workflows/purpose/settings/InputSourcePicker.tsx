import {useId} from 'react';
import {invalidControl, ValidationFieldMessage} from '../../ValidationField';
import {listInputSources} from '../graph';
import {purposeNodeTitle, defaultPortLabel} from '../nodeLabels';
import {purposeOutputs} from '../operationCatalog';
import type {PurposeGraph, PurposeInput, PurposeInputChoice, PurposePortOptions, PurposeTarget} from '../types';

export function InputSourcePicker({graph, target, label, portOptions, options, mapped, parentInputs = [], readOnly, problem, onChange}: {
  graph: PurposeGraph;
  target: PurposeTarget;
  label: string;
  portOptions?: PurposePortOptions;
  options: ReturnType<typeof listInputSources>;
  mapped?: string;
  parentInputs?: [string, PurposeInput][];
  readOnly?: boolean;
  problem?: string;
  onChange: (choice: PurposeInputChoice) => void;
}) {
  const problemId = useId();
  const binding = graph.bindings.find(item => item.target.node === target.node && item.target.input === target.input);
  const ref = (node: string, output: string) => `${node}.${output}`;
  const value = mapped ? `parent:${mapped}` : binding ? ref(binding.source.node, binding.source.output) : '';
  const unavailable = !!value && !options.some(({binding}) => ref(binding.source.node, binding.source.output) === value)
    && !parentInputs.some(([name]) => name === mapped);
  const producer = unavailable && binding ? graph.nodes.find(node => node.id === binding.source.node) : undefined;
  const port = producer && purposeOutputs(producer, portOptions).find(port => port.name === binding?.source.output);
  if (!options.length && !parentInputs.length && !value) return null;
  return <><label>{label}来自哪里
    <select value={value} disabled={readOnly} {...invalidControl(problem, problemId, unavailable)} onChange={event => {
      const next = event.target.value;
      const match = options.find(({binding}) => ref(binding.source.node, binding.source.output) === next);
      onChange(match ? {binding: match.binding} : next.startsWith('parent:') ? {port: next.slice(7)} : null);
    }}>
      <option value="">在这里选择文件或填写</option>
      {unavailable && <option value={value} disabled>{producer && port ? `${purposeNodeTitle(producer)} · ${port.label}` : '原来源不可用'}（需核对）</option>}
      {!!parentInputs.length && <optgroup label="这个目标提供的材料">
        {parentInputs.map(([name, port],index) => <option key={name} value={`parent:${name}`}>{port.label || defaultPortLabel(name,index,port.kind,'输入')}</option>)}
      </optgroup>}
      {!!options.length && <optgroup label="其他步骤的结果">
        {options.map(({binding, label}) => <option key={ref(binding.source.node, binding.source.output)} value={ref(binding.source.node, binding.source.output)}>{label}</option>)}
      </optgroup>}
    </select>
  </label><ValidationFieldMessage id={problemId} message={problem} /></>;
}
