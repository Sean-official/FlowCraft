import type {ReactNode} from 'react';
import type {NodeFact} from '../nodeFacts';
import type {PreviewChange} from '../graphDiff';
import type {Edge, Node} from '@xyflow/react';
import {STATUS} from '../../../runs/types';
import type {PausedPlanMark, PausedPlanMarks} from '../../../runs/plan/pausedPlanScope';
import type {CanvasLayout, OutputRef, SubflowLayout, WorkflowDeliverable} from '../../types';
import type {PurposeBinding, PurposeGraph, PurposeGraphNode, PurposePortKind, PurposePortOptions, PurposeSubflow} from '../types';

export type ConnectionSource = {type: 'data'; node: string; output: string} | {type: 'order'; node: string};
export type ConnectionTarget = {type: 'data'; node: string; input: string} | {type: 'order'; node: string};
export type CardDetails = {
  expanded: boolean;
  busy?: string;
  steps: string;
  summary?: string;
  failure?: string | null;
  previewPorts?: {inputs: Port[]; outputs: Port[]};
  toggle: () => void;
  plan?: () => void;
  review?: () => void;
};
export type Port = {name: string; label: string; kind?: PurposePortKind; missing?: boolean; preview?: boolean};
export type CanvasNode = Node<{
  spec: PurposeGraphNode;
  application?: string;
  selectionLabel?: string;
  inputs: Port[];
  outputs: Port[];
  state?: string;
  pausedMarks?: ReadonlySet<PausedPlanMark>;
  diff?: PreviewChange;
  details?: CardDetails;
  problem?: boolean;
  parent?: string;
  locked: boolean;
}, 'purposeGraphNode'>;
export type GroupNode = Node<{parent:string; title:string; controls?:ReactNode}, 'purposeInlineGroup'>;
export type BoundaryKind = 'start' | 'end';
export type BoundaryControls = {
  selected: BoundaryKind | null;
  caption: string;
  open: (kind:BoundaryKind|null) => void;
  assign?: (source:OutputRef) => void;
};
export type BoundaryNode = Node<{
  kind: BoundaryKind;
  caption?: string;
  active: boolean;
  accepting: boolean;
  open: () => void;
}, 'purposeBoundary'>;
export type DisplayNode = CanvasNode | GroupNode | BoundaryNode;
export type InlinePurposeGroup = {
  title: string;
  suggestionId?: string | null;
  graph: PurposeSubflow;
  baseline?: PurposeGraph;
  selected?: string;
  statuses?: Record<string,string>;
  pausedMarks?: PausedPlanMarks;
  problemNode?: string;
  controls?: (layout:SubflowLayout) => ReactNode;
  readOnly: boolean;
  persist: boolean;
  onChange: (graph: PurposeGraph) => void;
};
export type CanvasEdge = Edge<{
  type: 'data' | 'order';
  binding?: PurposeBinding;
  explicit: boolean;
  boundary?: BoundaryKind | 'delivery';
  viaY?: number;
  flowing?: boolean;
  diff?: PreviewChange;
  problem?: string;
  group?: string;
}, 'purposeGraphEdge'>;

export const inputHandleId = (name: string) => `in:${name}`;
export const outputHandleId = (name: string) => `out:${name}`;
export const orderInput = 'order-in';
export const orderOutput = 'order-out';
export const DATA_EDGE_COLOR = '#326fbc';
export const ORDER_EDGE_COLOR = '#788594';

export function executionStatusLabel(state: string) {
  return state === 'UNKNOWN' ? '结果未知' : STATUS[state] || state;
}

export type GraphViewProps = {
  running?: boolean;
  boundaries?: BoundaryControls;
  deliverables?:readonly WorkflowDeliverable[];
  runFacts?:ReadonlyMap<string,NodeFact>;
  onRunDetails?:()=>void;
  graph: PurposeGraph;
  comparison?: {graph:PurposeGraph;layout?:CanvasLayout};
  layout?: CanvasLayout;
  selected?: string | null;
  readOnly: boolean;
  statuses?: Record<string, string>;
  pausedMarks?: PausedPlanMarks;
  portOptions?: PurposePortOptions;
  details?: Record<string, CardDetails>;
  groups?: Record<string, InlinePurposeGroup>;
  onChange: (graph: PurposeGraph) => void;
  onSelect?: (id: string | null) => void;
  onSelectStep?: (parent: string, step: string) => void;
  onInspect?: (node: string|null, parent?:string) => void;
  onPickFile?: (node:string, parent?:string) => void;
  onInsert?: (source: string, target?: string) => void;
  onDeliverable?: (source: OutputRef) => void;
  onPositionsChange?: (positions: CanvasLayout['positions']) => void;
  onSubflowLayoutChange?: (parent:string, layout:SubflowLayout)=>void;
  onViewportChange?: (viewport: NonNullable<CanvasLayout['viewport']>) => void;
  problemNode?: string;
  focus?: {nodeId?: string; stepId?: string; openSteps?:boolean; keyboard?:boolean; center?:boolean} | null;
};
