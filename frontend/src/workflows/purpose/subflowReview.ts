import {stable} from '../../shared/stable';
import type {OutputRef} from '../types';
import {PURPOSE_PORT_LABELS, defaultPortLabel} from './nodeLabels';
import {getExecutionEdges} from './graph';
import {buildPurposeReview, emptyPurposeSubflow} from './subflow';
import type {PurposeNode, PurposeSubflow} from './types';

export function sameOutputReference(left: OutputRef | undefined, right: OutputRef | undefined) {
  return left?.node === right?.node && left?.output === right?.output;
}

function outputChain(subflow: PurposeSubflow, reference: OutputRef) {
  const dependencies = getExecutionEdges(subflow);
  const relevant = new Set([reference.node]);
  for (const target of relevant) {
    for (const edge of dependencies) if (edge.target === target) relevant.add(edge.source);
  }
  return stable({nodes: subflow.nodes.filter(node => relevant.has(node.id)),
    bindings: subflow.bindings.filter(binding => relevant.has(binding.target.node)),
    order: subflow.order.filter(edge => relevant.has(edge.target)),
    inputs: subflow.input_map.filter(item => relevant.has(item.node))});
}

export function changedOutputs(node: PurposeNode, candidate: PurposeSubflow) {
  const before = node.subflow ?? emptyPurposeSubflow();
  return Object.keys(node.outputs).filter(port => {
    const previous = before.output_map[port];
    const next = candidate.output_map[port];
    return !sameOutputReference(previous, next) || (previous && next && outputChain(before, previous) !== outputChain(candidate, next));
  });
}

export function purposeReviewDetails(node: PurposeNode) {
  const before = node.review;
  const now = buildPurposeReview(node);
  const changes: {label: string; before?: string; after?: string; steps?: string[]}[] = [];
  if (before?.purpose !== now.purpose) changes.push({label: '目的', before: before?.purpose, after: now.purpose});
  for (const field of ['completion', 'inputs', 'outputs'] as const) {
    const previous = before?.[field] || {};
    const current = now[field];
    for (const key of new Set([...Object.keys(previous), ...Object.keys(current)])) {
      const oldValue = previous[key], newValue = current[key];
      if (oldValue === newValue) continue;
      if (field === 'completion') {
        const step = node.subflow?.evidence[key]?.node;
        changes.push({label: '完成条件', before: oldValue, after: newValue, steps: step ? [step] : undefined});
      } else {
        const steps = field === 'inputs' ? node.subflow?.input_map.filter(item => item.port === key).map(item => item.node)
          : [node.subflow?.output_map[key]?.node].filter((step): step is string => !!step);
        const kindLabel = (value?: string) => value && PURPOSE_PORT_LABELS[value as keyof typeof PURPOSE_PORT_LABELS];
        const direction=field==='inputs'?'输入':'输出';
        const title=node[field][key]?.label || defaultPortLabel(key,Object.keys(newValue?current:previous).indexOf(key),
          now[field][key] || before?.[field][key] || 'file',direction);
        changes.push({label: direction+' · '+title,
          before: kindLabel(oldValue), after: kindLabel(newValue), steps});
      }
    }
  }
  const steps = new Set(changes.flatMap(change => change.steps || []));
  const step = before ? node.subflow?.nodes.find(operation => steps.has(operation.id)) : undefined;
  return {changes, step};
}
