import {MarkerType, type Rect, type XYPosition} from '@xyflow/react';
import {CHANGE_LABELS, compareNodes, type PreviewChange} from '../graphDiff';
import {PAUSED_PLAN_MARKS} from '../../../runs/plan/pausedPlanScope';
import type {WorkflowEdge} from '../../types';
import {bindingKey, getBindingError, getExecutionEdges, orderEdgeKey} from '../graph';
import {purposeInputs, purposeOutputs} from '../operationCatalog';
import {purposeNodeLabel, purposeNodeTitle} from '../nodeLabels';
import {joinResultLabel} from '../nodeFacts';
import type {PurposeBinding, PurposeGraph, PurposePortOptions} from '../types';
import {
  type Port, type CanvasNode, type InlinePurposeGroup, type CanvasEdge, inputHandleId,
  outputHandleId, orderInput, orderOutput, DATA_EDGE_COLOR, ORDER_EDGE_COLOR, executionStatusLabel, type GraphViewProps,
} from './graphModel';

export const COLUMN_PITCH = 320;
const ROW_PITCH = 275;
type Positions = Record<string, XYPosition>;
type Measurements = Record<string, {width:number;height:number}>;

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
      position[node.id] = {x: (nested ? 28 : 70) + (index % 3) * COLUMN_PITCH,
        y: (nested ? 133 : 85) + Math.floor(index / 3) * ROW_PITCH};
      continue;
    }
    const layer = depth.get(node.id) ?? 0;
    const row = rows.get(layer) || 0;
    position[node.id] = {x: (nested ? 28 : 70) + layer * COLUMN_PITCH, y: (nested ? 133 : 85) + row * ROW_PITCH};
    rows.set(layer, row + 1);
  }
  return position;
}

// Sparse layouts only record manually moved cards. Rebuild missing coordinates from the
// original topology before applying explicit edits so a deleted dependency cannot reflow a branch.
export function graphPositions(graph:PurposeGraph, nested:boolean, saved?:Positions, baseline?:PurposeGraph, previous?:Positions) {
  return {...positionNodes(graph,nested), ...(baseline?positionNodes(baseline,nested):{}), ...previous, ...saved};
}

function withMissingPorts(ports: Port[], names: string[]) {
  return ports.concat([...new Set(names.filter(name => !ports.some(port => port.name === name)))].map(name => ({name, label: '此项已移除', missing: true})));
}

