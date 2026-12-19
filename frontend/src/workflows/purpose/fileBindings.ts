import type {WorkspaceFileInput} from '../../workspace/fileReference';
import {nextName} from '../names';
import {disconnectInput, newPurposeNode, replaceGraphNode} from './graph';
import {isFilePortKind, purposeInputs} from './operationCatalog';
import {choosePurposeStepInput, replacePurposeStep} from './subflow';
import type {PurposeGraphNode, PurposeWorkflowSpec} from './types';

export function resolveFileTarget(graph: PurposeWorkflowSpec, nodeId?: string, field?: string, parentId?: string) {
  const owner = graph.nodes.find(node => node.id === parentId);
  const parent = owner?.kind === 'purpose' ? owner : undefined;
  const node = (parent ? parent.subflow?.nodes : graph.nodes)?.find(item => item.id === nodeId);
  const ports = node ? purposeInputs(node).filter(input => input.connectable !== false && isFilePortKind(input.kind)) : [];
  const input = field ? ports.find(port => port.name === field)?.name : ports.length === 1 ? ports[0].name : undefined;
  const needsPort = !!node && !input && (!!field || node.kind !== 'purpose' || ports.length > 1);
  const image = node?.kind === 'content' && !!input && node.inputs[input]?.kind === 'image';
  return {node, parent, input, needsPort, image};
}

function withFileInput(node: PurposeGraphNode, name: string | undefined, file: WorkspaceFileInput): PurposeGraphNode {
  if (node.kind === 'purpose') {
    const input = name || nextName('source', Object.keys(node.inputs));
    const port = node.inputs[input] ?? {kind: 'file'};
    return {...node, inputs: {...node.inputs, [input]: {...port, value: file}}};
  }
  if (!name) return node;
  if (node.kind === 'content') {
    return {...node, inputs: {...node.inputs, [name]: {...node.inputs[name], value: file}}};
  }
  return {...node, inputs: {...node.inputs, [name]: file}};
}

/** Recheck node identity after the asynchronous file read so a late reply cannot overwrite a newer edit. */
export function applyFileBinding(graph: PurposeWorkflowSpec, target: ReturnType<typeof resolveFileTarget>,
  file: WorkspaceFileInput, baseline?:PurposeWorkflowSpec): {workflow: PurposeWorkflowSpec; selected?: string} {
  const {node, parent, input} = target;
  if (target.needsPort) return {workflow: graph};
  if (!node) {
    const id = nextName('purpose', [...graph.nodes,...(baseline?.nodes??[])].map(item => item.id));
    return {workflow: {...graph, nodes: [...graph.nodes, newPurposeNode(id, '', file)]}, selected: id};
  }
  const updated = withFileInput(node, input, file);
  if (parent && input && node.kind !== 'purpose' && updated.kind !== 'purpose') {
    const latest = graph.nodes.find(item => item.id === parent.id);
    if (latest?.kind !== 'purpose' || !latest.subflow?.nodes.includes(node)) return {workflow: graph};
    const disconnected = choosePurposeStepInput(latest.subflow, node, input, null);
    const subflow = replacePurposeStep(disconnected, updated);
    return {workflow: replaceGraphNode(graph, {...latest, subflow})};
  }
  if (!graph.nodes.includes(node)) return {workflow: graph};
  const disconnected = input ? disconnectInput(graph, {node: node.id, input}) : graph;
  return {workflow: replaceGraphNode(disconnected, updated), selected: node.id};
}
