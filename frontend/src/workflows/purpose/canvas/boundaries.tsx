import {Handle, MarkerType, Position, type NodeProps, type Rect} from '@xyflow/react';
import {Flag, Play} from 'lucide-react';
import type {WorkflowDeliverable} from '../../types';
import {isFilePortKind} from '../operationCatalog';
import {purposeNodeTitle} from '../nodeLabels';
import {getCanvasBounds} from './graphLayout';
import {
  DATA_EDGE_COLOR, ORDER_EDGE_COLOR, orderInput, orderOutput, outputHandleId,
  type BoundaryControls, type BoundaryNode, type CanvasEdge, type CanvasNode, type ConnectionSource,
} from './graphModel';
import './boundaries.css';

export function BoundaryCard({data:{kind,caption,active,accepting,open}}:NodeProps<BoundaryNode>){
  const start=kind==='start';
  const label=start?'开始':'结束';
  return <div data-boundary={kind} data-accepting={accepting} className="workflow-boundary">
    <Handle id={start?orderOutput:orderInput} type={start?'source':'target'}
      position={start?Position.Right:Position.Left} isConnectable={false}/>
    <button className="nodrag nopan nokey" type="button" onClick={open} aria-label={label}
      aria-pressed={active} aria-controls={active?'workflow-boundary-details':undefined}
      aria-description={start?'查看任务和输入材料':caption}
      title={start?'查看任务和输入材料':accepting?'将文件加入交付清单':caption}>
      {start?<Play size={15} fill="currentColor"/>:<Flag size={17}/>}
      <span><strong>{label}</strong>{!start&&<small>{accepting?'添加到交付':caption}</small>}</span>
    </button>
  </div>;
}

export function deliverySource(source:ConnectionSource|null, main:CanvasNode[]){
  if(source?.type!=='data')return;
  const node=main.find(node=>node.id===source.node);
  const port=node?.data.outputs.find(port=>port.name===source.output);
  if(node&&!node.data.locked&&port?.kind&&!port.missing&&!port.preview&&isFilePortKind(port.kind)){
    return {node:node.id,output:port.name};
  }
}

// Only the rendered scene contains these nodes. Compute the endpoints from the
// outer execution graph, independently of the list of files chosen for delivery.
export function buildBoundaries(main:CanvasNode[], mainEdges:CanvasEdge[], rects:Map<string,Rect>,
  controls:BoundaryControls, items:readonly WorkflowDeliverable[], active:ConnectionSource|null){
  const bounds=getCanvasBounds([...rects.values()]);
  const right=bounds.x+bounds.width;
  const roots=main.filter(node=>!mainEdges.some(edge=>edge.target===node.id));
  const leaves=main.filter(node=>!mainEdges.some(edge=>edge.source===node.id));
  const pending=controls.assign&&deliverySource(active,main);
  const nodes:BoundaryNode[]=[];
  const edges:CanvasEdge[]=[];
  const sources=new Set<string>();
  for(const kind of ['start','end'] as const){
    const start=kind==='start';
    const id='boundary:'+kind;
    const neighbors=start?roots:leaves;
    const width=start?92:132, height=start?42:56;
    const rows=neighbors.map(node=>node.position.y+22);
    const center=rows.length?(Math.min(...rows)+Math.max(...rows))/2:bounds.y+bounds.height/2;
    const position={x:start?bounds.x-width-76:right+76,y:center-height/2};
    nodes.push({id,position,width,height,measured:{width,height},type:'purposeBoundary',selectable:false,draggable:false,
      deletable:false,focusable:false,connectable:false,data:{
        kind,active:controls.selected===kind,caption:controls.caption,accepting:!start&&!!pending,
        open:()=>!start&&pending?controls.assign?.(pending):controls.open(kind),
      }});
    if(!start&&controls.selected==='end'){
      for(const {source,name} of items){
        const node=main.find(node=>node.id===source.node);
        if(!node?.data.outputs.some(port=>port.name===source.output&&!port.preview&&!port.missing))continue;
        const key='delivery:'+JSON.stringify([source.node,source.output]);
        if(edges.some(edge=>edge.id===key))continue;
        sources.add(node.id);
        const box=rects.get(node.id)!;
        const viaY=box.x+box.width<right-12?bounds.y+bounds.height+32:undefined;
        edges.push({id:key,type:'purposeGraphEdge',source:node.id,target:id,sourceHandle:outputHandleId(source.output),
          targetHandle:orderInput,className:'purpose-delivery-edge',ariaLabel:'交付 '+name+' · 来自'+purposeNodeTitle(node.data.spec),
          markerEnd:{type:MarkerType.ArrowClosed,color:DATA_EDGE_COLOR},style:{stroke:'var(--purpose-data)',strokeWidth:2.2},
          data:{type:'data',explicit:false,boundary:'delivery',viaY},selectable:false,focusable:false,deletable:false});
      }
      if(sources.size)continue;
    }
    for(const node of neighbors){
      const title=purposeNodeTitle(node.data.spec);
      edges.push({id:id+':'+node.id,type:'purposeGraphEdge',source:start?id:node.id,target:start?node.id:id,
        sourceHandle:orderOutput,targetHandle:orderInput,className:'purpose-boundary-edge',
        ariaLabel:start?'开始后运行 '+title:title+' 运行结束',selectable:false,focusable:false,deletable:false,
        markerEnd:{type:MarkerType.ArrowClosed,color:ORDER_EDGE_COLOR},
        style:{stroke:'var(--purpose-order)',strokeWidth:1.6,strokeDasharray:'5 4'},
        data:{type:'order',explicit:false,boundary:kind}});
    }
  }
  return {nodes,edges,sources};
}
