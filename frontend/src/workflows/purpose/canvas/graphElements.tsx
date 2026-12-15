import {createContext, useContext, useEffect, type ReactNode} from 'react';
import {
  BaseEdge, EdgeLabelRenderer, Handle, Position, getSmoothStepPath, useStore, useUpdateNodeInternals,
  useViewport, type EdgeProps, type NodeProps,
} from '@xyflow/react';
import {
  AlertTriangle, ArrowRight, ArrowRightToLine, Check, ChevronDown, ChevronUp, Circle, ClipboardList,
  Clock, GitBranch, LoaderCircle, PackageCheck, Pause, PencilLine, Plus, RotateCcw, Sparkles, Target,
} from 'lucide-react';
import {isCompletedNodeStatus} from '../../../runs/types';
import {PAUSED_PLAN_MARKS} from '../../../runs/plan/pausedPlanScope';
import {TOOL_ICONS} from '../../tools';
import {operationCaption} from './OperationParameters';
import type {OutputRef} from '../../types';
import {PURPOSE_PORT_LABELS, purposeNodeTitle} from '../nodeLabels';
import {isFilePortKind} from '../operationCatalog';
import {
  type ConnectionSource, type ConnectionTarget, type Port, type CanvasNode, type GroupNode,
  type CanvasEdge, inputHandleId, outputHandleId, orderInput, orderOutput, CHANGE_LABELS, executionStatusLabel,
} from './graphModel';

export const GraphActions = createContext<{
  parameters: (id:string) => ReactNode;
  label: (id:string) => string;
  nodeReadOnly: (id:string)=>boolean;
  armed: ConnectionSource | null;
  canTarget: (target: ConnectionTarget) => boolean;
  arm: (source: ConnectionSource) => void;
  finish: (target: ConnectionTarget) => void;
  onInsert?: (source: string, target?: string) => void;
  onDeliverable?: (source: OutputRef) => void;
  tails: Set<string>;
} | null>(null);

const executionStatusIcons: Record<string, typeof Circle> = {
  BLOCKED: AlertTriangle,
  CONFLICT: AlertTriangle,
  MODEL_UNCONFIRMED: AlertTriangle,
  NEEDS_REVIEW: ClipboardList,
  PAUSED: Pause,
  UNKNOWN: AlertTriangle,
  WAITING_APPROVAL: Clock,
};
const pausedMarkIcons = {changed:PencilLine,recalculate:RotateCcw,retained:Check,pending:Clock,affected:GitBranch};

function TaskStatus({state}: {state: string}) {
  const Icon = isCompletedNodeStatus(state) ? Check : state === 'RUNNING' ? LoaderCircle : executionStatusIcons[state] || Circle;
  return <span className={`node-status ${state.toLowerCase()}`}><Icon size={state === 'DRAFT' ? 7 : 12}
    className={state === 'RUNNING' ? 'spin' : undefined} aria-hidden="true" />{executionStatusLabel(state)}</span>;
}

function PortRow({port, id, title, direction, removable}: {
  port: Port;
  id: string;
  title: string;
  direction: 'in' | 'out';
  removable: boolean;
}) {
  const actions = useContext(GraphActions)!;
  const input = direction === 'in';
  const target = {type: 'data', node: id, input: port.name} as const;
  const source = {type: 'data', node: id, output: port.name} as const;
  const readOnly = actions.nodeReadOnly(id) || removable || !!port.missing || !!port.preview;
  const ready = !readOnly && input && actions.canTarget(target);
  const active = !readOnly && !input && actions.armed?.type === 'data' && actions.armed.node === id && actions.armed.output === port.name;
  const label = `${title} ${input ? '输入' : '输出'} ${port.label}`;
  return <div className={`purpose-port purpose-port-${direction}${port.missing ? ' missing' : ''}`}
    data-purpose-input={input && !readOnly ? port.name : undefined} data-purpose-preview-port={port.preview ? direction : undefined}>
    <Handle id={input ? inputHandleId(port.name) : outputHandleId(port.name)} type={input ? 'target' : 'source'}
      position={input ? Position.Left : Position.Right} isConnectable={!readOnly} isConnectableStart={!input && !readOnly}
      isConnectableEnd={input && !readOnly} className={`purpose-data-handle${ready ? ' compatible' : ''}`} />
    <button className="purpose-port-button nodrag nopan nokey" type="button" aria-label={label} aria-pressed={input ? undefined : active}
      title={port.missing ? '请选择可用的材料或结果' : `${port.label} · ${port.kind ? PURPOSE_PORT_LABELS[port.kind] : ''}`}
      disabled={readOnly || (input && !ready)}
      onClick={event => {event.stopPropagation(); if (input) actions.finish(target); else actions.arm(source);}}>
      {port.label}
    </button>
    {!input && !id.startsWith('step:') && !readOnly && port.kind && isFilePortKind(port.kind) && actions.onDeliverable &&
      <button type="button" className="purpose-icon-button purpose-deliverable-button nodrag nopan nokey"
        aria-label={`将 ${title} 的 ${port.label} 作为交付物`} title="作为交付物"
        onClick={event => {event.stopPropagation(); actions.onDeliverable?.({node: id, output: port.name});}}>
        <PackageCheck size={14} />
      </button>}
  </div>;
}

