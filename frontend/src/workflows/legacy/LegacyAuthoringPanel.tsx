import {useEffect,useId,useRef,useState} from 'react';
import {Check,LoaderCircle,Sparkles,X} from 'lucide-react';
import FailurePanel from '../../shared/FailurePanel';
import {stable} from '../../shared/stable';
import type {AuthoringScope,V3WorkflowSpec} from './types';
import type {Failure} from '../../shared/failures';
import {scopeLabel} from './authoring';
import type {Suggestion} from './authoring';

export default function LegacyAuthoringPanel({scope,workflow,configured,busy,suggestion,stale,failure,onSubmit,onApply,onDismiss}:{
  scope:AuthoringScope;workflow:V3WorkflowSpec;configured:boolean;busy:boolean;suggestion:Suggestion|null;stale:boolean;failure:Failure|null;
  onSubmit:(instruction:string)=>void;onApply:()=>void;onDismiss:()=>void;
}) {
  const id=useId();
  const field=useRef<HTMLTextAreaElement>(null);
  const [instruction,setInstruction]=useState('');
  useEffect(()=>{field.current?.focus();},[]);
  const deliveryChanged=suggestion&&stable(suggestion.base.deliverables||[])!==stable(suggestion.spec.deliverables||[]);
  return <section className="authoring-panel" aria-labelledby={id+'-heading'} onKeyDown={event=>{
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();onDismiss();}
  }}>
    <header>
      <h2 id={id+'-heading'}><Sparkles size={15}/>{suggestion?'建议预览':workflow.nodes.length?'编辑建议':'用 AI 生成'}</h2>
      <span className="authoring-scope" aria-label="AI 作用范围" title={scopeLabel(scope,workflow)}>{scopeLabel(scope,workflow)}</span>
      {!suggestion&&<button className="icon-button" type="button" aria-label="关闭 AI 编辑" onClick={onDismiss}><X size={17}/></button>}
    </header>
    {suggestion&&!stale?<>
      {deliveryChanged&&<section className="authoring-deliverables" aria-label="交付物变更">
        <h3>建议交付物</h3>
        {suggestion.spec.deliverables?.length?<ul>{suggestion.spec.deliverables.map(item=><li key={item.name}>
          {item.name} <code>{item.source.node} → {item.source.output}</code>
        </li>)}</ul>:<p>移除当前全部交付声明。</p>}
      </section>}
      <div className="authoring-review">
        <span role="status">{suggestion.base.name!==suggestion.spec.name?`工作流名称由「${suggestion.base.name}」改为「${suggestion.spec.name}」`:'画布已标出节点、字段和连线变化。'}</span>
        <button className="button secondary" type="button" onClick={onDismiss}>放弃建议</button>
        <button className="button primary" type="button" disabled={busy} onClick={onApply}>{busy?<LoaderCircle size={15} className="spin"/>:<Check size={15}/>}采用建议</button>
      </div>
    </>:<form onSubmit={event=>{
      event.preventDefault();
      if(configured&&!busy&&instruction.trim().length>=2)onSubmit(instruction.trim());
    }}>
      {stale&&<p role="status">建议生成后，工作流已发生变化。请重新生成建议。</p>}
      <label className="authoring-instruction" htmlFor={id+'-instruction'}>AI 编辑指令</label>
      <textarea ref={field} id={id+'-instruction'} value={instruction} maxLength={2000} readOnly={busy}
        placeholder={!workflow.nodes.length?'描述要完成的工作':scope.kind==='append'?'描述下一步及需要交付的结果':'描述希望修改的内容'}
        onChange={event=>setInstruction(event.target.value)} onKeyDown={event=>{
          if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)&&!event.nativeEvent.isComposing){
            event.preventDefault();event.currentTarget.form?.requestSubmit();
          }
        }}/>
      <div className="authoring-review">
        <span>{configured?'AI 建议需审阅后采用。':'尚未配置规划模型，可继续手工编辑。'}</span>
        {suggestion&&<button className="button secondary" type="button" onClick={onDismiss}>放弃建议</button>}
        <button className="button primary" disabled={!configured||busy||instruction.trim().length<2}>
          {busy?<LoaderCircle size={15} className="spin"/>:<Sparkles size={15}/>}
          {busy?'正在生成…':stale?'重新生成':workflow.nodes.length?'生成建议':'生成初稿'}
        </button>
      </div>
    </form>}
    {failure&&<FailurePanel failure={failure} alert/>}
  </section>;
}
