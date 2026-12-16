import {useId,useState} from 'react';
import type {RefObject} from 'react';
import {PackageCheck,Plus,Trash2} from 'lucide-react';
import {CONTENT_TYPES} from '../content';
import {invalidControl,invalidSection,ValidationFieldMessage} from '../ValidationField';
import type {ValidationFieldProblem} from '../ValidationField';
import {isGoalNode,workflowNodeTitle} from '../legacy/types';
import type {EditorWorkflow} from './types';
import type {OutputRef,WorkflowDeliverable} from '../types';
import {outputsFor} from '../legacy/outputs';
import {PURPOSE_PORT_LABELS, purposeNodeLabel, purposeNodeTitle} from '../purpose/nodeLabels';
import {getExecutionEdges} from '../purpose/graph';
import {isFilePortKind, purposeOutputs} from '../purpose/operationCatalog';
import type {PurposeCapability} from '../purpose/types';

const toolFields={path:'文件',sha256:'内容指纹',size:'文件大小'};
const refKey=(ref:OutputRef)=>`${ref.node}.${ref.output}`;

function availableOutputs(workflow:EditorWorkflow,capabilities?:readonly PurposeCapability[]){
  if(workflow.schema_version!==3){
    const order=getExecutionEdges(workflow);
    const historical=workflow.schema_version===4;
    return workflow.nodes.map(node=>({
      key:node.id,title:purposeNodeLabel(workflow,node),
      terminal:!order.some(edge=>edge.source===node.id),
      outputs:purposeOutputs(node,{historical,capabilities})
        .filter(port=>historical?!port.name.includes('.'):isFilePortKind(port.kind)).map(port=>({
        ref:{node:node.id,output:port.name},label:port.label.includes(PURPOSE_PORT_LABELS[port.kind])
          ?port.label:`${port.label} · ${PURPOSE_PORT_LABELS[port.kind]}`,
        name:node.kind===undefined&&port.name==='path'&&typeof node.inputs.target==='string'
          ?node.inputs.target.split(/[\\/]/).at(-1)||port.label
          :historical&&port.name==='path'?purposeNodeTitle(node):port.label,recommended:isFilePortKind(port.kind),
      })),
    }));
  }
  return workflow.nodes.map((node,index)=>({
    key:node.id,
    title:`第 ${index+1} 步 · ${workflowNodeTitle(node).slice(0,60)}`,
    terminal:!workflow.edges.some(edge=>edge.source===node.id),
    outputs:outputsFor(node).filter(ref=>!ref.output.includes('.')).map((ref,outputIndex)=>{
      if(isGoalNode(node)){
        const output=node.outputs[ref.output];
        const filename=output.publish_path?.split(/[\\/]/).at(-1);
        const result=filename||`${CONTENT_TYPES[output.kind]}结果 ${outputIndex+1}`;
        return {ref,label:result,name:result,recommended:true};
      }
      const label=toolFields[ref.output as keyof typeof toolFields];
      const path=node.inputs.target||node.inputs.path;
      const filename=ref.output==='path'&&typeof path==='string'?path.split(/[\\/]/).at(-1):undefined;
      const title=workflowNodeTitle(node);
      return {ref,label:filename||label||'步骤结果',name:filename||(ref.output==='path'?title:`${title} ${label||'结果'}`),recommended:ref.output==='path'};
    }),
  }));
}

export function appendDeliverables(workflow:EditorWorkflow,current:WorkflowDeliverable[],sources:OutputRef[],capabilities?:readonly PurposeCapability[]){
  const outputs=availableOutputs(workflow,capabilities).flatMap(group=>group.outputs);
  const taken=new Set(current.map(item=>item.name));
  const next=[...current];
  for(const source of sources){
    const option=outputs.find(item=>refKey(item.ref)===refKey(source));
    if(!option)continue;
    const base=Array.from(option.name.trim()||'交付物').slice(0,120);
    let name=base.join('');
    for(let index=2;taken.has(name);index++){
      const suffix=` (${index})`;
      name=base.slice(0,120-suffix.length).join('')+suffix;
    }
    taken.add(name);
    next.push({name,source});
  }
  return next;
}

function DeliverableName({name,taken,locked,problem,onRename}:{name:string;taken:Set<string>;locked:boolean;
  problem?:string;onRename:(name:string)=>void}){
  const problemId=useId();
  const [value,setValue]=useState(name),[invalid,setInvalid]=useState(false);
  return <div><label>
    <span>名称</span>
    <input value={value} aria-label={`交付物名称 ${name}`} {...invalidControl(problem,problemId,invalid)}
      aria-describedby={problem||invalid?problemId:undefined} maxLength={120} disabled={locked}
      onChange={event=>{setValue(event.target.value);setInvalid(false);}} onKeyDown={event=>{
        if(event.key==='Enter'&&!event.nativeEvent.isComposing){event.preventDefault();event.currentTarget.blur();}
      }} onBlur={()=>{
        const next=value.trim();
        if(!next||next!==name&&taken.has(next)){setInvalid(true);setValue(name);return;}
        if(next!==name)onRename(next);
        else setValue(name);
      }}/>
  </label>
    {invalid&&!problem?<small id={problemId} className="goal-name-error" role="alert">请输入不同的交付物名称。</small>:
      <ValidationFieldMessage id={problemId} message={problem}/>}
  </div>;
}

