import {MarkerType, type Rect, type XYPosition} from '@xyflow/react';
import {stable} from '../../../shared/stable';
import {PAUSED_PLAN_MARKS} from '../../../runs/plan/pausedPlanScope';
import type {WorkflowEdge} from '../../types';
import {bindingKey, getBindingError, getExecutionEdges, orderEdgeKey} from '../graph';
import {purposeInputs, purposeOutputs} from '../operationCatalog';
import {purposeNodeLabel, purposeNodeTitle} from '../nodeLabels';
import type {PurposeBinding, PurposeGraph, PurposePortOptions} from '../types';
import {
  type PreviewChange, type Port, type CanvasNode, type InlinePurposeGroup, type CanvasEdge, inputHandleId,
  outputHandleId, orderInput, orderOutput, DATA_EDGE_COLOR, ORDER_EDGE_COLOR, CHANGE_LABELS, executionStatusLabel, type GraphViewProps,
} from './graphModel';

export function positionNodes(graph: PurposeGraph, nested: boolean) {
  const position: Record<string, XYPosition> = {};
  const depth = new Map<string, number>();
  const rows = new Map<number, number>();
  const dependencies = getExecutionEdges(graph);
  // Resolve layers in document order, leaving malformed drafts visible in the first column.
  while (depth.size < graph.nodes.length) {
    const node = graph.nodes.find(node => !depth.has(node.id) && dependencies.every(edge => edge.target !== node.id || depth.has(edge.source)));
    if (!node) break;
    const parents = dependencies.filter(edge => edge.target === node.id);
    depth.set(node.id, Math.max(0, ...parents.map(edge => 1 + (depth.get(edge.source) ?? 0))));
  }
  for (const [index, node] of graph.nodes.entries()) {
    if (!dependencies.length) {
      position[node.id] = {x: (nested ? 28 : 70) + (index % 3) * 320,
        y: (nested ? 133 : 85) + Math.floor(index / 3) * 275};
      continue;
    }
    const layer = depth.get(node.id) ?? 0;
    const row = rows.get(layer) || 0;
    position[node.id] = {x: (nested ? 28 : 70) + layer * 320, y: (nested ? 133 : 85) + row * 275};
    rows.set(layer, row + 1);
  }
  return position;
}

function withMissingPorts(ports: Port[], names: string[]) {
  return ports.concat([...new Set(names.filter(name => !ports.some(port => port.name === name)))].map(name => ({name, label: '此项已移除', missing: true})));
}

export function buildGraphEdges(graph: PurposeGraph, baseline: PurposeGraph | undefined, portOptions: PurposePortOptions | undefined): CanvasEdge[] {
  const endpoint = (id:string, key?:string, output=false) => {
    const source = graph.nodes.some(node=>node.id===id) ? graph : baseline;
    const node = source?.nodes.find(node=>node.id===id);
    if (!source || !node) return '已移除节点';
    const title = purposeNodeLabel(source,node);
    if (!key) return title;
    const ports = output ? purposeOutputs(node,portOptions) : purposeInputs(node,portOptions?.historical);
    return title + ' · ' + (ports.find(port=>port.name===key)?.label || '此项已移除');
  };
  const dataEdge = (binding: PurposeBinding, diff?: PreviewChange): CanvasEdge => {
    const {source, target} = binding;
    const problem = diff === 'removed' ? '' : getBindingError(graph, binding, portOptions);
    const stroke = problem || diff === 'removed' ? '#b42318' : DATA_EDGE_COLOR;
    return {id: `data:${bindingKey(binding)}`, type: 'purposeGraphEdge', source: source.node, target: target.node,
      sourceHandle: outputHandleId(source.output), targetHandle: inputHandleId(target.input), className: 'purpose-data-edge',
      ariaLabel: `${diff ? `${CHANGE_LABELS[diff]} ` : ''}数据 ${endpoint(source.node,source.output,true)} 到 ${endpoint(target.node,target.input)}${problem ? ` · ${problem}` : ''}`,
      markerEnd: {type: MarkerType.ArrowClosed, color: stroke},
      style: {stroke: stroke===DATA_EDGE_COLOR?'var(--purpose-data)':'var(--danger)', strokeWidth: 2, opacity: diff === 'removed' ? .5 : 1},
      data: {type: 'data', binding, explicit: true, diff, problem}, deletable: diff !== 'removed'};
  };
  const orderEdge = (edge: WorkflowEdge & {explicit: boolean}, diff?: PreviewChange): CanvasEdge => {
    const {source, target, explicit} = edge;
    return {id: `order:${orderEdgeKey(edge)}`, type: 'purposeGraphEdge', source, target,
      sourceHandle: orderOutput, targetHandle: orderInput, className: 'purpose-order-edge',
      ariaLabel: `${diff ? `${CHANGE_LABELS[diff]} ` : ''}${explicit ? '手工顺序' : '数据依赖顺序'} ${endpoint(source)} 到 ${endpoint(target)}`,
      markerEnd: {type: MarkerType.ArrowClosed, color: ORDER_EDGE_COLOR}, style: {stroke: 'var(--purpose-order)', strokeDasharray: '5 4', strokeWidth: 1.6, opacity: diff === 'removed' ? .4 : 1},
      data: {type: 'order', explicit, diff}, deletable: explicit && diff !== 'removed'};
  };

  const order = getExecutionEdges(graph);
  if (!baseline) return [...order.map(edge => orderEdge(edge)), ...graph.bindings.map(binding => dataEdge(binding))];
  const oldOrder = getExecutionEdges(baseline);
  const edges = [
    ...order.map(edge => {
      const prior = oldOrder.find(prior => orderEdgeKey(prior) === orderEdgeKey(edge));
      return orderEdge(edge, !prior ? 'added' : prior.explicit !== edge.explicit ? 'changed' : undefined);
    }),
    ...graph.bindings.map(binding => dataEdge(binding, baseline.bindings.some(old => bindingKey(old) === bindingKey(binding)) ? undefined : 'added')),
    ...oldOrder.filter(old => !order.some(edge => orderEdgeKey(edge) === orderEdgeKey(old))).map(edge => orderEdge(edge, 'removed')),
    ...baseline.bindings.filter(old => !graph.bindings.some(binding => bindingKey(old) === bindingKey(binding))).map(binding => dataEdge(binding, 'removed')),
  ];
  return edges;
}