export function buildGraphEdges(graph: PurposeGraph, baseline: PurposeGraph | undefined, portOptions: PurposePortOptions | undefined): CanvasEdge[] {
  const wire = (normal:string, diff?:PreviewChange) => diff==='removed'?'var(--change-removed)':diff==='added'?'var(--change-added)':normal;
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
    const stroke = problem ? 'var(--danger)' : wire('var(--purpose-data)',diff);
    return {id: `data:${bindingKey(binding)}`, type: 'purposeGraphEdge', source: source.node, target: target.node,
      sourceHandle: outputHandleId(source.output), targetHandle: inputHandleId(target.input), className: 'purpose-data-edge',
      ariaLabel: `${diff ? `${CHANGE_LABELS[diff]} ` : ''}数据 ${endpoint(source.node,source.output,true)} 到 ${endpoint(target.node,target.input)}${problem ? ` · ${problem}` : ''}`,
      markerEnd: {type: MarkerType.ArrowClosed, color: diff||problem ? stroke : DATA_EDGE_COLOR},
      style: {stroke, strokeWidth: diff==='added'?2.5:2, opacity: diff === 'removed' ? .6 : 1},
      data: {type: 'data', binding, explicit: true, diff, problem}, deletable: diff !== 'removed'};
  };
  const orderEdge = (edge: WorkflowEdge & {explicit: boolean}, diff?: PreviewChange): CanvasEdge => {
    const {source, target, explicit} = edge;
    return {id: `order:${orderEdgeKey(edge)}`, type: 'purposeGraphEdge', source, target,
      sourceHandle: orderOutput, targetHandle: orderInput, className: 'purpose-order-edge',
      ariaLabel: `${diff ? `${CHANGE_LABELS[diff]} ` : ''}${explicit ? '手工顺序' : '数据依赖顺序'} ${endpoint(source)} 到 ${endpoint(target)}`,
      markerEnd: {type: MarkerType.ArrowClosed, color: wire(ORDER_EDGE_COLOR,diff)},
      style: {stroke:wire('var(--purpose-order)',diff), strokeDasharray: '5 4', strokeWidth: diff==='added'?2.1:1.6, opacity: diff === 'removed' ? .6 : 1},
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
  return edges.map(edge=>edge.data?.diff==='removed'
    ?{...edge,selectable:false,focusable:false,className:edge.className+' preview-removed'}
    :edge.data?.diff?{...edge,className:edge.className+' preview-'+edge.data.diff}:edge);
}

export const canvasGroupId = (id:string) => 'group:'+id;
export const canvasNodeId = (id:string,parent?:string) => parent ? 'step:'+parent+'/'+id : id;
const cardWidth = 238;
export const GROUP_PADDING = 28;
export const GROUP_HEADER_HEIGHT = 108;

export function getNodeRect(position:XYPosition,node:CanvasNode,sizes:Measurements):Rect{
  const lines=Math.max(node.data.inputs.length,node.data.outputs.length);
  return {...position,width:sizes[node.id]?.width ?? cardWidth,height:sizes[node.id]?.height ?? (110+lines*26)};
}

// Only adjust the rendered copy. Deleted cards keep their old slot even if a new
// card would land there. An explicit drag must continue following the pointer.
export function separatePreviewNodes(nodes:CanvasNode[], edges:CanvasEdge[], sizes:Measurements, dragging:Positions) {
  const removed=nodes.filter(node=>node.data.diff==='removed').map(node=>getNodeRect(node.position,node,sizes));
  const fixed=nodes.filter(node=>node.data.diff!=='removed'&&node.data.diff!=='added');
  const overlaps=(a:Rect,b:Rect)=>a.x<b.x+b.width+18&&a.x+a.width+18>b.x&&a.y<b.y+b.height+18&&a.y+a.height+18>b.y;
  const displaced=fixed.filter(node=>removed.some(box=>overlaps(box,getNodeRect(node.position,node,sizes))));
  const occupied=removed.concat(fixed.filter(node=>!displaced.includes(node)).map(node=>getNodeRect(node.position,node,sizes)));
  for(const node of [...displaced,...nodes.filter(node=>node.data.diff==='added')]){
    const rect=getNodeRect(node.position,node,sizes);
    if(!dragging[node.id]){
      // An inserted step often lands on its consumer. Center it below the original
      // link to keep the incoming and returning wires on opposite sides.
      if(node.data.diff==='added'&&occupied.some(box=>overlaps(box,rect))){
        const incoming=edges.find(edge=>edge.target===node.id&&edge.data?.diff==='added');
        const outgoing=edges.find(edge=>edge.source===node.id&&edge.data?.diff==='added');
        const left=fixed.find(card=>card.id===incoming?.source);
        const right=fixed.find(card=>card.id===outgoing?.target);
        if(left&&right&&left.position.x<right.position.x)rect.x=(left.position.x+right.position.x)/2;
      }
      // Each shift clears at least one obstacle, including unusually tall parameter cards.
      for(const box of [...occupied].sort((a,b)=>a.y-b.y)){
        if(overlaps(box,rect))rect.y=Math.max(rect.y+ROW_PITCH,box.y+box.height+18);
      }
      node.position={x:rect.x,y:rect.y};
    }
    occupied.push(rect);
  }
}

// For A → B → C becoming A → C, a straight new wire would look as though it still
// enters B. Route the changed connection under the intervening cards in this group.
export function routePreviewEdge(edge:CanvasEdge, nodes:ReadonlyMap<string,CanvasNode>, rects:ReadonlyMap<string,Rect>):CanvasEdge {
  const data=edge.data;
  if(data?.diff!=='added'&&data?.diff!=='removed')return edge;
  const from=rects.get(edge.source),to=rects.get(edge.target);
  if(!from||!to||to.x-from.x-from.width<cardWidth+64)return edge;
  const top=Math.min(from.y,to.y),bottom=Math.max(from.y+from.height,to.y+to.height);
  const opposite=data.diff==='added'?'removed':'added';
  let bypass=false,low=bottom;
  for(const [id,node] of nodes){
    if(node.data.parent!==data.group)continue;
    const box=rects.get(id);
    if(!box||box.x<from.x+from.width+32||box.x+box.width>to.x-32||box.y>bottom||box.y+box.height<top)continue;
    if(node.data.diff===opposite)bypass=true;
    low=Math.max(low,box.y+box.height);
  }
  if(!bypass)return edge;
  return {...edge,data:{...data,viaY:low+(data.type==='order'?34:14)}};
}

export function buildGroupEdges(group: InlinePurposeGroup, parent:string, options?:PurposePortOptions):CanvasEdge[]{
  return buildGraphEdges(group.graph,group.baseline,options).map(edge=>({...edge,id:canvasGroupId(parent)+'/'+edge.id,
    source:canvasNodeId(edge.source,parent),target:canvasNodeId(edge.target,parent),data:{...edge.data!,group:parent}}));
}

export function buildCanvasNodes(graph:PurposeGraph,edges:CanvasEdge[],selected:string|null|undefined,locked:boolean,
  options:PurposePortOptions|undefined, statuses:Record<string,string>|undefined, problem:string|undefined,
  positions:Record<string,XYPosition>, details:GraphViewProps['details'], pausedMarks:GraphViewProps['pausedMarks'],
  parent?:string, baseline?:PurposeGraph):CanvasNode[]{
  return compareNodes(graph,baseline,id=>!!pausedMarks?.get(id)?.has('changed')).map(({spec,diff})=>{
    const id=canvasNodeId(spec.id,parent);
    const missing=diff==='removed';
    const position=positions[spec.id];
    const state=statuses?.[spec.id];
    const marks=pausedMarks?.get(spec.id);
    const statusLabels=marks?[...marks].filter(mark=>!diff||mark!=='changed').map(mark=>PAUSED_PLAN_MARKS[mark]):state?[executionStatusLabel(state)]:[];
    if(diff)statusLabels.unshift(CHANGE_LABELS[diff]);
    return {id,type:'purposeGraphNode',selected:!missing&&selected===spec.id,deletable:false,position,
      ariaLabel:statusLabels.length?[purposeNodeTitle(spec),...statusLabels].join(' · '):undefined,
      draggable:!locked&&!missing,selectable:!missing,connectable:!locked&&!missing,dragHandle:'.purpose-card-title',style:{width:cardWidth},
      data:{spec,parent,diff,locked:locked||missing,details:details?.[spec.id],state,pausedMarks:marks,problem:!missing&&problem===spec.id,
        application:spec.kind==='computer'?options?.capabilities?.find(item=>item.id===spec.capability)?.name:undefined,
        selectionLabel:joinResultLabel(missing&&baseline?baseline:graph,spec),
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
