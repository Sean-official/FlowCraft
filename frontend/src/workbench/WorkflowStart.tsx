import type {ReactNode,RefObject} from 'react';
import {ArrowUpRight,FolderOpen,LoaderCircle,SquarePlus,Sparkles} from 'lucide-react';
import WorkflowIllustration from './WorkflowIllustration';
import './workflow-journey.css';

type Props={
  title?:string;ready:boolean;configured:boolean;provider?:string;
  disabled:boolean;pending:boolean;retry:boolean;
  instruction:string;limit:number;canSubmit:boolean;feedback?:ReactNode;
  addButton:RefObject<HTMLButtonElement|null>;
  onChange:(value:string)=>void;onSubmit:()=>void;onAdd:()=>void;onFiles:()=>void;
};

export default function WorkflowStart({title,ready,configured,provider,disabled,pending,retry,instruction,limit,
  canSubmit,feedback,addButton,onChange,onSubmit,onAdd,onFiles}:Props){
  const service=provider==='deepseek'?'DeepSeek':provider==='openai'?'OpenAI':'规划模型';
  const tooShort=instruction.trim().length===1;
  const locked=disabled||pending||!ready;
  return <section className="workflow-start" aria-label="创建工作流">
    <header>
      {!title&&<WorkflowIllustration/>}
      <h1>{title||'你想完成什么任务？'}</h1>
      <p>{configured?<>使用自然语言描述你的目标，<span>AI 会为你生成一份可编辑的工作流初稿。</span></>
        :ready?'尚未配置 AI 规划服务，仍可手动搭建。':'正在连接本地工作台…'}</p>
    </header>
    {configured&&<form className="task-composer" aria-label="用 AI 生成" aria-busy={pending}
      onSubmit={event=>{event.preventDefault();if(canSubmit&&!locked)onSubmit();}}>
      <textarea id="purpose-instruction" aria-label="任务描述" aria-describedby={tooShort?'instruction-hint':undefined}
        rows={3} maxLength={limit} value={instruction} disabled={locked}
        onChange={event=>onChange(event.target.value)}
        placeholder="写下要处理的材料和期望的结果…"/>
      <div className="composer-actions">
        {tooShort&&<span id="instruction-hint" role="status">再多写一点，说明想要的结果。</span>}
        <button type="submit" className="button primary" disabled={!canSubmit||locked}
          title={`任务描述将发送给 ${service}，可能产生费用。不会自动上传文件正文或执行任务。`}>
          {pending?<LoaderCircle className="spin" size={16}/>:<Sparkles size={16}/>}
          {pending?'正在生成…':retry?'重新生成':'生成初稿'}
        </button>
      </div>
    </form>}
    {feedback}
    <div className="start-paths" aria-label="手动搭建">
      <button type="button" disabled={locked} onClick={onFiles}>
        <FolderOpen aria-hidden="true"/><span><strong>从文件开始</strong><small>选择项目里的表格、文档或图片</small></span><ArrowUpRight aria-hidden="true"/>
      </button>
      <button ref={addButton} type="button" disabled={locked} onClick={onAdd} aria-haspopup="dialog" aria-label="添加节点">
        <SquarePlus aria-hidden="true"/><span><strong>添加节点</strong><small>选择读取、提取或导出等操作</small></span><ArrowUpRight aria-hidden="true"/>
      </button>
    </div>
  </section>;
}
