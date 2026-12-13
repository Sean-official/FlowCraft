import {useEffect,useState} from 'react';
import {formats} from '../content';
import {ContentOptions} from '../ContentOptions';
import type {ContentKind} from '../content';
import type {GoalOutputSpec} from './types';

function PublishPath({name,path,locked,onCommit}:{name:string;path:string;locked:boolean;onCommit:(value:string)=>void}){
  const [value,setValue]=useState(path),[invalid,setInvalid]=useState(false);
  useEffect(()=>{setValue(path);setInvalid(false);},[path]);
  return <>
    <input aria-label={'输出 '+name+' 的发布路径'} aria-invalid={invalid||undefined} disabled={locked} value={value}
      maxLength={4096} placeholder="项目内的文件相对路径" onChange={event=>{setValue(event.target.value);setInvalid(false);}}
      onKeyDown={event=>{if(event.key==='Enter'&&!event.nativeEvent.isComposing){event.preventDefault();event.currentTarget.blur();}}}
      onBlur={()=>{
        const normalized=value.replaceAll('\\','/');
        const badPart=normalized&&normalized.split('/').some(part=>!part||part.startsWith('.')||part.endsWith('.')||
          /[<>:"|?*\x00-\x1f\x7f]/.test(part)||/^(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)/i.test(part)||part!==part.trimEnd());
        if(badPart){setInvalid(true);setValue(path);return;}
        setValue(normalized);onCommit(normalized);
      }}/>
    {invalid&&<small className="goal-name-error" role="alert">填写项目内的文件相对路径，末尾需要文件名。</small>}
  </>;
}

export default function GoalOutputSettings({name,value,locked,onChange,onBlur}:{
  name:string;value:GoalOutputSpec;locked:boolean;onChange:(value:GoalOutputSpec)=>void;onBlur:()=>void;
}){
  const [publishing,setPublishing]=useState(!!value.publish_path);
  useEffect(()=>{setPublishing(!!value.publish_path);},[value.publish_path]);
  function setFormat(format:string){
    const {format:previous,...rest}=value;
    if((previous||'')!==format)onChange(format?{...rest,format}:rest);
  }
  function setPath(path:string){
    const {publish_path:previous,...rest}=value;
    if((previous||'')!==path)onChange(path?{...rest,publish_path:path}:rest);
  }
  return <>
    <select aria-label={`输出 ${name} 的类型`} value={value.kind} disabled={locked} onBlur={onBlur} onChange={event=>{
      const kind=event.target.value as ContentKind;
      const {format,...rest}=value;
      const compatible=format&&formats[kind].includes(format);
      onChange(compatible?{...rest,kind,format}:{...rest,kind});
    }}><ContentOptions/></select>
    <details className="goal-output-format">
      <summary>{value.format?`格式 ${value.format.toUpperCase()}`:'指定格式'}</summary>
      <select aria-label={`输出 ${name} 的格式`} value={value.format||''} disabled={locked} onBlur={onBlur}
        onChange={event=>setFormat(event.target.value)}>
        <option value="">按执行结果确定</option>
        {formats[value.kind].map(format=><option value={format} key={format}>{format.toUpperCase()}</option>)}
      </select>
    </details>
    <label className="goal-output-publish">
      <input type="checkbox" aria-label={`同时保存输出 ${name} 到工作空间`} disabled={locked} checked={publishing} onChange={event=>{
        setPublishing(event.target.checked);
        if(!event.target.checked)setPath('');
      }}/>
      同时保存到工作空间
    </label>
    {publishing&&<PublishPath name={name} path={value.publish_path||''} locked={locked} onCommit={setPath}/>}
  </>;
}
