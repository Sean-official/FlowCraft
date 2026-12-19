import {useEffect, useMemo, useRef, useState} from 'react';
import {Check, Plus, Sparkles, X} from 'lucide-react';
import {isHttpsSource} from '../../../shared/publicUrl';
import {stable} from '../../../shared/stable';
import PurposeGraphView from './PurposeGraphView';
import type {CardDetails, InlinePurposeGroup} from './graphModel';
import PurposePlanningFeedback from './PurposePlanningFeedback';
import {isCompletedNodeStatus, STATUS} from '../../../runs/types';
import type {PausedCanvasMarks} from '../../../runs/plan/pausedPlanScope';
import type {CanvasLayout, OutputRef, SubflowLayout} from '../../types';
import {emptyPurposeSubflow, getSubflowCandidate, buildPurposeReview} from '../subflow';
import {getBindingError} from '../graph';
import {purposeInputs, purposeOutputs} from '../operationCatalog';
import {purposeNodeTitle, defaultPortLabel, formatInputValue} from '../nodeLabels';
import type {
  PurposeCanvasPreview, PurposeCapability, PurposePlanningIssue, PurposeRunProgress, PurposeSubflow,
  PurposeWorkflowSpec,
} from '../types';
import './purpose-canvas.css';
import type {GraphViewProps} from './graphModel';
import {changedOutputs, purposeReviewDetails} from '../subflowReview';

type Props = Pick<GraphViewProps,'runFacts'|'onRunDetails'|'boundaries'|'running'|'comparison'> & {
  workflow: PurposeWorkflowSpec;
  layout: CanvasLayout;
  onPositionsChange?: (positions: CanvasLayout['positions']) => void;
  onSubflowLayoutChange?: (parent: string, layout: SubflowLayout) => void;
  onViewportChange?: (viewport: NonNullable<CanvasLayout['viewport']>) => void;
  selected?: string | null;
  selectedStep?: {nodeId: string; stepId: string; reveal?: boolean} | null;
  onSelect?: (id: string | null) => void;
  onSelectStep?: (parent: string, step: string) => void;
  onInspect?: (node: string|null, parent?:string) => void;
  onPickFile?: (node:string, parent?:string) => void;
  onReview?: (parent: string, step?: string) => void;
  onChange?: (workflow: PurposeWorkflowSpec) => void;
  onInsert?: (source: string, target?: string) => void;
  onDeliverable?: (source: OutputRef) => void;
  readOnly?: boolean;
  statuses?: PurposeRunProgress;
  pausedMarks?: PausedCanvasMarks;
  revisedParents?: ReadonlySet<string>;
  preview?: PurposeCanvasPreview | null;
  planning?: string | null;
  capabilities?: readonly PurposeCapability[];
  onPlan?: (nodeId: string) => void;
  onAdopt?: (nodeId: string, layout: SubflowLayout) => void;
  onAdoptAndRun?: (nodeId: string, layout: SubflowLayout) => void;
  onDiscard?: (nodeId: string) => void;
  onPreviewChange?: (nodeId: string, subflow: PurposeSubflow) => void;
  onStepAdd?: (nodeId: string) => void;
  onMissingMaterial?: (nodeId: string, issue: PurposePlanningIssue) => void;
  onAddSource?: (nodeId: string) => void;
  onConfigureApplication?: (applicationId: string) => void;
  onConfigurePurpose?: (nodeId: string) => void;
  requestFailure?: string | null;
  problem?: {nodeId?: string; stepId?: string} | null;
  focus?: {nodeId?: string; stepId?: string; openSteps?: boolean; keyboard?: boolean; center?: boolean} | null;
};

const noSteps = emptyPurposeSubflow();

