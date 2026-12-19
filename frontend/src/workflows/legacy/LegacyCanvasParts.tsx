import {createContext,useContext} from 'react';
import {BaseEdge,EdgeLabelRenderer,getSmoothStepPath,Handle,Position} from '@xyflow/react';
import type {EdgeProps,NodeProps} from '@xyflow/react';
import {AlertTriangle,Check,Circle,FileText,LoaderCircle,Plus,Target} from 'lucide-react';
import {isGoalNode} from './types';
import {isCompletedNodeStatus,STATUS} from '../../runs/types';
import {TOOL_ICONS,TOOLS} from '../tools';
import type {AuthoringScope} from './types';
import type {FlowEdge,FlowNode} from './authoring';

export const InsertionActions=createContext<{tails:Set<string>;open:(scope:AuthoringScope)=>void}|null>(null);

function TaskNode({data,selected,id}:NodeProps<FlowNode>) {
  const actions=useContext(InsertionActions);
  const node=data.spec;
  const goal=isGoalNode(node)?node:null;
  const tool=node.tool;
  const info=tool?TOOLS[tool]:null;
  const Icon=tool?TOOL_ICONS[tool]:Target;
  const state=data.state||'DRAFT';
  const input=node.inputs.target||node.inputs.path||node.inputs.source||node.inputs.pattern;
  const resource=typeof input==='string'?input:input?`来自 ${input.node} 的文件`:'请设置文件路径';
  const conversion=info?.fields.source&&info.fields.target&&['BROWSER','OFFICE'].includes(info.kind);
  const browserUrl=tool==='browser.browse'&&typeof node.inputs.url==='string'?node.inputs.url:null;
  const change=data.change;
  return <div className={`task-node ${selected?'selected':''} state-${state}${change?` preview-${change.kind}`:''}`} data-testid={`task-${id}`} data-node-id={id}>
    <Handle type="target" position={Position.Left}/>
    <div className="task-top">
      <span className={`task-icon ${tool?.split('.')[1]||'goal'}`}><Icon size={17}/></span>
      <strong>{info?.title||'目标节点'}</strong>
      {change&&<span className="node-preview-tag">{change.kind==='added'?'新增':change.kind==='removed'?'移除':'修改'}</span>}
    </div>
    {goal?<p className="task-goal-text" title={goal.goal}>{goal.goal||'填写目标'}</p>:<>
      {conversion&&<p className="node-conversion">{info.fields.source.label} → {info.fields.target.label}</p>}
      {browserUrl!==null&&<p className="node-conversion node-browser-url" title={browserUrl}>{browserUrl||'填写公开 HTTPS 地址'}</p>}
      <div className="task-resource" title={resource}><FileText size={13}/><span>{resource.split(/[\\/]/).filter(Boolean).at(-1)||resource}</span></div>
    </>}
    {change?.kind==='changed'&&<dl className="node-preview-fields nodrag nopan nowheel">
      {change.fields.map(field=><div key={field.label}>
        <dt>{field.label}</dt><dd><del title={field.before}>{field.before}</del><ins title={field.after}>{field.after}</ins></dd>
      </div>)}
    </dl>}
    {data.failure&&<div className="node-failure" title={data.failure.next_step}><AlertTriangle size={12}/><span>{data.failure.title}</span></div>}
    <div className="task-bottom"><span className={`node-status ${state.toLowerCase()}`}>{isCompletedNodeStatus(state)?<Check size={11}/>:state==='RUNNING'?<LoaderCircle size={11} className="spin"/>:<Circle size={7}/>} {STATUS[state]||state}</span></div>
    <Handle type="source" position={Position.Right}/>
    {actions?.tails.has(id)&&<button className="canvas-plus tail-plus nodrag nopan" type="button" aria-label={`续接节点 ${id}`} title="续接节点"
      onClick={event=>{event.stopPropagation();actions.open({kind:'append',source:id});}}><Plus size={15}/></button>}
  </div>;
}

function AuthoringEdge({id,source,target,sourceX,sourceY,targetX,targetY,sourcePosition,targetPosition,markerEnd,style,data}:EdgeProps<FlowEdge>) {
  const actions=useContext(InsertionActions);
  const [path,x,y]=getSmoothStepPath({sourceX,sourceY,targetX,targetY,sourcePosition,targetPosition});
  const change=data?.change;
  const problem=data?.problem;
  return <>
    <BaseEdge id={id} path={path} markerEnd={markerEnd} style={change||problem?{
      ...style,stroke:problem?'var(--danger)':change==='added'?'var(--change-added)':'var(--change-removed)',strokeDasharray:'5 4',strokeWidth:2.2,
    }:style}/>
    {(actions||change||problem)&&<EdgeLabelRenderer>
      <div className="authoring-edge-label" style={{left:x,top:y}}>
        {change?<span className={`edge-change edge-change-${change}`}>{change==='added'?'新增连线':'移除连线'}</span>:
          actions&&<button className="canvas-plus nodrag nopan" type="button" aria-label={`在 ${source} 和 ${target} 之间插入节点`} title="插入节点"
            onClick={event=>{event.stopPropagation();actions.open({kind:'edge',source,target});}}><Plus size={15}/></button>}
        {problem&&<span className="edge-change edge-change-removed edge-problem nodrag nopan" title={problem} aria-label={problem}>
          <AlertTriangle size={12} aria-hidden="true"/>输出不匹配
        </span>}
      </div>
    </EdgeLabelRenderer>}
  </>;
}

export const nodeTypes={task:TaskNode};
export const edgeTypes={authoring:AuthoringEdge};
