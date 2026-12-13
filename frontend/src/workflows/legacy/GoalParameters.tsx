import {useId,useState} from 'react';
import {PackageCheck,Plus,Trash2} from 'lucide-react';
import type {ContentKind} from '../content';
import type {GoalNodeSpec,GoalOutputSpec,InputValue,V3WorkflowSpec} from './types';
import type {OutputRef} from '../types';
import type {RunSummary} from '../../runs/types';
import {downstreamOf} from './authoring';
import {outputsFor} from './outputs';
import {nextName} from '../names';
import GoalInputBinding from './GoalInputBinding';
import GoalOutputSettings from './GoalOutputSettings';
import {ContentOptions} from '../ContentOptions';

type RenameOutput = {from:string;to:string};

function FieldName({name,taken,locked,onRename}:{name:string;taken:string[];locked:boolean;onRename:(name:string)=>void}) {
  const [value,setValue]=useState(name);
  const [invalid,setInvalid]=useState(false);
  return <div className="goal-field-name">
    <input aria-label={`${name} 的名称`} value={value} maxLength={48} disabled={locked} aria-invalid={invalid}
      onChange={event=>{setInvalid(false);setValue(event.target.value);}}
      onKeyDown={event=>{if(event.key==='Enter'&&!event.nativeEvent.isComposing){event.preventDefault();event.currentTarget.blur();}}}
      onBlur={()=>{
        const next=value.trim();
        if(next===name){setValue(name);return;}
        if(!/^[A-Za-z][A-Za-z0-9_]{0,47}$/.test(next)||taken.includes(next)){setInvalid(true);return;}
        onRename(next);
      }}/>
    {invalid&&<small className="goal-name-error">使用不同的名称，以英文字母开头，可包含数字和下划线。</small>}
  </div>;
}

function renameEntry<T>(record:Record<string,T>,old:string,next:string) {
  return Object.fromEntries(Object.entries(record).map(([key,value])=>[key===old?next:key,value]));
}

function setInputTypes(goal:GoalNodeSpec,inputTypes:Record<string,ContentKind>){
  const {input_types:_,...base}=goal;
  return Object.keys(inputTypes).length?{...base,input_types:inputTypes}:base;
}

export default function GoalParameters({goal,workflow,locked,columnsFor,history,onChange,onBlur,onDeliver}:{
  goal:GoalNodeSpec;workflow:V3WorkflowSpec;locked:boolean;onChange:(goal:GoalNodeSpec,rename?:RenameOutput,textField?:string)=>void;onBlur:()=>void;
  columnsFor:(ref:OutputRef)=>string[];history:RunSummary[];
  onDeliver?:(output:string)=>void;
}) {
  const id=useId();
  const descendants=downstreamOf(goal.id,workflow.edges);
  const options=workflow.nodes.filter(node=>node.id!==goal.id&&!descendants.has(node.id)).flatMap(node=>outputsFor(node));
  const inputNames=Object.keys(goal.inputs),outputNames=Object.keys(goal.outputs);
  const changeInput=(name:string,value:InputValue,text=false)=>
    onChange({...goal,inputs:{...goal.inputs,[name]:value}},undefined,text?`input:${name}`:undefined);
  const changeOutput=(name:string,value:GoalOutputSpec)=>onChange({...goal,outputs:{...goal.outputs,[name]:value}});
  return <div className="goal-parameters">
    <div className="parameter">
      <label htmlFor={id+'-goal'}>目标</label>
      <textarea id={id+'-goal'} value={goal.goal} maxLength={4000} onBlur={onBlur} disabled={locked}
        placeholder="描述要完成的工作" onChange={event=>onChange({...goal,goal:event.target.value},undefined,'goal')}/>
    </div>
    <div className="parameter">
      <label htmlFor={id+'-completion'}>完成条件</label>
      <textarea id={id+'-completion'} value={goal.completion} maxLength={4000} onBlur={onBlur} disabled={locked}
        placeholder="可以怎样核对结果？" onChange={event=>onChange({...goal,completion:event.target.value},undefined,'completion')}/>
    </div>
    <fieldset className="goal-fields">
      <legend>输入</legend>
      {Object.entries(goal.inputs).map(([name,value])=><div key={name} className="parameter goal-field">
          <div className="goal-field-row">
            <FieldName name={name} taken={inputNames} locked={locked} onRename={next=>onChange(setInputTypes(
              {...goal,inputs:renameEntry(goal.inputs,name,next)},renameEntry(goal.input_types||{},name,next)))}/>
            <button className="icon-button" aria-label={`删除输入 ${name}`} disabled={locked} onClick={()=>{
              const inputs={...goal.inputs},types={...goal.input_types};delete inputs[name];delete types[name];
              onChange(setInputTypes({...goal,inputs},types));
            }}><Trash2 size={14}/></button>
          </div>
          <select aria-label={`输入 ${name} 的类型`} value={goal.input_types?.[name]||''} disabled={locked} onBlur={onBlur}
            onChange={event=>{
              const kind=event.target.value as ContentKind|'',types={...goal.input_types};
              if(kind)types[name]=kind;
              else delete types[name];
              onChange(setInputTypes(goal,types));
            }}><option value="">不限输入类型</option><ContentOptions/></select>
          <GoalInputBinding name={name} value={value} goal={goal} workflow={workflow} options={options}
            columnsFor={columnsFor} history={history} locked={locked} onChange={(input,text)=>changeInput(name,input,text)} onBlur={onBlur}/>
        </div>)}
      <button className="button secondary" disabled={locked||inputNames.length>=16} onClick={()=>changeInput(nextName('input',inputNames),'')}><Plus size={14}/>添加输入</button>
    </fieldset>
    <fieldset className="goal-fields">
      <legend>输出</legend>
      {Object.entries(goal.outputs).map(([name,value])=><div key={name} className="parameter goal-field">
        <div className="goal-field-row">
          <FieldName name={name} taken={outputNames} locked={locked}
            onRename={next=>onChange({...goal,outputs:renameEntry(goal.outputs,name,next)},{from:name,to:next})}/>
          <div className="goal-output-actions">
            {onDeliver&&<button className="icon-button" type="button" title="作为交付物" aria-label={`将输出 ${name} 作为交付物`}
              onClick={()=>onDeliver(name)}><PackageCheck size={15}/></button>}
            <button className="icon-button" aria-label={`删除输出 ${name}`} disabled={locked} onClick={()=>{
              const outputs={...goal.outputs};delete outputs[name];onChange({...goal,outputs});
            }}><Trash2 size={14}/></button>
          </div>
        </div>
        <GoalOutputSettings name={name} value={value} locked={locked} onChange={output=>changeOutput(name,output)} onBlur={onBlur}/>
      </div>)}
      <button className="button secondary" disabled={locked||outputNames.length>=16} onClick={()=>changeOutput(nextName('output',outputNames),{kind:'text'})}><Plus size={14}/>添加输出</button>
    </fieldset>
  </div>;
}
