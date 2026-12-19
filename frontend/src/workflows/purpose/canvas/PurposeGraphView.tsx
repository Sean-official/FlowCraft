import {useEffect, useMemo, useRef, useState} from 'react';
import {
  Background, Controls, ReactFlow, ReactFlowProvider, getViewportForBounds, useNodesInitialized,
  useReactFlow, useStore, type Connection, type Edge, type Rect, type XYPosition,
} from '@xyflow/react';
import {Trash2, X} from 'lucide-react';
import {stable} from '../../../shared/stable';
import {isCompletedNodeStatus} from '../../../runs/types';
import {OperationParameters} from './OperationParameters';
import type {CanvasLayout, SubflowLayout} from '../../types';
import {
  bindInput, bindingKey, canBindInput, canAddOrderEdge, getExecutionEdges,
  replaceGraphNode,
} from '../graph';
import {purposeNodeTitle} from '../nodeLabels';
import {placePurposeSubflow} from './subflowPlacement';
import {
  type ConnectionSource, type ConnectionTarget, type CanvasNode, type DisplayNode, type CanvasEdge,
  orderInput, orderOutput, DATA_EDGE_COLOR, ORDER_EDGE_COLOR, type GraphViewProps,
} from './graphModel';
import {GraphActions, StepControls, nodeTypes, edgeTypes} from './graphElements';
import {buildBoundaries, deliverySource} from './boundaries';
import {
  graphPositions, separatePreviewNodes, buildGraphEdges, canvasGroupId, canvasNodeId, GROUP_PADDING, GROUP_HEADER_HEIGHT, getNodeRect, buildGroupEdges, buildCanvasNodes,
  getCanvasBounds, routePreviewEdge, COLUMN_PITCH,
} from './graphLayout';

const emptyPositions: Record<string, XYPosition> = {};

const noGroups: NonNullable<GraphViewProps['groups']> = {};

const fitOptions = {padding:.09,maxZoom:1};

