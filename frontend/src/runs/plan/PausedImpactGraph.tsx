import {useId,useState} from 'react';
import type {PausedPlanPreview} from '../types';

type ImpactMark='retained'|'recalculate'|'pending'|'removed';
export type ImpactStep={
  id:string;label:string;changed:boolean;affected:boolean;
  location?:{nodeId:string;stepId?:string};
};
export type ImpactGroup={mark:ImpactMark;title:string;steps:ImpactStep[]};
type ImpactEdge=NonNullable<PausedPlanPreview['execution_edges']>[number];
type Position={x:number;y:number;column:number};
type Locate=(nodeId:string,stepId?:string)=>void;

const stateNames:Record<ImpactMark,string>={retained:'保留结果',recalculate:'重新计算',pending:'待首次执行',removed:'已移除'};
const edgeNames={data:'数据依赖',order:'执行顺序'};
const cardWidth=144,cardHeight=62,columnGap=28,rowGap=10,margin=6;

// Lay out the dependency DAG by depth, keeping sibling steps in authoring order.
// Long edges are routed above intermediate columns so cards cannot cover a dependency.
function graphLayout(ids:string[],edges:readonly ImpactEdge[]){
  if(!ids.length)return null;
  const successors=new Map(ids.map(id=>[id,new Set<string>()]));
  const predecessors=new Map(ids.map(id=>[id,new Set<string>()]));
  for(const {source,target} of edges){
    if(source===target||!successors.has(source)||!predecessors.has(target))return null;
    successors.get(source)!.add(target);
    predecessors.get(target)!.add(source);
  }
  const depths=new Map(ids.map(id=>[id,0]));
  const remaining=new Map(ids.map(id=>[id,predecessors.get(id)!.size]));
  const ready=ids.filter(id=>remaining.get(id)===0);
  for(const id of ready){
    for(const target of successors.get(id)!){
      depths.set(target,Math.max(depths.get(target)!,depths.get(id)!+1));
      const count=remaining.get(target)!-1;
      remaining.set(target,count);
      if(!count)ready.push(target);
    }
  }
  if(ready.length!==ids.length)return null;

  const columns=Array.from({length:Math.max(...depths.values())+1},()=>[] as string[]);
  for(const id of ids)columns[depths.get(id)!].push(id);
  const rowCount=Math.max(...columns.map(column=>column.length));
  const longEdges=edges.filter(({source,target})=>depths.get(target)!-depths.get(source)!>1);
  const top=margin+longEdges.length*9;
  const positions=new Map<string,Position>();
  for(const [column,steps] of columns.entries()){
    // Align consumers with their upstream steps where possible.
    if(column>0){
      const center=(id:string)=>{
        const parents=[...predecessors.get(id)!];
        return parents.reduce((sum,parent)=>sum+positions.get(parent)!.y,0)/parents.length;
      };
      steps.sort((a,b)=>center(a)-center(b));
    }
    for(const [row,id] of steps.entries())positions.set(id,{
      column,x:margin+column*(cardWidth+columnGap),
      y:top+(row+(rowCount-steps.length)/2)*(cardHeight+rowGap),
    });
  }
  let longLane=0;
  const paths=edges.map(edge=>{
    const from=positions.get(edge.source)!,to=positions.get(edge.target)!;
    const x1=from.x+cardWidth,y1=from.y+cardHeight/2,x2=to.x-3,y2=to.y+cardHeight/2;
    const mid=(x1+x2)/2;
    const lane=from.column+1<to.column?margin+longLane++*9:undefined;
    return {...edge,path:lane===undefined?`M ${x1} ${y1} C ${mid} ${y1} ${mid} ${y2} ${x2} ${y2}`
      :`M ${x1} ${y1} H ${x1+12} V ${lane} H ${x2-12} V ${y2} H ${x2}`};
  });
  return {positions,paths,width:columns.length*(cardWidth+columnGap)-columnGap+2*margin,
    height:top+rowCount*(cardHeight+rowGap)-rowGap+margin};
}

function Annotations({step}:{step:ImpactStep}){
  if(step.changed)return <span className="paused-plan-mark" data-plan-mark="changed">直接修改</span>;
  if(step.affected)return <span className="paused-plan-mark" data-plan-mark="affected">受修改影响</span>;
  return null;
}

function ImpactList({groups,onLocate}:{groups:ImpactGroup[];onLocate:Locate}){
  return <div className="paused-plan-impact-groups">
    {groups.map(({mark,title,steps})=>steps.length>0&&<section key={title} aria-label={title} data-plan-mark={mark}>
      <strong>{mark==='pending'?stateNames.pending:title} · {steps.length} 步</strong>
      <ul>{steps.map(step=><li key={step.id}>
        {step.location?<button type="button" className="impact-locate" aria-label={`在画布中定位 · ${step.label}`}
          onClick={()=>onLocate(step.location!.nodeId,step.location!.stepId)}>{step.label}</button>:step.label}
        <Annotations step={step}/>
      </li>)}</ul>
    </section>)}
  </div>;
}

