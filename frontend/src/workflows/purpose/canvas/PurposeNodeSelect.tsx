import {Fragment} from 'react';
import {TOOLS} from '../../tools';
import {getSubflowCandidate, getVisibleSteps} from '../subflow';
import {purposeNodeLabel, purposeNodeTitle, formatInputValue} from '../nodeLabels';
import type {PurposeCanvasPreview, PurposeGraphNode, PurposeOperation} from '../types';

function stepDetail(step: PurposeOperation) {
  const names = (paths: (string | undefined)[]) => [...new Set(paths
    .map(path => path?.trim().split(/[\\/]/).pop()).filter(Boolean))].join('、');
  if (step.kind === 'content') return names(Object.values(step.inputs).map(input => input.value?.path));
  const fields = Object.entries(TOOLS[step.kind === 'computer' ? 'app.background_artifact' : step.tool].fields);
  const values = (type: string) => fields.filter(([,field])=>field.type===type)
    .map(([key])=>formatInputValue(step.inputs[key]).trim()).filter(Boolean);
  return values('url').join('、') || names(values('path'));
}

export default function PurposeNodeSelect({nodes, preview, nodeId, stepId, onSelect}: {
  nodes: PurposeGraphNode[];
  preview?: PurposeCanvasPreview | null;
  nodeId: string | null;
  stepId?: string;
  onSelect: (node: string | null, step?: string) => void;
}) {
  const groups = nodes.map(node => {
    const title = purposeNodeTitle(node);
    const candidate = node.kind === 'purpose' ? getSubflowCandidate(node, preview) : null;
    const siblings = node.kind === 'purpose' ? getVisibleSteps(node, candidate?.subflow) : [];
    const titles = siblings.map(purposeNodeTitle);
    const steps = siblings.map((step, index) => {
      const title = titles[index];
      const detail = titles.indexOf(title) !== titles.lastIndexOf(title) ? stepDetail(step) : undefined;
      const removed = candidate && !candidate.subflow.nodes.some(actual=>actual.id===step.id);
      return {id: step.id, title, label: detail ? `${title} · ${detail}` : title, removed};
    });
    return {node, title, steps};
  });
  const group = groups.find(item => item.node.id === nodeId);
  const step = group?.steps.find(item => item.id === stepId);
  return <label className="studio-node-select">
    <span>{group && step ? `${group.title} › ${step.title}` : '选择节点'}</span>
    <select aria-label="选择节点" value={group ? step ? `${group.node.id}/${step.id}` : group.node.id : ''} onChange={event => {
      const [node, step] = event.target.value.split('/');
      onSelect(node || null, step);
    }}>
      <option value="">选择一个节点</option>
      {groups.map(({node, steps}) => {
        const label = purposeNodeLabel({nodes},node);
        return <Fragment key={node.id}>
          <option value={node.id}>{label}</option>
          {!!steps.length && <optgroup label={`${label} · 内部步骤`}>
            {steps.map((step, index) => <option key={step.id} value={`${node.id}/${step.id}`}>
              {step.label}{steps.some(other => other.id !== step.id && other.label === step.label) ? `（第 ${index + 1} 步）` : ''}
              {step.removed ? ' · 拟移除' : ''}
            </option>)}
          </optgroup>}
        </Fragment>;
      })}
    </select>
  </label>;
}
