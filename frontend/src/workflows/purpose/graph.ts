import type {WorkflowEdge} from '../types';
import type {ToolName} from '../tools';
import type {WorkspaceFileInput} from '../../workspace/fileReference';
import type {
  PurposePortOptions, PurposeContentNode, PurposeGraphNode, PurposeTarget, PurposeBinding, PurposeGraph,
  PurposeWorkflowSpec, PurposeNode,
} from './types';
import {purposeInputs, purposeOutputs, portAcceptsKind} from './operationCatalog';
import {PURPOSE_PORT_LABELS, purposeNodeLabel} from './nodeLabels';

export const emptyPurposeWorkflow = (): PurposeWorkflowSpec => ({schema_version: 5, name: '未命名工作流', nodes: [], bindings: [], order: [], deliverables: []});
export function newPurposeNode(id: string, purpose = '', file?: WorkspaceFileInput): PurposeNode {
  return {
    id, kind: 'purpose', name: '', purpose,
    inputs: file ? {source: {kind: 'file', value: file}} : {},
    outputs: {}, completion: {},
  };
}

export const newContentOperation = (id: string): PurposeContentNode => ({
  id, kind: 'content', instruction: '', inputs: {material_1: {kind: 'text', label: '材料 1'}}, output: {kind: 'text'},
});

export function getBindingError(graph: PurposeGraph, {source, target}: PurposeBinding, options?: PurposePortOptions) {
  const producer = graph.nodes.find(node => node.id === source.node);
  const consumer = graph.nodes.find(node => node.id === target.node);
  const output = producer && purposeOutputs(producer, options).find(port => port.name === source.output);
  const input = consumer && purposeInputs(consumer, options?.historical).find(port => port.name === target.input);
  if (!input || input.connectable === false || !output) return '原来的材料或结果已不可用，请重新选择来源';
  if (!portAcceptsKind(output.kind, input, consumer.kind !== 'purpose')) {
    return `${input.label}需要${PURPOSE_PORT_LABELS[input.kind]}，来源是${PURPOSE_PORT_LABELS[output.kind]}`;
  }
  return '';
}

export function orderEdgeKey({source, target}: WorkflowEdge) {
  return `${source}:${target}`;
}

export function bindingKey({source, target}: PurposeBinding) {
  return `${source.node}.${source.output}:${target.node}.${target.input}`;
}

export function getExecutionEdges(graph: PurposeGraph) {
  const pairs = new Map<string, WorkflowEdge & {explicit: boolean}>();
  for (const binding of graph.bindings) {
    const edge = {source: binding.source.node, target: binding.target.node, explicit: false};
    pairs.set(orderEdgeKey(edge), edge);
  }
  for (const edge of graph.order) pairs.set(orderEdgeKey(edge), {...edge, explicit: true});
  return [...pairs.values()];
}

export function canAddOrderEdge(graph: PurposeGraph, edge: WorkflowEdge) {
  return !graph.order.some(old => orderEdgeKey(old) === orderEdgeKey(edge)) && !wouldCreateCycle(graph, edge);
}

function wouldCreateCycle(graph: PurposeGraph, edge: WorkflowEdge) {
  const ordered = getExecutionEdges(graph);
  const reachable = new Set([edge.target]);
  for (const source of reachable) {
    for (const next of ordered) if (next.source === source) reachable.add(next.target);
  }
  return reachable.has(edge.source);
}

export function canBindInput(graph: PurposeGraph, binding: PurposeBinding, options?: PurposePortOptions) {
  const {source, target} = binding;
  if (getBindingError(graph, binding, options)) return false;
  return !wouldCreateCycle(disconnectInput(graph, target), {source: source.node, target: target.node});
}

export function disconnectInput<T extends PurposeGraph>(graph: T, target: PurposeTarget): T {
  return {...graph, bindings: graph.bindings.filter(binding => binding.target.node !== target.node || binding.target.input !== target.input)};
}

export function withoutGraphNode<T extends PurposeGraph>(graph:T,id:string):T {
  return {...graph, nodes:graph.nodes.filter(node=>node.id!==id),
    bindings:graph.bindings.filter(binding=>binding.source.node!==id&&binding.target.node!==id),
    order:graph.order.filter(edge=>edge.source!==id&&edge.target!==id)};
}

export function bindInput<T extends PurposeGraph>(graph: T, binding: PurposeBinding): T {
  const {node: id, input} = binding.target;
  const nodes = graph.nodes.map(node => {
    if (node.id !== id) return node;
    if (node.kind === 'purpose' || node.kind === 'content') {
      const declaration = {...node.inputs[input]};
      delete declaration.value;
      return {...node, inputs: {...node.inputs, [input]: declaration}};
    }
    const inputs = {...node.inputs};
    delete inputs[input];
    return {...node, inputs};
  });
  const {bindings} = disconnectInput(graph, binding.target);
  return {...graph, nodes, bindings: [...bindings, binding]};
}

export function listInputSources(graph: PurposeGraph, target: PurposeTarget, options?: PurposePortOptions) {
  return graph.nodes.flatMap(node => purposeOutputs(node, options).flatMap(port => {
    const binding = {source: {node: node.id, output: port.name}, target};
    if (!canBindInput(graph, binding, options)) return [];
    return [{binding, label: `${purposeNodeLabel(graph,node)} · ${port.label}`}];
  }));
}

// A tabular Word document takes its input at "table"; the two spreadsheet writers use "source".
// Move references with the operation so the wire and the value cannot drift apart on a format edit.
export function replaceGraphNode<T extends PurposeGraph>(graph:T, step:PurposeGraphNode):T {
  const previous = graph.nodes.find(item => item.id === step.id);
  const updated = {...graph, nodes: graph.nodes.map(node => node.id === step.id ? step : node)};
  if (!previous || previous.kind || step.kind || previous.tool === step.tool) return updated;
  const tablePort = (tool:ToolName) => tool === 'word.compose' ? 'table'
    : tool === 'data.export_xlsx' || tool === 'data.export_csv' ? 'source' : null;
  const oldInput = tablePort(previous.tool), input = tablePort(step.tool);
  if (!oldInput || !input || oldInput === input) return updated;
  const remap = <P extends PurposeTarget>(target:P):P =>
    target.node === step.id && target.input === oldInput ? {...target, input} : target;
  return {...updated, bindings: graph.bindings.map(binding=>({...binding,target:remap(binding.target)})),
    ...('input_map' in graph && Array.isArray(graph.input_map) ? {input_map:graph.input_map.map(remap)} : {})};
}