function Canvas({graph,layout,comparison,selected,readOnly,statuses,running,deliverables,boundaries,runFacts,onRunDetails,pausedMarks,portOptions,details,groups=noGroups,
  onChange,onSelect,onSelectStep,onInspect,onInsert,onDeliverable,onPickFile,onPositionsChange,onSubflowLayoutChange,onViewportChange,problemNode,focus}:GraphViewProps){
  const element=useRef<HTMLDivElement>(null);
  const [armed,setArmed]=useState<ConnectionSource|null>(null);
  const [dragged,setDragged]=useState<ConnectionSource|null>(null);
  const [selectedEdge,setSelectedEdge]=useState<string|null>(null);
  const [duringDrag,setDuringDrag]=useState(emptyPositions);
  const [sizes,setSizes]=useState<Record<string,{width:number;height:number}>>({});
  const [suggestionPositions,setSuggestionPositions]=useState<{id:string;positions:CanvasLayout['positions']}|null>(null);
  const [returnParent,setReturnParent]=useState<string|null>(null);
  const viewsBeforeExpansion=useRef(new Map<string,NonNullable<CanvasLayout['viewport']>>());
  const [clippedStepToggle,setClippedStepToggle]=useState<string|null>(null);
  const view=useReactFlow<DisplayNode,CanvasEdge>();
  const savedViewport=layout?.viewport??null;
  const comparing=!!comparison;
  const appliedViewport=useRef({savedViewport,comparing});
  const canvasWidth=useStore(state=>state.height>0?state.width:0);
  const canvasHeight=useStore(state=>state.height);
  const density=useStore(state=>state.transform[2]<.58?'overview':state.transform[2]<.84?'compact':'detail');
  const nodesMeasured=useNodesInitialized();
  const fittedLayout=useRef('');
  const structure=stable([graph.nodes.map(node=>node.id),getExecutionEdges(graph),comparison?.graph.nodes.map(node=>node.id)]);
  const fittingOnOpen=useRef(false);
  const autoViewport=useRef<CanvasLayout['viewport']>(null);
  useEffect(()=>{
    if(!view.viewportInitialized)return;
    // Locating a change pans a temporary preview. Restore the editor's saved view on return.
    const previous=appliedViewport.current;
    appliedViewport.current={savedViewport,comparing};
    if(!(previous.comparing&&!comparing)&&stable(savedViewport)===stable(previous.savedViewport))return;
    if(savedViewport)void view.setViewport(savedViewport);
    else {
      // Focus mode removes both side panels. Fit after their new container
      // has been measured instead of enqueuing a fit with the old width.
      fittedLayout.current='';
      autoViewport.current=null;
    }
  },[savedViewport,comparing,view]);
  const baseline=comparison?.graph;
  const previous=comparison?.layout;
  const positions=useMemo(()=>graphPositions(graph,false,layout?.positions,baseline,previous?.positions),
    [graph,layout?.positions,baseline,previous?.positions]);
  const mainEdges=useMemo(()=>buildGraphEdges(graph,baseline,portOptions),[graph,baseline,portOptions]);
  const main=buildCanvasNodes(graph,mainEdges,selected,readOnly,portOptions,statuses,problemNode,
    {...positions,...duringDrag},details,pausedMarks,undefined,baseline);
  if(baseline)separatePreviewNodes(main,mainEdges,sizes,duringDrag);
  const liveNodes=main.filter(node=>node.data.diff!=='removed');
  const liveEdges=mainEdges.filter(edge=>edge.data?.diff!=='removed');
  const nodeMap=new Map(main.map(node=>[node.id,node]));
  const rects=new Map(main.map(node=>[node.id,getNodeRect(node.position,node,sizes)]));
  const obstacles=[...rects.values()];
  // The controlled nodes must carry their measurements across planner and inspector renders.
  const scene:DisplayNode[]=main.map(node=>({...node,measured:sizes[node.id]}));
  const model=[...mainEdges];
  const placement:Record<string,{bounds:Rect;layout:SubflowLayout;persist:boolean}>={};
  for(const [parent,group] of Object.entries(groups)){
    const anchor=rects.get(parent);
    if(!anchor)continue;
    const original=previous?.subflows?.[parent];
    const saved=layout?.subflows?.[parent]??original;
    const preview=group.suggestionId&&suggestionPositions?.id===group.suggestionId?suggestionPositions.positions:{};
    const basePositions=graphPositions(group.graph,true,saved?.positions,group.baseline,original?.positions);
    const plan={...basePositions,...preview};
    const drawn=buildGroupEdges(group,parent,portOptions);
    const steps=buildCanvasNodes(group.graph,drawn,group.selected,readOnly||group.readOnly,portOptions,group.statuses,
      group.problemNode,plan,undefined,group.pausedMarks,parent,group.baseline);
    if(group.baseline)separatePreviewNodes(steps,drawn,sizes,duringDrag);
    const footprint=steps.map(node=>getNodeRect(node.position,node,sizes));
    const width=Math.max(354,...footprint.map(box=>box.x+box.width+GROUP_PADDING));
    const height=Math.max(steps.length?245:132,...footprint.map(box=>box.y+box.height+GROUP_PADDING));
    const prior=saved&&{x:anchor.x+saved.origin.x,y:anchor.y+saved.origin.y};
    const point=placePurposeSubflow(anchor,{width,height},obstacles,prior);
    const bounds={...point,width,height};
    const positions=Object.fromEntries(steps.filter(step=>step.data.diff!=='removed').map(step=>[step.data.spec.id,step.position]));
    const origin={x:point.x-anchor.x,y:point.y-anchor.y};
    placement[parent]={bounds,layout:{origin,positions},persist:group.persist};
    const originalSteps=new Set(group.baseline?.nodes.map(step=>step.id));
    const proposedPositions=Object.fromEntries(Object.entries(positions).filter(([id,point])=>
      !originalSteps.has(id)||point.x!==basePositions[id].x||point.y!==basePositions[id].y));
    obstacles.push(bounds);
    rects.set(canvasGroupId(parent),bounds);
    scene.push({id:canvasGroupId(parent),type:'purposeInlineGroup',position:point,deletable:false,draggable:false,
      selectable:false,focusable:false,connectable:false,zIndex:1,width,height,
      data:{parent,title:group.title,controls:group.controls?.({origin,positions:proposedPositions})}});
    for(const node of steps){
      const position=duringDrag[node.id]||{x:point.x+node.position.x,y:point.y+node.position.y};
      const placed:CanvasNode={...node,position,measured:sizes[node.id],extent:[[point.x+GROUP_PADDING,point.y+GROUP_HEADER_HEIGHT],
        [point.x+width-GROUP_PADDING,point.y+height-GROUP_PADDING]]};
      nodeMap.set(node.id,placed);
      rects.set(node.id,getNodeRect(position,placed,sizes));
      scene.push(placed);
    }
    model.push(...drawn);
  }

  const active=dragged||armed;
  if(boundaries&&liveNodes.length){
    const ends=buildBoundaries(liveNodes,liveEdges,rects,boundaries,deliverables??[],active);
    for(const node of ends.nodes){
      rects.set(node.id,{...node.position,width:node.width!,height:node.height!});
      scene.push(node);
    }
    for(const node of scene)if(ends.sources.has(node.id))node.className='delivery-source';
    model.push(...ends.edges);
  }
  const currentScene=useRef({rects,placement});
  currentScene.current={rects,placement};
  useEffect(()=>{
    // Refit on panel resize and structural edits without persisting the automatic viewport.
    // An explicit pan or zoom, and navigation into a group, take precedence.
    if(savedViewport||!view.viewportInitialized||!canvasWidth||!nodesMeasured||focus?.nodeId)return;
    const frame=requestAnimationFrame(()=>{
      const panel=element.current;
      if(!panel?.clientWidth||!panel.clientHeight)return;
      const fitKey=panel.clientWidth+':'+panel.clientHeight+':'+structure;
      const refit=fittedLayout.current===fitKey;
      if(refit&&stable(view.getViewport())!==stable(autoViewport.current))return;
      const boxes=Array.from(currentScene.current.rects.values());
      if(!boxes.length)return;
      const bounds=getCanvasBounds(boxes);
      // Keep the insertion buttons and the delivery route inside the viewport.
      const padded={...bounds,y:bounds.y-14,height:bounds.height+52};
      const viewport=getViewportForBounds(padded,panel.clientWidth,panel.clientHeight,.12,fitOptions.maxZoom,fitOptions.padding);
      // Expanding a compact card can increase its height. Only shrink an existing
      // auto-fit so crossing a density threshold cannot cause a zoom loop.
      if(refit&&autoViewport.current&&viewport.zoom>=autoViewport.current.zoom-.001)return;
      fittedLayout.current=fitKey;
      fittingOnOpen.current=true;
      autoViewport.current=viewport;
      void view.setViewport(viewport).finally(()=>{fittingOnOpen.current=false;});
    });
    return ()=>cancelAnimationFrame(frame);
  },[savedViewport,view,canvasWidth,canvasHeight,nodesMeasured,sizes,focus?.nodeId,structure]);

  function reveal(parent:string,step?:string,openGroup=false,locate=false,review=false){
    const {rects}=currentScene.current;
    const panel=element.current;
    const node=rects.get(parent);
    if(!panel?.clientWidth||!node)return;
    const currentViewport=view.getViewport();
    if(openGroup&&!viewsBeforeExpansion.current.has(parent)){
      viewsBeforeExpansion.current.set(parent,currentViewport);
    }
    // Returning from a distant group restores the original neighborhood. Merely
    // panning until its owner is at the screen edge can strand neighboring cards
    // behind the details pane despite their unchanged world positions.
    const viewport=openGroup?currentViewport:viewsBeforeExpansion.current.get(parent)??currentViewport;
    if(!openGroup)viewsBeforeExpansion.current.delete(parent);
    const box=openGroup?rects.get(canvasGroupId(parent)):undefined;
    const hot=step?rects.get(canvasNodeId(step,parent)):undefined;
    const width=panel.clientWidth-44,height=panel.clientHeight-100;
    if(width<=0||height<=0)return;
    // Fit the group when it only needs a modest zoom reduction. On very large
    // graphs keep the selected step legible and use the visible toolbar above.
    const fitZoom=box?Math.min(width/box.width,height/box.height):viewport.zoom;
    const selected=hot??node;
    const readableZoom=Math.min(1,width/selected.width,Math.max(.8,height/selected.height));
    // A new review should show the inputs and destination around the interrupted step
    // when possible. An explicit request to locate a step still uses the full zoom.
    const reviewZoom=Math.min(readableZoom,Math.max(.8,width/(selected.width+2*COLUMN_PITCH)));
    const zoom=review?reviewZoom:locate?Math.max(viewport.zoom,readableZoom)
      :box&&fitZoom>=Math.min(.55,viewport.zoom)?Math.min(viewport.zoom,fitZoom):viewport.zoom;
    const fits=(rect:Rect)=>rect.width*zoom<=width&&rect.height*zoom<=height;
    const combined=box?getCanvasBounds([node,box]):node;
    const leading=box&&{x:box.x,y:box.y,width:Math.min(box.width,width/zoom),height:Math.min(box.height,height/zoom)};
    const target=locate?selected:fits(combined)?combined:hot||(box&&fits(box)?box:leading)||node;
    const shift=(current:number,start:number,end:number,min:number,max:number)=>{
      if((end-start)*zoom>max-min)return min-start*zoom;
      if(locate)return (min+max-(start+end)*zoom)/2;
      if(start*zoom+current<min)return min-start*zoom;
      if(end*zoom+current>max)return max-end*zoom;
      return current;
    };
    if(openGroup)setReturnParent(parent);
    void view.setViewport({
      x:shift(viewport.x,target.x,target.x+target.width,22,panel.clientWidth-22),
      y:shift(viewport.y,target.y,target.y+target.height,65,panel.clientHeight-35),
      zoom,
    });
  }
  const focusedGroup=!!(focus?.nodeId&&placement[focus.nodeId]);
  const revealRef=useRef(reveal);
  revealRef.current=reveal;
  useEffect(()=>{
    if(!focus?.nodeId||!view.viewportInitialized||(focus.openSteps||focus.stepId)&&!focusedGroup)return;
    const parent=focus.nodeId;
    let second=0;
    const frame=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>{
      revealRef.current(parent,focus.stepId,!!(focus.openSteps||focus.stepId),focus.keyboard||focus.center,focus.center);
      if(focus.keyboard){
        const id=focus.stepId?canvasNodeId(focus.stepId,parent):parent;
        const node=element.current?.querySelector<HTMLElement>(`.react-flow__node[data-id="${CSS.escape(id)}"]`);
        if(node){
          element.current?.scrollIntoView({block:'nearest'});
          node.focus({preventScroll:true});
        }
      }
    });});
    return ()=>{cancelAnimationFrame(frame);cancelAnimationFrame(second);};
  },[focus,focusedGroup,view.viewportInitialized]);

  const returnGroup=returnParent&&groups[returnParent]?returnParent:null;
  const returnDetails=returnGroup?details?.[returnGroup]:undefined;
  function findStepToggle(parent:string){
    return element.current?.querySelector<HTMLButtonElement>(`[data-purpose-step-toggle="${parent}"]`);
  }
  useEffect(()=>{
    if(!returnGroup)return;
    const toggle=findStepToggle(returnGroup);
    if(!toggle)return;
    const observer=new IntersectionObserver(([entry])=>{
      setClippedStepToggle(entry.intersectionRatio>=.99?null:returnGroup);
    },{root:element.current,threshold:.99});
    observer.observe(toggle);
    return ()=>observer.disconnect();
  },[returnGroup]);

  const sourceFor=(node:string,handle:string|null|undefined):ConnectionSource|null=>{
    if(handle===orderOutput)return {type:'order',node};
    return handle?.startsWith('out:')?{type:'data',node,output:handle.slice(4)}:null;
  };
  const targetFor=(node:string,handle:string|null|undefined):ConnectionTarget|null=>{
    if(handle===orderInput)return {type:'order',node};
    return handle?.startsWith('in:')?{type:'data',node,input:handle.slice(3)}:null;
  };
  const endpoints=(connection:Connection|Edge)=>[sourceFor(connection.source,connection.sourceHandle),targetFor(connection.target,connection.targetHandle)] as const;
  function connectionScope(source:ConnectionSource|null,target:ConnectionTarget|null){
    if(!source||!target||source.type!==target.type)return;
    const origin=nodeMap.get(source.node), consumer=nodeMap.get(target.node);
    if(!origin||!consumer||origin.data.locked||consumer.data.locked||origin.data.diff==='removed'||consumer.data.diff==='removed'||
      origin.data.parent!==consumer.data.parent)return;
    const parent=origin.data.parent;
    return {origin:origin.data.spec.id,target:consumer.data.spec.id,
      graph:parent?groups[parent].graph:graph,change:parent?groups[parent].onChange:onChange};
  }
  function canConnect(source:ConnectionSource|null,target:ConnectionTarget|null){
    const scope=connectionScope(source,target);
    if(!scope)return false;
    if(source?.type==='order'&&target?.type==='order')return canAddOrderEdge(scope.graph,{source:scope.origin,target:scope.target});
    return source?.type==='data'&&target?.type==='data'&&canBindInput(scope.graph,
      {source:{node:scope.origin,output:source.output},target:{node:scope.target,input:target.input}},portOptions);
  }
  function commit(source:ConnectionSource|null,target:ConnectionTarget|null){
    if(!canConnect(source,target))return;
    const scope=connectionScope(source,target)!;
    if(source?.type==='order')scope.change({...scope.graph,order:[...scope.graph.order,{source:scope.origin,target:scope.target}]});
    if(source?.type==='data'&&target?.type==='data')scope.change(bindInput(scope.graph,
      {source:{node:scope.origin,output:source.output},target:{node:scope.target,input:target.input}}));
    setArmed(null);setSelectedEdge(null);
  }
  function removeEdge(edge:CanvasEdge){
    if(readOnly||!edge.deletable)return;
    const group=edge.data?.group?groups[edge.data.group]:undefined;
    if(group?.readOnly)return;
    const active=group?.graph||graph;
    const source=nodeMap.get(edge.source)?.data.spec.id, target=nodeMap.get(edge.target)?.data.spec.id;
    const binding=edge.data?.binding;
    (group?.onChange||onChange)({...active,
      bindings:binding?active.bindings.filter(item=>bindingKey(item)!==bindingKey(binding)):active.bindings,
      order:binding?active.order:active.order.filter(item=>item.source!==source||item.target!==target)});
    setSelectedEdge(null);
  }
  function selectNode(id:string,configure=false){
    const node=nodeMap.get(id);
    if(!node||node.data.diff==='removed')return;
    if(onInspect&&!configure){
      if(node.data.parent)setReturnParent(node.data.parent);
      onInspect(node.data.spec.id,node.data.parent);
      return;
    }
    if(node.data.parent){
      setReturnParent(node.data.parent);
      onSelectStep?.(node.data.parent,node.data.spec.id);
    }else onSelect?.(id);
  }
  function parameters(id:string) {
    const data = nodeMap.get(id)?.data;
    if (!data || data.spec.kind || portOptions?.historical) return null;
    const group = data.parent ? groups[data.parent] : undefined;
    const owner = group && graph.nodes.find(node=>node.id===data.parent);
    const scope = group?.graph || graph;
    const locked = data.locked || data.diff === 'removed';
    const configure = () => {
      selectNode(id,true);
      requestAnimationFrame(()=>{
        const fields = document.querySelector<HTMLElement>('#workbench-panel-node [data-purpose-config="extraction-fields"]');
        fields?.scrollIntoView({block:'nearest'});
        fields?.focus({preventScroll:true});
      });
    };
    return <div className="operation-controls nodrag nopan nokey nowheel" onClick={event=>event.stopPropagation()}>
      <OperationParameters graph={scope} subflow={group?.graph} node={data.spec} readOnly={locked}
        parent={owner?.kind==='purpose'?owner:undefined} outerGraph={graph}
        onConfigure={configure} onPickFile={onPickFile && !group?.suggestionId ? ()=>onPickFile(data.spec.id,data.parent) : undefined}
        onChange={next=>{
          if (!locked) (group?.onChange || onChange)(replaceGraphNode(scope,next));
        }}/>
    </div>;
  }
  const edge=model.find(item=>item.id===selectedEdge&&item.data?.diff!=='removed');
  // Follow the consumer, never a pending branch or an unconfirmed delivery.
  // nodeMap also contains the individual steps of expanded groups.
  function displayEdge(item:CanvasEdge):CanvasEdge{
    const routed=routePreviewEdge(item,nodeMap,rects);
    const {data,source,target}=routed;
    const selected=item.id===edge?.id;
    if(running&&data&&!data.problem&&data.diff!=='removed'&&nodeMap.get(target)?.data.state==='RUNNING'&&
      (data.boundary==='start'||isCompletedNodeStatus(nodeMap.get(source)?.data.state??''))){
      return {...routed,selected,className:routed.className+' wire-active',data:{...data,flowing:true}};
    }
    return {...routed,selected};
  }
  // Branches share a short segment. Keep moving glyphs above it and prefer
  // the horizontal label when all wires are stationary.
  const layer=(item:CanvasEdge)=>item.data?.flowing?2:item.data?.boundary?1:item.data?.diff==='removed'?-Infinity:
    -Math.abs((rects.get(item.source)?.y??0)-(rects.get(item.target)?.y??0));
  const wires=model.map(displayEdge).sort((a,b)=>layer(a)-layer(b));
  const tails=new Set(liveNodes.filter(node=>!liveEdges.some(edge=>edge.source===node.id)).map(node=>node.id));
  return <div ref={element} className="purpose-graph" data-purpose-graph="" data-density={density}
    data-flowing={wires.some(item=>item.data?.flowing)||undefined}
    data-boundary-selection={boundaries?.selected??undefined} onKeyDown={event=>{
    if(event.key==='Escape'){setArmed(null);setSelectedEdge(null);return;}
    if(!edge||!['Backspace','Delete'].includes(event.key)||!(event.target instanceof Element))return;
    if(event.target.closest('input, textarea, select, [contenteditable]'))return;
    event.preventDefault();
    removeEdge(edge);
  }}>
    <GraphActions.Provider value={{parameters,deliverables,runFacts,onRunDetails,label:id=>{const item=nodeMap.get(id);return item?purposeNodeTitle(item.data.spec):'已移除节点';},
      nodeReadOnly:id=>nodeMap.get(id)?.data.locked??true,armed,
      canTarget:target=>canConnect(active,target),arm:source=>setArmed(current=>stable(current)===stable(source)?null:source),
      finish:target=>commit(armed,target),onInsert:readOnly||boundaries?.selected==='end'?undefined:onInsert,onDeliverable:readOnly?undefined:onDeliverable,tails}}>
      <ReactFlow<DisplayNode,CanvasEdge> nodes={scene} edges={wires}
        nodeTypes={nodeTypes} edgeTypes={edgeTypes} nodesDraggable={!readOnly} nodesConnectable={!readOnly}
        defaultViewport={layout?.viewport||undefined} fitViewOptions={fitOptions}
        minZoom={.12} maxZoom={1.8} connectionRadius={19} multiSelectionKeyCode={null} deleteKeyCode={null} elevateEdgesOnSelect={false}
        preventScrolling={false} selectNodesOnDrag={false}
        connectionLineStyle={{stroke:dragged?.type==='order'?ORDER_EDGE_COLOR:DATA_EDGE_COLOR,strokeDasharray:dragged?.type==='order'?'5 4':undefined,strokeWidth:2}}
        onConnectStart={(_,start)=>{setArmed(null);setDragged(start.nodeId?sourceFor(start.nodeId,start.handleId):null);}}
        isValidConnection={connection=>canConnect(...endpoints(connection))}
        onConnect={connection=>commit(...endpoints(connection))}
        onConnectEnd={(event,connection)=>{
          const from=connection.fromNode&&sourceFor(connection.fromNode.id,connection.fromHandle?.id);
          if(!connection.isValid&&from?.type==='data'&&boundaries?.assign){
            const point='changedTouches'in event?event.changedTouches[0]:event;
            const end=point&&document.elementFromPoint(point.clientX,point.clientY)?.closest('[data-boundary="end"]');
            const source=deliverySource(from,liveNodes);
            if(source&&end?.closest('[data-purpose-graph]')===element.current)boundaries.assign(source);
          }
          if(!connection.isValid&&from?.type==='order'){
            const point='changedTouches'in event?event.changedTouches[0]:event;
            const part=point&&document.elementFromPoint(point.clientX,point.clientY)?.closest<HTMLElement>('[data-purpose-graph-node]');
            if(part?.dataset.purposeGraphNode&&part.closest('[data-purpose-graph]')===element.current){
              commit(from,{type:'order',node:canvasNodeId(part.dataset.purposeGraphNode,part.dataset.purposeParent)});
            }
          }
          setDragged(null);
        }}
        onNodesChange={changes=>{
          const moved=changes.flatMap(change=>change.type==='position'&&change.dragging&&change.position?[[change.id,change.position] as const]:[]);
          if(moved.length)setDuringDrag(current=>({...current,...Object.fromEntries(moved)}));
          const measured=changes.flatMap(change=>change.type==='dimensions'&&change.dimensions&&nodeMap.has(change.id)
            ?[[change.id,change.dimensions] as const]:[]);
          if(measured.length)setSizes(current=>measured.some(([id,size])=>current[id]?.height!==size.height||current[id]?.width!==size.width)
            ?{...current,...Object.fromEntries(measured)}:current);
          const selection=changes.find(change=>change.type==='select'&&change.selected);
          if(selection?.type==='select'&&!nodeMap.get(selection.id)?.selected)selectNode(selection.id);
        }}
        onNodeDragStop={(_,node)=>{
          if(node.type!=='purposeGraphNode'||node.data.locked)return;
          const parent=node.data.parent;
          if(parent&&placement[parent]){
            const item=placement[parent];
            const next={...item.layout,positions:{...item.layout.positions,[node.data.spec.id]:{
              x:node.position.x-item.bounds.x,y:node.position.y-item.bounds.y,
            }}};
            const suggestionId=groups[parent].suggestionId;
            if(suggestionId)setSuggestionPositions(current=>({id:suggestionId,
              positions:{...(current?.id===suggestionId?current.positions:{}),[node.data.spec.id]:next.positions[node.data.spec.id]}}));
            else if(item.persist)onSubflowLayoutChange?.(parent,next);
          }else onPositionsChange?.({...layout?.positions,[node.id]:node.position});
          setDuringDrag(emptyPositions);
        }}
        onNodeClick={(_,node)=>{
          setSelectedEdge(null);
          if(node.type==='purposeBoundary')setArmed(null);
          if(node.type==='purposeGraphNode')selectNode(node.id);
        }}
        onPaneClick={()=>{setArmed(null);setSelectedEdge(null);boundaries?.open(null);(onInspect??onSelect)?.(null);}}
        onEdgesChange={changes=>{
          const selection=changes.find(change=>change.type==='select'&&change.selected);
          if(selection?.type==='select')setSelectedEdge(selection.id);
        }}
        onEdgeClick={(_,item)=>{if(!item.data?.boundary&&item.data?.diff!=='removed')setSelectedEdge(item.id);}}
        onMoveEnd={(_,position)=>{
          // Clicking a control can also end a zero-distance pan. Keep an untouched view adaptive.
          if (!fittingOnOpen.current && (savedViewport || stable(autoViewport.current)!==stable(position))) {
            onViewportChange?.(position);
          }
        }}
        ariaLabelConfig={{'node.a11yDescription.default':'按 Enter 选择步骤，按 Tab 浏览材料、结果和其他操作。',
          'controls.zoomIn.ariaLabel':'放大画布','controls.zoomOut.ariaLabel':'缩小画布','controls.fitView.ariaLabel':'适应画布'}}>
        <Background gap={18} size={1}/>
        <Controls showInteractive={false} aria-label="画布缩放"/>
      </ReactFlow>
    </GraphActions.Provider>
    {returnGroup&&<div className="purpose-canvas-navigation">
      <button className="button secondary purpose-return-anchor" type="button"
        onClick={()=>{reveal(returnGroup);(onInspect??onSelect)?.(returnGroup);}}>回到目标</button>
      {clippedStepToggle===returnGroup&&returnDetails&&<StepControls fixed id={returnGroup} title={groups[returnGroup].title}
        steps={returnDetails.steps} expanded onToggle={()=>{
          returnDetails.toggle();
          reveal(returnGroup);
          findStepToggle(returnGroup)?.focus({preventScroll:true});
        }} />}
    </div>}
    {!readOnly&&armed&&<div className="purpose-graph-notice" role="status">
      {armed.type==='data'?(boundaries?.assign&&deliverySource(armed,liveNodes)?'选择接收材料的步骤，或点「结束」交付此文件':'请选择接收此结果的材料项'):'请选择接下来要运行的步骤'}
      <button type="button" className="purpose-icon-button" aria-label="取消连线" onClick={()=>setArmed(null)}><X size={15}/></button>
    </div>}
    {!readOnly&&edge?.deletable&&<div className="purpose-graph-notice">
      <button type="button" className="button secondary" onClick={()=>removeEdge(edge)}><Trash2 size={14}/>
        {edge.data?.type==='order'?'移除此运行顺序':'断开此材料来源'}</button>
    </div>}
  </div>;
}

export default function PurposeGraphView(props:GraphViewProps){
  return <ReactFlowProvider><Canvas {...props}/></ReactFlowProvider>;
}