export function StepControls({id, title, steps, expanded, onToggle, fixed = false}: {
  id: string;
  title: string;
  steps: string;
  expanded: boolean;
  onToggle: () => void;
  fixed?: boolean;
}) {
  const action = expanded ? '收起' : '展开';
  const Icon = expanded ? ChevronUp : ChevronDown;
  return <div className="purpose-step-controls">
    <span>{steps}</span>
    <button className="purpose-text-button purpose-step-toggle nodrag nopan nokey" type="button"
      data-purpose-step-toggle={fixed ? undefined : id} aria-expanded={expanded}
      aria-controls={expanded ? `purpose-group-${id}` : undefined} aria-label={`${action} ${title} 的步骤`}
      onClick={event => {event.stopPropagation(); onToggle();}}>
      {action}<Icon size={14} aria-hidden="true" />
    </button>
  </div>;
}

function GraphCard({id, data, selected}: NodeProps<CanvasNode>) {
  const {spec, details, diff, inputs, outputs, state, pausedMarks, problem, parent} = data;
  const actions = useContext(GraphActions)!;
  const recalculate = useUpdateNodeInternals();
  const signature = [...inputs.map(port => inputHandleId(port.name)), ...outputs.map(port => outputHandleId(port.name))].join(',');
  useEffect(() => {recalculate(id);}, [id, recalculate, signature]);
  const title = purposeNodeTitle(spec);
  const Icon = spec.kind === 'purpose' ? Target : spec.kind === 'content' ? Sparkles :
    spec.kind === 'computer' ? TOOL_ICONS['app.background_artifact'] : TOOL_ICONS[spec.tool];
  const readOnly = data.locked || diff === 'removed';
  const orderTarget = {type: 'order', node: id} as const;
  const orderSource = {type: 'order', node: id} as const;
  const canSetOrder = !readOnly && actions.canTarget(orderTarget);
  const orderArmed = actions.armed?.type === 'order' && actions.armed.node === id;
  const input = spec.kind === 'purpose' ? spec.purpose : spec.kind === 'content' ? spec.instruction :
    spec.kind === 'computer' ? [data.application, spec.task].filter(Boolean).join(' · ') : operationCaption(spec);
  return <article data-testid={`task-${spec.id}`} data-purpose-graph-node={spec.id} data-purpose-parent={parent}
    data-operation={'tool' in spec ? spec.tool : spec.kind}
    data-execution-state={state} data-paused-plan={pausedMarks&&[...pausedMarks].join(' ')} className={
      `purpose-card${selected ? ' selected' : ''}${details?.expanded ? ' expanded' : ''}${diff ? ` preview-${diff}` : ''}${canSetOrder ? ' order-target' : ''}${problem ? ' has-problem' : ''}`
    }>
    <div className="purpose-card-header">
      <Handle id={orderInput} type="target" position={Position.Left} isConnectable={!readOnly} isConnectableStart={false}
        className={`purpose-order-handle${canSetOrder ? ' compatible' : ''}`} />
      <Handle id={orderOutput} type="source" position={Position.Right} isConnectable={!readOnly} isConnectableEnd={false}
        className="purpose-order-handle" />
      <div className="purpose-card-title"><Icon size={16} aria-hidden="true" /><strong>{title}</strong></div>
      {problem && <AlertTriangle size={15} className="purpose-problem-icon" role="img" aria-label="此节点有待修正的问题" />}
      {!readOnly && <button className="purpose-icon-button purpose-arm-order nodrag nopan nokey" type="button"
        aria-label={`指定在 ${title} 之后运行`} title="点击后选择接下来要运行的步骤" aria-pressed={orderArmed}
        onClick={event => {event.stopPropagation(); actions.arm(orderSource);}}><ArrowRight size={15} /></button>}
      {canSetOrder && actions.armed && <button className="purpose-icon-button purpose-order-finish nodrag nopan nokey" type="button"
        aria-label={`接下来运行 ${title}`} onClick={event => {event.stopPropagation(); actions.finish(orderTarget);}}>
        <ArrowRightToLine size={15} />
      </button>}
    </div>
    {(inputs.length > 0 || outputs.length > 0) && <div className="purpose-ports">
      <div>{inputs.map(port => <PortRow key={port.name} port={port} id={id} title={title} direction="in" removable={diff === 'removed'} />)}</div>
      <div>{outputs.map(port => <PortRow key={port.name} port={port} id={id} title={title} direction="out" removable={diff === 'removed'} />)}</div>
    </div>}
    {input && input !== title && <p className="purpose-card-description" title={input}>{input}</p>}
    {!spec.kind && actions.parameters(id)}
    <div className="purpose-card-footer">
      {details && <StepControls id={spec.id} title={title} steps={details.steps} expanded={details.expanded} onToggle={details.toggle} />}
      {state && <TaskStatus state={state} />}
      {pausedMarks && [...pausedMarks].map(mark=>{
        const MarkIcon=pausedMarkIcons[mark];
        return <span key={mark} className="paused-plan-mark" data-plan-mark={mark}>
          <MarkIcon size={12} aria-hidden="true"/>{PAUSED_PLAN_MARKS[mark]}
        </span>;
      })}
      {details?.review?<button type="button" className="purpose-text-button purpose-review-link nodrag nopan nokey"
        onClick={event=>{event.stopPropagation();details.review?.();}}>步骤需核对</button>:details?.summary&&<span>{details.summary}</span>}
      {details?.busy && <LoaderCircle size={13} className="spin" aria-label={details.busy} />}
      {!details?.expanded && details?.plan && !details.busy && <button type="button" className="purpose-text-button nodrag nopan nokey"
        onClick={event => {event.stopPropagation(); details.plan?.();}}>AI 生成步骤</button>}
      {diff && <span className={`purpose-preview-chip ${diff}`}>{CHANGE_LABELS[diff]}</span>}
      {actions.tails.has(id) && actions.onInsert && !readOnly && <button type="button" className="purpose-icon-button nodrag nopan nokey"
        aria-label={`在「${title}」后添加节点`} onClick={event => {event.stopPropagation(); actions.onInsert?.(id);}}><Plus size={14} /></button>}
    </div>
    {details?.failure && <p className="purpose-error" title={details.failure}>{details.failure}</p>}
  </article>;
}