export default function WorkflowDeliverables({workflow,locked,view,source,capabilities,problem,onSourceChange,onChange}:{
  workflow:EditorWorkflow;locked:boolean;view:RefObject<HTMLButtonElement|null>;source:OutputRef|null;
  capabilities?:readonly PurposeCapability[];
  problem?:ValidationFieldProblem;
  onSourceChange:(source:OutputRef|null)=>void;
  onChange:(update:(current:WorkflowDeliverable[])=>WorkflowDeliverable[])=>void;
}){
  const problemId=useId();
  const items=workflow.deliverables||[];
  const [scope,problemIndex,locationField]=problem?.location||[];
  const rowProblem=scope==='deliverables'&&typeof problemIndex==='number';
  const nameProblem=(locationField??problem?.field)==='name';
  const sectionProblem=rowProblem?undefined:problem?.message;
  const names=new Set(items.map(item=>item.name));
  const uniqueNames=names.size===items.length;
  const selected=new Set(items.map(item=>refKey(item.source)));
  const groups=availableOutputs(workflow,capabilities).filter(group=>group.outputs.length);
  const outputs=groups.flatMap(group=>group.outputs);
  const suggestions=groups.filter(group=>group.terminal).flatMap(group=>group.outputs)
    .filter(option=>option.recommended&&!selected.has(refKey(option.ref)));
  const preferred=suggestions[0]||outputs.find(option=>!selected.has(refKey(option.ref)))||outputs[0];
  const choice=source&&outputs.find(option=>refKey(option.ref)===refKey(source));
  const creating=!!source&&!locked;
  const closePicker=()=>{
    onSourceChange(null);
    view.current?.focus();
  };
  const options=groups.map(group=><optgroup label={group.title} key={group.key}>
    {group.outputs.map(option=><option key={refKey(option.ref)} value={refKey(option.ref)}>{group.title} · {option.label}</option>)}
  </optgroup>);
  return <section className="workflow-deliverables" aria-label="交付物" {...invalidSection(sectionProblem,problemId)}>
    <div className="workflow-deliverable-toolbar">
      <div className="workflow-deliverable-bar">
        <h3><PackageCheck size={15} aria-hidden="true"/>交付结果{items.length>0&&<span>{items.length}</span>}</h3>
        {!locked&&<div className="workflow-deliverable-actions">
          <button ref={view} type="button" className="button secondary" disabled={locked||!preferred} aria-expanded={creating}
            onClick={()=>creating?closePicker():onSourceChange(preferred.ref)}><Plus size={14} aria-hidden="true"/>选择结果</button>
          {suggestions.length>0&&<button type="button" className="button secondary" onClick={()=>{
            onChange(current=>appendDeliverables(workflow,current,suggestions.map(option=>option.ref),capabilities));
            onSourceChange(null);
          }}>添加各分支的最终文件</button>}
        </div>}
      </div>
      {locked?<p className="settings-advice">{items.length?'本次计划交付以下结果。':'本次计划未指定交付结果。'}</p>:
        <p className="settings-advice">{workflow.schema_version===5?'把文件输出拖到「结束」，或从这里选择。':''}移除条目不会删除文件。</p>}
      <ValidationFieldMessage id={problemId} message={sectionProblem}/>
      {creating&&<form className="workflow-deliverable-picker" onSubmit={event=>{
        event.preventDefault();
        if(choice){onChange(current=>appendDeliverables(workflow,current,[choice.ref],capabilities));closePicker();}
      }} onKeyDown={event=>{
        if(event.key==='Escape'){event.preventDefault();closePicker();}
      }}>
        <label><span>选择要交付的节点输出</span>
          <select autoFocus value={choice?refKey(choice.ref):''} onChange={event=>{
            onSourceChange(outputs.find(option=>refKey(option.ref)===event.target.value)?.ref||null);
          }}>
            {!choice&&<option value="" disabled>请重新选择来源</option>}
            {options}
          </select>
        </label>
        <div className="workflow-deliverable-actions">
          <button type="submit" className="button primary" disabled={!choice}>添加到交付结果</button>
          <button type="button" className="button secondary" onClick={closePicker}>取消</button>
        </div>
      </form>}
    </div>
    {(items.length>0||(!locked&&!preferred))&&<div className="workflow-deliverable-list">
      {items.map((item,index)=>{
        const message=rowProblem&&problemIndex===index?problem?.message:undefined;
        const sourceProblem=nameProblem?undefined:message;
        const unavailable=!outputs.some(option=>refKey(option.ref)===refKey(item.source));
        return <div className="parameter workflow-deliverable" key={uniqueNames?item.name:`${item.name}:${index}`}>
          <div className="workflow-deliverable-heading">
            <DeliverableName name={item.name} taken={names} locked={locked} problem={nameProblem?message:undefined}
              onRename={name=>onChange(current=>current.map((entry,position)=>position===index?{...entry,name}:entry))}/>
            {!locked&&<button type="button" className="icon-button" aria-label={`移除交付物 ${item.name}`}
              onClick={()=>onChange(current=>current.filter((_,position)=>position!==index))}><Trash2 size={15}/></button>}
          </div>
          <label><span>来自哪一步</span>
            <select value={refKey(item.source)} aria-label={`交付物来源 ${item.name}`} disabled={locked}
              {...invalidControl(sourceProblem,problemId)} onChange={event=>{
                const choice=outputs.find(option=>refKey(option.ref)===event.target.value);
                if(choice)onChange(current=>current.map((entry,position)=>position===index?{...entry,source:choice.ref}:entry));
              }}>
              {unavailable&&<option value={refKey(item.source)} disabled>原来源已不可用，请重新选择</option>}
              {options}
            </select>
          </label>
          <ValidationFieldMessage id={problemId} message={sourceProblem}/>
        </div>;
      })}
      {!preferred&&<p>添加一个能产生文件的节点后，就可以选择结果了。</p>}
    </div>}
  </section>;
}