export const canvasGroupId = (id:string) => 'group:'+id;
export const canvasNodeId = (id:string,parent?:string) => parent ? 'step:'+parent+'/'+id : id;
const cardWidth = 238;
export const GROUP_PADDING = 28;
export const GROUP_HEADER_HEIGHT = 108;

export function getNodeRect(position:XYPosition,node:CanvasNode,sizes:Record<string,{width:number;height:number}>):Rect{
  const lines=Math.max(node.data.inputs.length,node.data.outputs.length);
  return {...position,width:sizes[node.id]?.width ?? cardWidth,height:sizes[node.id]?.height ?? (110+lines*26)};
}

export function buildGroupEdges(group: InlinePurposeGroup, parent:string, options?:PurposePortOptions):CanvasEdge[]{
  return buildGraphEdges(group.graph,group.baseline,options).map(edge=>({...edge,id:canvasGroupId(parent)+'/'+edge.id,
    source:canvasNodeId(edge.source,parent),target:canvasNodeId(edge.target,parent),data:{...edge.data!,group:parent}}));
}

export function buildCanvasNodes(graph:PurposeGraph,edges:CanvasEdge[],selected:string|null|undefined,locked:boolean,
  options:PurposePortOptions|undefined, statuses:Record<string,string>|undefined, problem:string|undefined,
  positions:Record<string,XYPosition>, details:GraphViewProps['details'], pausedMarks:GraphViewProps['pausedMarks'],
  parent?:string, baseline?:PurposeGraph):CanvasNode[]{
  const removed=baseline?.nodes.filter(node=>!graph.nodes.some(current=>current.id===node.id))||[];
  const oldPositions=baseline&&positionNodes(baseline,true);
  const used=new Set(Object.values(positions).map(point=>point.x+':'+point.y));
  return graph.nodes.concat(removed).map(spec=>{
    const id=canvasNodeId(spec.id,parent);
    const before=baseline?.nodes.find(node=>node.id===spec.id);
    const missing=removed.includes(spec);
    const diff=missing?'removed':baseline&&(!before?'added':stable(before)!==stable(spec)?'changed':undefined);
    let position=positions[spec.id]??oldPositions?.[spec.id]??{x:0,y:0};
    if(missing){
      while(used.has(position.x+':'+position.y))position={...position,y:position.y+275};
      used.add(position.x+':'+position.y);
    }
    const state=statuses?.[spec.id];
    const marks=pausedMarks?.get(spec.id);
    const statusLabels=marks?[...marks].map(mark=>PAUSED_PLAN_MARKS[mark]):state?[executionStatusLabel(state)]:[];
    return {id,type:'purposeGraphNode',selected:selected===spec.id,deletable:false,position,
      ariaLabel:statusLabels.length?[purposeNodeTitle(spec),...statusLabels].join(' · '):undefined,
      draggable:!locked&&diff!=='removed',dragHandle:'.purpose-card-title',style:{width:cardWidth},
      data:{spec,parent,diff,locked,details:details?.[spec.id],state,pausedMarks:marks,problem:problem===spec.id,
        application:spec.kind==='computer'?options?.capabilities?.find(item=>item.id===spec.capability)?.name:undefined,
        inputs:withMissingPorts([...purposeInputs(spec,options?.historical).filter(port=>port.connectable!==false &&
          (spec.kind || spec.tool!=='word.compose' || port.name!=='source' || options?.historical || spec.inputs.source ||
            edges.some(edge=>edge.target===id&&edge.data?.binding?.target.input==='source'))),
          ...(details?.[spec.id]?.previewPorts?.inputs||[]).map(port=>({...port,preview:true}))],
          edges.flatMap(edge=>edge.target===id&&edge.data?.binding?[edge.data.binding.target.input]:[])),
        outputs:withMissingPorts([...purposeOutputs(spec,options),...(details?.[spec.id]?.previewPorts?.outputs||[]).map(port=>({...port,preview:true}))],
          edges.flatMap(edge=>edge.source===id&&edge.data?.binding?[edge.data.binding.source.output]:[]))}};
  });
}

export function getCanvasBounds(rects:Rect[]):Rect{
  const x=Math.min(...rects.map(rect=>rect.x)), y=Math.min(...rects.map(rect=>rect.y));
  return {x,y,width:Math.max(...rects.map(rect=>rect.x+rect.width))-x,
    height:Math.max(...rects.map(rect=>rect.y+rect.height))-y};
}
