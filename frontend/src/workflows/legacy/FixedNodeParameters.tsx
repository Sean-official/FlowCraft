import {useState} from 'react';
import {GitBranch,PackageCheck} from 'lucide-react';
import {CONTENT_TYPES} from '../content';
import {TOOLS} from '../tools';
import type {InputValue,ToolNodeSpec,V3WorkflowSpec} from './types';
import {downstreamOf,referenceProblem} from './authoring';
import {outputContent,outputsFor} from './outputs';

export default function FixedNodeParameters({current,workflow,locked,invalidField,onChange,onBlur,onDeliver}:{
  current:ToolNodeSpec;workflow:V3WorkflowSpec;locked:boolean;invalidField?:string;
  onChange:(key:string,value:InputValue,text?:boolean)=>void;onBlur:()=>void;onDeliver?:()=>void;
}) {
  const fields=Object.entries(TOOLS[current.tool].fields);
  const descendants=downstreamOf(current.id,workflow.edges);
  const candidates=workflow.nodes.filter(node=>node.id!==current.id&&!descendants.has(node.id));
  const [verificationOpen,setVerificationOpen]=useState(()=>fields.some(([key,field])=>field.type==='sha256'&&!current.inputs[key]));

  function renderField([key,field]:typeof fields[number]) {
    const value=current.inputs[key]??'';
    if(field.type==='url')return <div className="parameter" key={key}><label htmlFor={`field-${key}`}>{field.label}</label>
      <input id={`field-${key}`} type="url" spellCheck={false} disabled={locked} maxLength={2048} aria-invalid={invalidField===key||undefined}
        value={typeof value==='string'?value:''} placeholder={field.placeholder} onBlur={onBlur} onChange={event=>onChange(key,event.target.value,true)}/>
    </div>;
    const isRef=typeof value!=='string';
    const output=field.type==='sha256'?'sha256':'path';
    const options=candidates.flatMap(node=>outputsFor(node,output)).filter(ref=>!referenceProblem(workflow,current,key,ref));
    const problem=isRef?referenceProblem(workflow,current,key,value):'';
    if(isRef&&!options.some(ref=>ref.node===value.node&&ref.output===value.output))options.push(value);
    const allowReference=key!=='target'&&(field.type==='path'||field.type==='sha256')&&options.length>0;
    return <div className="parameter" key={key}><label htmlFor={`field-${key}`}>{field.label}</label>
      {allowReference&&<select aria-label={`${field.label}来源`} value={isRef?'reference':'literal'} disabled={locked} onBlur={onBlur}
        onChange={event=>onChange(key,event.target.value==='literal'?'':options[options.length-1])}>
        <option value="literal">直接填写</option><option value="reference">引用节点输出</option>
      </select>}
      {isRef?<select id={`field-${key}`} disabled={locked} value={`${value.node}.${value.output}`} aria-invalid={!!problem||undefined} onBlur={onBlur}
        onChange={event=>{const ref=options.find(ref=>`${ref.node}.${ref.output}`===event.target.value);if(ref)onChange(key,ref);}}>
        {options.map(ref=>{
          const node=workflow.nodes.find(item=>item.id===ref.node);
          const kind=node&&outputContent(node,ref.output);
          return <option key={`${ref.node}.${ref.output}`} value={`${ref.node}.${ref.output}`}>{ref.node} → {ref.output}{kind?` · ${CONTENT_TYPES[kind]}`:''}</option>;
        })}
      </select>:<input id={`field-${key}`} disabled={locked} maxLength={field.type==='sha256'?64:512} aria-invalid={invalidField===key||undefined}
        value={value} placeholder={field.placeholder} onBlur={onBlur} onChange={event=>onChange(key,event.target.value,true)}/>}
      {isRef&&!workflow.edges.some(edge=>edge.target===current.id)&&<small className="field-help"><GitBranch size={12}/>请在画布上连接上游节点</small>}
      {problem&&<small className="goal-name-error" role="alert">{problem}</small>}
    </div>;
  }
  return <>
    {fields.filter(([,field])=>field.type!=='sha256').map(renderField)}
    <details className="node-verification" open={verificationOpen} onToggle={event=>setVerificationOpen(event.currentTarget.open)}>
      <summary>核验与输出字段</summary>
      {fields.filter(([,field])=>field.type==='sha256').map(renderField)}
      <div className="output-info"><span>输出</span><code>path <i>文件路径</i></code><code>sha256 <i>内容指纹</i></code><code>size <i>文件大小</i></code></div>
      {onDeliver&&<button type="button" className="button secondary node-deliverable-action" onClick={onDeliver}><PackageCheck size={14}/>将文件作为交付物</button>}
    </details>
  </>;
}
