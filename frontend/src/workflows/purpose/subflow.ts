import type {
  PurposeOperation, PurposeReview, PurposeNode, PurposeInputChoice, PurposeSubflow, PurposeCanvasPreview,
} from './types';
import {disconnectInput, bindInput, replaceGraphNode} from './graph';

export function getSubflowCandidate(node: PurposeNode, preview?: PurposeCanvasPreview | null) {
  const candidate = preview?.nodeId === node.id && !preview.issue ? preview.candidate : null;
  return candidate?.subflow ? {...candidate, subflow: candidate.subflow} : null;
}

export function getVisibleSteps(node: PurposeNode, subflow = node.subflow) {
  const steps = subflow?.nodes || [];
  const removed = node.subflow?.nodes.filter(before => !steps.some(step => step.id === before.id)) || [];
  return [...steps, ...removed];
}

export function buildPurposeReview(node: PurposeNode): PurposeReview {
  return {
    purpose: node.purpose,
    inputs: Object.fromEntries(Object.entries(node.inputs).map(([name, {kind}]) => [name, kind])),
    outputs: Object.fromEntries(Object.entries(node.outputs).map(([name, {kind}]) => [name, kind])),
    completion: {...node.completion},
  };
}

export function emptyPurposeSubflow(): PurposeSubflow {
  return {nodes: [], bindings: [], order: [], input_map: [], output_map: {}, evidence: {}};
}

export function replacePurposeStep(subflow: PurposeSubflow, step: PurposeOperation): PurposeSubflow {
  const updated = replaceGraphNode(subflow, step);
  if (step.kind !== 'content') return updated;
  return {...updated,
    bindings: subflow.bindings.filter(({target}) => target.node !== step.id || target.input in step.inputs),
    input_map: subflow.input_map.filter(({node,input}) => node !== step.id || input in step.inputs)};
}

export function choosePurposeStepInput(subflow: PurposeSubflow, step: PurposeOperation, input: string, choice: PurposeInputChoice): PurposeSubflow {
  const target = {node: step.id, input};
  const graph = disconnectInput(subflow, target);
  const input_map = subflow.input_map.filter(entry => entry.node !== step.id || entry.input !== input);
  if (choice && 'binding' in choice) return {...bindInput(graph, choice.binding), input_map};
  if (!choice) return {...graph, input_map};
  if (step.kind === 'content') {
    const {...material} = step.inputs[input];
    delete material.value;
    return {...replacePurposeStep(graph, {...step, inputs: {...step.inputs, [input]: material}}),
      input_map: [...input_map, {port: choice.port, ...target}]};
  }
  const inputs = {...step.inputs};
  delete inputs[input];
  return {...replacePurposeStep(graph, {...step, inputs}), input_map: [...input_map, {port: choice.port, ...target}]};
}