function GraphCard({step,mark,dependencies,onLocate}:{step:ImpactStep;mark:ImpactMark;dependencies:string;onLocate:Locate}){
  const description=useId();
  const content=<>
    <span className="impact-graph-node-label">{step.label}</span>
    <span className="impact-graph-node-marks" id={description}>
      <span className="paused-plan-mark" data-plan-mark={mark}>{stateNames[mark]}</span><Annotations step={step}/>
      {dependencies&&<span className="impact-sr-only">前置步骤为 {dependencies}</span>}
    </span>
  </>;
  const props={className:'impact-graph-node',title:step.label,'data-plan-mark':mark,'data-direct-change':step.changed||undefined};
  return step.location?<button {...props} type="button" aria-label={`在画布中定位 · ${step.label}`}
    aria-describedby={description} onClick={()=>onLocate(step.location!.nodeId,step.location!.stepId)}>{content}</button>
    :<div {...props}>{content}</div>;
}

function DependencyDiagram({layout,groups,onLocate}:{layout:NonNullable<ReturnType<typeof graphLayout>>;groups:ImpactGroup[];onLocate:Locate}){
  const arrow=useId();
  const labels=new Map(groups.flatMap(group=>group.steps.map(step=>[step.id,step.label] as const)));
  return <div className="impact-graph-scroll" role="region" aria-label="新计划依赖图" tabIndex={0}>
    <div className="impact-graph-surface" style={{width:layout.width,height:layout.height}}>
      <svg className="impact-graph-edges" width={layout.width} height={layout.height} aria-hidden="true">
        <defs>{(['data','order'] as const).map(kind=><marker key={kind} id={`${arrow}-${kind}`} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="8" markerHeight="8" orient="auto" markerUnits="userSpaceOnUse">
          <path className="impact-graph-arrow" data-kind={kind} d="M 0 0 L 8 4 L 0 8 Z"/>
        </marker>)}</defs>
        {layout.paths.map(({source,target,kind,path},index)=><path key={index} d={path} markerEnd={`url(#${arrow}-${kind})`}
          data-source={source} data-target={target} data-kind={kind} className="impact-graph-edge"/>)}
      </svg>
      {groups.map(({mark,title,steps})=>steps.length>0&&<section key={title} className="impact-graph-region" aria-label={title}>
        <ul>{steps.map(step=>{
          const pos=layout.positions.get(step.id)!;
          const dependencies=layout.paths.filter(edge=>edge.target===step.id)
            .map(edge=>`${labels.get(edge.source)}（${edgeNames[edge.kind]}）`).join('、');
          return <li key={step.id} data-step={step.id} style={{left:pos.x,top:pos.y,width:cardWidth,height:cardHeight}}>
            <GraphCard step={step} mark={mark} dependencies={dependencies} onLocate={onLocate}/>
          </li>;
        })}</ul>
      </section>)}
    </div>
  </div>;
}

export default function PausedImpactGraph({groups,order,edges,onLocate}:{
  groups:ImpactGroup[];order:string[];edges?:readonly ImpactEdge[];onLocate:Locate;
}){
  const live=groups.filter(group=>group.mark!=='removed');
  const removed=groups.filter(group=>group.mark==='removed');
  const layout=edges&&graphLayout(order,edges);
  const [graphView,setGraphView]=useState(false);
  const graph=graphView?layout:null;
  return <div className="paused-impact-steps">
    <div className="paused-impact-view-heading">
      <strong>{graph?'新计划依赖图':'按状态查看步骤'}</strong>
      {graph&&<span className="impact-edge-legend">
        {(['data','order'] as const).filter(kind=>edges?.some(edge=>edge.kind===kind)).map(kind=><span key={kind} data-kind={kind}>{edgeNames[kind]}</span>)}
        {!edges?.length&&<small>步骤间无依赖连线</small>}
      </span>}
      {!layout&&<span className="impact-edge-legend">依赖连线暂不可用</span>}
      {layout&&<button type="button" className="button secondary" onClick={()=>setGraphView(open=>!open)}>
        {graph?'按状态查看':'查看依赖图'}
      </button>}
    </div>
    {graph?<>
      <DependencyDiagram layout={graph} groups={live} onLocate={onLocate}/>
      {removed.some(group=>group.steps.length>0)&&<div className="paused-impact-removed"><ImpactList groups={removed} onLocate={onLocate}/></div>}
    </>:<ImpactList groups={groups} onLocate={onLocate}/>}
  </div>;
}