function GraphEdge({id, source, target, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, markerEnd, data, style}: EdgeProps<CanvasEdge>) {
  const actions = useContext(GraphActions)!;
  const [path, labelX, labelY] = getSmoothStepPath({sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition,
    borderRadius: 12, offset: data?.type === 'order' ? 27 : 16});
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} style={style} />
    {(data?.problem || ((data?.type === 'order' && !data.diff && !data.group) && actions.onInsert)) && <EdgeLabelRenderer>
      <div className="purpose-edge-label nodrag nopan" style={{left: labelX, top: labelY}}>
        {data?.problem && <span className="purpose-edge-problem" title={data.problem}>材料来源需检查</span>}
        {data?.type === 'order' && !data.diff && !data.group && actions.onInsert && <button type="button" className="purpose-icon-button"
          aria-label={`在「${actions.label(source)}」和「${actions.label(target)}」之间插入节点`} onClick={() => actions.onInsert?.(source, target)}><Plus size={13} /></button>}
      </div>
    </EdgeLabelRenderer>}
  </>;
}

function GroupOutline({data,positionAbsoluteX,width}:NodeProps<GroupNode>) {
  const {x,zoom}=useViewport();
  const canvasWidth=useStore(state=>state.width);
  // The group can be wider than the canvas between the two workbench panels.
  // Keep its existing controls in the visible part while inspecting distant steps.
  const groupWidth=width??0;
  const left=Math.max(0,Math.min(groupWidth,-x/zoom-positionAbsoluteX));
  const right=Math.min(groupWidth,(canvasWidth-x)/zoom-positionAbsoluteX);
  const toolbar=right>left?{marginLeft:left,width:right-left}:undefined;
  return <section className="purpose-inline-group" data-purpose-group={data.parent} id={`purpose-group-${data.parent}`}
    aria-label={`${data.title} 的内部步骤`}>
    <div style={toolbar}>
      <header className="purpose-group-heading nodrag nopan nokey">
        <strong>{data.title} · 内部步骤</strong>
      </header>
      {data.controls&&<div className="purpose-group-actions nodrag nopan nokey nowheel">{data.controls}</div>}
    </div>
  </section>;
}

export const nodeTypes = {purposeGraphNode: GraphCard, purposeInlineGroup: GroupOutline};
export const edgeTypes = {purposeGraphEdge: GraphEdge};