export default function PurposeCanvas({workflow, layout, comparison, selected, selectedStep, onSelect, onSelectStep, onInspect, onReview, onChange,
  onPositionsChange, onSubflowLayoutChange, onViewportChange, onInsert, onPickFile, readOnly, statuses, pausedMarks, revisedParents, preview, planning, capabilities,
  onDeliverable, onPlan, onAdopt, onAdoptAndRun, onDiscard, onPreviewChange, onStepAdd, onMissingMaterial, onAddSource, onConfigureApplication, onConfigurePurpose,
  requestFailure, problem, focus, runFacts, onRunDetails, boundaries, running}: Props) {
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const [navigation, setNavigation] = useState<Props['focus']>(null);
  const previewId = preview?.nodeId || requestFailure;
  const previewKey = preview?.suggestionId || preview?.issue?.code || requestFailure;
  const lastPreview = useRef<string | null>(null);
  useEffect(() => {
    const key = previewId && previewKey ? `${previewId}/${previewKey}` : null;
    if (key === lastPreview.current) return;
    lastPreview.current = key;
    if (previewId && key && selected === previewId && open[previewId] !== false) {
      setNavigation({nodeId: previewId, openSteps: true});
    }
  }, [previewId, previewKey, selected, open]);
  useEffect(() => {
    if (!selectedStep?.reveal) return;
    const {nodeId, stepId} = selectedStep;
    setOpen(current => current[nodeId] ? current : {...current, [nodeId]: true});
    setNavigation({nodeId, stepId, openSteps: true});
  }, [selectedStep]);
  useEffect(() => {
    if (!focus?.nodeId) {
      setNavigation(current=>current?.center||current?.keyboard?null:current);
      return;
    }
    const id = focus.nodeId;
    if (focus.stepId || focus.openSteps) setOpen(current => ({...current, [id]: true}));
    setNavigation(focus);
  }, [focus]);

  const historical = workflow.schema_version === 4;
  const portOptions = useMemo(() => ({historical, capabilities}), [historical, capabilities]);
  const locked = !!(readOnly || historical || !onChange);
  function show(nodeId: string, stepId?: string) {
    setOpen(current => ({...current, [nodeId]: true}));
    setNavigation({nodeId, stepId, openSteps: true});
  }

  const details: Record<string, CardDetails> = {};
  const groups: Record<string, InlinePurposeGroup> = {};
  for (const node of workflow.nodes) {
    if (node.kind !== 'purpose') continue;
    const issue = preview?.nodeId === node.id ? preview.issue : null;
    const candidate = getSubflowCandidate(node, preview);
    const canAdopt = !!candidate?.subflow.nodes.length;
    const requestFailed = requestFailure === node.id;
    const blocked = !!issue || requestFailed;
    const visible = candidate?.subflow || node.subflow || noSteps;
    const before = comparison?.graph.nodes.find(item=>item.id===node.id);
    const baseline = candidate ? node.subflow || noSteps : comparison
      ? (before?.kind==='purpose' && before.subflow) || noSteps : undefined;
    const changedSteps = !!baseline && stable(baseline)!==stable(visible);
    const expanded = open[node.id] ?? (!!candidate || blocked || changedSteps || !!revisedParents?.has(node.id)
      || !!node.subflow?.source_positions);
    const busy = planning === node.id;
    const stale = !!node.subflow?.nodes.length && (!node.review || stable(node.review) !== stable(buildPurposeReview(node)));
    const progress = statuses?.purposes?.[node.id];
    const finished = progress && Object.values(progress.steps).filter(isCompletedNodeStatus).length;
    const failed = progress && node.subflow?.nodes.find(step => ['FAILED', 'NEEDS_REVIEW', 'CONFLICT', 'REJECTED', 'BUDGET_EXCEEDED'].includes(progress.steps[step.id]));
    const steps = !candidate && progress ? `${finished}/${Object.keys(progress.steps).length} 步` : `${visible.nodes.length} 步`;
    const summary = blocked ? '暂时无法展开' : canAdopt ? '建议待采用' : candidate ? '候选需要步骤' : undefined;
    const failure = failed ? `${purposeNodeTitle(failed)} · ${STATUS[progress.steps[failed.id]]}` : progress?.failure;
    const plan = !locked && onPlan && !busy && node.purpose.trim() ? () => {show(node.id); onPlan(node.id);} : undefined;
    const previewPorts = candidate && {
      inputs: purposeInputs(candidate).filter(port => !Object.hasOwn(node.inputs, port.name)),
      outputs: purposeOutputs(candidate, portOptions).filter(port => !Object.hasOwn(node.outputs, port.name)),
    };
    details[node.id] = {expanded, busy: busy ? candidate ? '正在保存步骤' : '正在展开' : undefined,
      steps, summary, failure, previewPorts: previewPorts || undefined,
      toggle: () => {
        if (expanded) {
          setOpen(current => ({...current, [node.id]: false}));
          setNavigation(current => current?.nodeId === node.id ? null : current);
          if (selectedStep?.nodeId === node.id) (onInspect??onSelect)?.(node.id);
        } else {
          (onInspect??onSelect)?.(node.id);
          show(node.id);
        }
      },
      plan: !candidate && !blocked && !node.subflow?.nodes.length ? plan : undefined,
      review: stale && !candidate && !blocked && !locked && onReview ? () => {
        const step = purposeReviewDetails(node).step?.id;
        show(node.id, step);
        onReview(node.id, step);
      } : undefined,
    };
    if (!expanded) continue;
    const affected = candidate ? changedOutputs(node, candidate.subflow).map(name => node.outputs[name].label?.trim()
      || defaultPortLabel(name,Object.keys(node.outputs).indexOf(name),node.outputs[name].kind,'输出')) : [];
    const missingInput = issue?.code === 'missing_material' ? issue.input : undefined;
    const binding = missingInput && workflow.bindings.find(({target}) => target.node === node.id && target.input === missingInput);
    const material = missingInput ? node.inputs[missingInput] : undefined;
    const hasLiteral = material?.kind === 'url' || issue?.kind === 'url'
      ? typeof material?.value === 'string' && isHttpsSource(material.value)
      : !!formatInputValue(material?.value).trim();
    const materialReady = !!missingInput && (binding
      ? !getBindingError(workflow, binding, portOptions) : hasLiteral);
    const canAddSource = !locked && !busy && onAddSource && issue?.action === 'add_source';
    const retry = requestFailed || materialReady || (!canAddSource &&
      (issue?.code === 'invalid_candidate' || issue?.code === 'no_plan' || issue?.code === 'planning_gap'));
    groups[node.id] = {
      title: purposeNodeTitle(node), graph: visible, baseline,
      suggestionId: candidate ? preview?.suggestionId : undefined,
      selected: selectedStep?.nodeId === node.id ? selectedStep.stepId : readOnly && focus?.nodeId === node.id ? focus.stepId : undefined,
      statuses: candidate ? undefined : progress?.steps, problemNode: problem?.nodeId === node.id ? problem.stepId : undefined,
      pausedMarks: pausedMarks?.subflows.get(node.id),
      readOnly: locked || busy || (!!candidate && !onPreviewChange), persist: !!node.subflow && !candidate && !busy,
      onChange: graph => {
        const mapped = 'input_map' in graph && Array.isArray(graph.input_map) ? (graph as PurposeSubflow).input_map : visible.input_map;
        const subflow = {...visible, ...graph, nodes: graph.nodes.filter(step => step.kind !== 'purpose'),
          input_map: mapped.filter(mapping => !graph.bindings.some(({target}) => target.node === mapping.node && target.input === mapping.input))};
        if (candidate) onPreviewChange?.(node.id, subflow);
        else onChange?.({...workflow, nodes: workflow.nodes.map(current => current.id === node.id ? {...node, subflow} : current)});
      },
      controls: layout => <>
        {issue && <PurposePlanningFeedback issue={issue} materialReady={materialReady}
          onAddSource={canAddSource ? () => onAddSource(node.id) : undefined}
          onConfigureApplication={!locked && !busy ? onConfigureApplication : undefined} />}
        <div className="purpose-card-tools">
          {candidate ? <>
            {canAdopt && onAdopt && (!locked || busy) && <button type="button" className="button primary" disabled={locked || busy}
              onClick={() => onAdopt(node.id, layout)}><Check size={14} />采用步骤</button>}
            {canAdopt && onAdoptAndRun && (!locked || busy) && <button type="button" className="button primary" disabled={locked || busy}
              onClick={() => onAdoptAndRun(node.id, layout)}><Check size={14} />采用并运行</button>}
            {onDiscard && <button type="button" className="button secondary" disabled={busy} onClick={() => onDiscard(node.id)}><X size={14} />放弃建议</button>}
          </> : <>
            {plan && (!blocked || retry) && <button type="button" className="button secondary" onClick={plan}>
              <Sparkles size={14} />{retry ? '重新生成' : node.subflow?.nodes.length ? '重新规划' : 'AI 生成步骤'}
            </button>}
            {!locked && onMissingMaterial && issue?.code === 'missing_material' && <button type="button" className="button secondary"
              onClick={() => onMissingMaterial(node.id, issue)}>选择所需材料</button>}
            {!locked && onConfigurePurpose && issue?.code === 'invalid_candidate' && issue.stage && issue.stage !== 'response' &&
              <button type="button" className="button secondary" onClick={() => onConfigurePurpose(node.id)}>修改预期结果</button>}
          </>}
          {!locked && !busy && onStepAdd && <button type="button" className="button secondary" disabled={visible.nodes.length >= 12}
            onClick={() => onStepAdd(node.id)}><Plus size={15} />添加内部步骤</button>}
        </div>
        {!!previewPorts?.inputs.length && <p className="purpose-affected">拟新增输入 {previewPorts.inputs.map(port => port.label).join('、')}</p>}
        {!!previewPorts?.outputs.length && <p className="purpose-affected">拟新增输出 {previewPorts.outputs.map(port => port.label).join('、')}</p>}
        {!!affected.length && <p className="purpose-affected">受影响的对外输出 {affected.join('、')}</p>}
      </>,
    };
  }
  const graphStates = {...statuses?.nodes, ...Object.fromEntries(Object.entries(statuses?.purposes || {}).map(([id, item]) => [id, item.status]))};
  return <PurposeGraphView graph={workflow} layout={layout} comparison={comparison} selected={selectedStep ? null : selected} onSelect={onSelect}
    deliverables={workflow.deliverables} runFacts={runFacts} onRunDetails={onRunDetails} boundaries={boundaries} running={running}
    onSelectStep={onSelectStep} onInspect={onInspect} onPickFile={onPickFile} readOnly={locked} statuses={graphStates}
    pausedMarks={pausedMarks?.nodes} details={details} groups={groups}
    onChange={graph => onChange?.({...workflow, ...graph})}
    portOptions={portOptions} onInsert={onInsert} onDeliverable={onDeliverable} problemNode={problem?.nodeId} focus={navigation}
    onPositionsChange={onPositionsChange} onSubflowLayoutChange={onSubflowLayoutChange}
    onViewportChange={onViewportChange} />;
}
