import {EXTRACTION_LABEL} from '../../workflows/purpose/nodeLabels';
import type {PlanRevision, Run} from '../types';
import type {CanvasLayout} from '../../workflows/types';
import {getExecutionEdges} from '../../workflows/purpose/graph';
import type {
  PurposeFixedNode, PurposeGraph, PurposeGraphNode, PurposeRunProgress, PurposeWorkflowSpec,
} from '../../workflows/purpose/types';

type AddedStep = {id:string; parent?:string};
type RevisedPlan = {
  workflow: PurposeWorkflowSpec;
  added: Record<string, AddedStep>;
  revisedParents: Set<string>;
  topLevelChanged: boolean;
};

const tableInput = 'source';

function insertTableStep<T extends PurposeGraphNode>(graph: PurposeGraph<T>, target: string, id: string) {
  const affected = graph.nodes.find(step => step.id === target);
  if (!affected || affected.kind !== undefined) return null;
  const readsTable = (input: {node:string; input:string}) => input.node === target && input.input === tableInput;
  const {source, ...inputs} = affected.inputs;
  const extract: PurposeFixedNode = {id, tool: 'json.select', name: EXTRACTION_LABEL, inputs: source === undefined ? {} : {source}};
  const sourceNode = graph.bindings.find(binding => readsTable(binding.target))?.source.node;
  const priorDependencies = getExecutionEdges(graph).filter(edge => edge.target === target && edge.source !== sourceNode);
  return {
    nodes: graph.nodes.flatMap<T | PurposeFixedNode>(step => step === affected ? [extract, {...affected, inputs}] : [step]),
    bindings: [
      ...graph.bindings.map(binding => readsTable(binding.target) ? {...binding, target: {node: id, input: tableInput}} : binding),
      {source: {node: id, output: 'path'}, target: {node: target, input: tableInput}},
    ],
    order: [...graph.order, ...priorDependencies.map(edge => ({source: edge.source, target: id}))],
  };
}

export function buildRevisedPlan(workflow: PurposeWorkflowSpec, revisions: PlanRevision[], trace: Run['purpose_trace']): RevisedPlan {
  const added: RevisedPlan['added'] = {};
  const revisedParents = new Set<string>();
  let topLevelChanged = false;
  for (const revision of revisions) {
    if (revision.superseded) continue;
    const parameterEdit = revision.method === 'column_binding' || revision.method === 'chart.bar';
    if (parameterEdit || (revision.previous_tool === 'data.transform' && revision.replacement_tool === 'json.select')) {
      const origin = trace?.steps[revision.node_id];
      const replace = <T extends PurposeGraphNode>(node:T):T|PurposeFixedNode => {
        if (node.id !== (origin?.step ?? origin?.node ?? revision.node_id)
          || node.kind !== undefined) return node;
        if (revision.method === 'chart.bar') {
          return node.tool==='data.chart' ? {...node,inputs:{...node.inputs,chart_type:'bar'}} : node;
        }
        if (revision.method === 'column_binding') {
          const inputs = {...node.inputs};
          const keys = node.tool==='data.transform' ? ['rules'] as const
            : node.tool==='data.chart' ? ['label_column','value_column'] as const : [];
          for (const key of keys) {
            const value = revision.parameter_patch?.[key];
            if (typeof value==='string') inputs[key]=value;
          }
          return {...node,inputs};
        }
        if (node.tool !== 'data.transform') return node;
        const inputs = Object.fromEntries(Object.entries(node.inputs).filter(([key]) =>
          key === 'source' || key === 'target' || key === 'expected_sha256'));
        return {...node, tool:'json.select', inputs};
      };
      workflow = {...workflow, nodes:workflow.nodes.map(node => {
        if (!origin?.step) return replace(node);
        if (node.id !== origin.node || node.kind !== 'purpose' || !node.subflow) return node;
        if (!parameterEdit) revisedParents.add(node.id);
        return {...node, subflow:{...node.subflow, nodes:node.subflow.nodes.map(replace)}};
      })};
      continue;
    }
    if (revision.method !== 'json.select' || revision.added_steps.length !== 1) continue;
    const [executionId] = revision.added_steps;
    // The display-only ID cannot collide with an authored node inside a purpose card.
    const id = `runtime:${executionId}`;
    const origin = trace?.steps[revision.node_id];
    if (origin?.step) {
      const parent = workflow.nodes.find(node => node.id === origin.node);
      if (parent?.kind !== 'purpose' || !parent.subflow) continue;
      const changed = insertTableStep(parent.subflow, origin.step, id);
      if (!changed) continue;
      const input_map = parent.subflow.input_map.map(input =>
        input.node === origin.step && input.input === tableInput ? {...input, node: id} : input);
      const subflow = {...parent.subflow, ...changed, input_map};
      workflow = {...workflow, nodes: workflow.nodes.map(node => node === parent ? {...parent, subflow} : node)};
      added[executionId] = {id, parent: parent.id};
      revisedParents.add(parent.id);
    } else {
      const changed = insertTableStep(workflow, origin?.node || revision.node_id, id);
      if (!changed) continue;
      workflow = {...workflow, ...changed};
      added[executionId] = {id};
      topLevelChanged = true;
    }
  }
  return {workflow, added, revisedParents, topLevelChanged};
}

export function revisedPlanLayout(layout: CanvasLayout, plan: RevisedPlan): CanvasLayout {
  if (!plan.topLevelChanged && !plan.revisedParents.size) return layout;
  const subflows = Object.fromEntries(Object.entries(layout.subflows || {}).filter(([id]) => !plan.revisedParents.has(id)));
  return {positions: plan.topLevelChanged ? {} : layout.positions, viewport: null, subflows};
}

export function revisedPlanProgress(progress: PurposeRunProgress, plan: RevisedPlan): PurposeRunProgress {
  const nodes = {...progress.nodes};
  const purposes = {...progress.purposes};
  for (const [executionId, {id, parent}] of Object.entries(plan.added)) {
    const status = nodes[executionId] ?? 'PENDING';
    if (parent && purposes[parent]) {
      const card = purposes[parent];
      purposes[parent] = {
        ...card, steps: {...card.steps, [id]: status},
        status: ['RUNNING','NEEDS_REVIEW','UNKNOWN','FAILED','WAITING_APPROVAL','INTERRUPTED','PAUSED',
          'MODEL_UNCONFIRMED','MODEL_FAILED'].includes(status) ? status : card.status,
      };
    } else nodes[id] = status;
  }
  return {nodes, purposes};
}
