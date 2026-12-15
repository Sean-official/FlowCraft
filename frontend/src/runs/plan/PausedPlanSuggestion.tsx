import {useId,useState} from 'react';
import {Sparkles} from 'lucide-react';
import type {PurposeGraphNode} from '../../workflows/purpose/types';

const suggestedTools=new Set([
  'data.transform','data.chart','data.join','data.export_csv','data.export_xlsx','text.write','file.copy',
  'image.crop','image.resize','image.convert','xlsx.read_range','pdf.assemble','docx.update_text','file.find',
  'archive.extract','text.search','document.extract_text','document.extract_structure',
]);

export default function PausedPlanSuggestion({node,label,configured,provider,disabled,suggesting,onSuggest}:{
  node:PurposeGraphNode|undefined;label:string;configured:boolean;provider?:'deepseek'|'openai';disabled:boolean;suggesting:boolean;
  onSuggest:(nodeId:string,instruction:string,localOnly:boolean)=>void;
}){
  const [instruction,setInstruction]=useState('');
  const [useLocal,setUseLocal]=useState(false);
  const field=useId();
  if(!node)return <p className="paused-plan-suggestion-note">{configured
    ?'选择画布上的顶层节点或目的卡，可让 AI 建议修改。':'选择表格处理或图表节点，可用常见指令预览本地修改。'}</p>;
  const local=!configured||useLocal;
  const table=!node.kind&&node.tool==='data.transform';
  const chart=!node.kind&&node.tool==='data.chart';
  if(local&&!table&&!chart){
    return <p className="paused-plan-suggestion-note">可手动编辑「{label}」。本地指令支持表格处理和图表节点。</p>;
  }
  if(!local&&node.kind!=='purpose'&&(node.kind||!suggestedTools.has(node.tool))){
    return <p className="paused-plan-suggestion-note">「{label}」可手动编辑。AI 建议适用于目的卡和部分本地操作。</p>;
  }
  const example=chart?'标题改为地区销售额':'只保留发货状态等于已发货的记录';
  const providerName=provider?{deepseek:'DeepSeek',openai:'OpenAI'}[provider]:'规划模型';
  const scope=local
    ?chart?'支持「标题改为地区销售额」「改为饼图」。':'支持「只保留发货状态等于已发货的记录」「按销售额降序排列」「只取前 10 行」。'
    :`仅向 ${providerName} 发送所选节点的计划信息和修改要求。建议可调整参数或目的卡内部步骤。`;
  const trimmed=instruction.trim();
  return <form className="paused-plan-suggestion" aria-label={local?'本地指令修改':'AI 局部修改'} onSubmit={event=>{
    event.preventDefault();
    if(!disabled&&trimmed)onSuggest(node.id,trimmed,local);
  }}>
    <div className="paused-plan-suggestion-heading">
      <label htmlFor={field}>修改要求 · {label}</label>
      {configured&&(table||chart)&&<label className="paused-plan-suggestion-mode">
        <input type="checkbox" disabled={disabled} checked={useLocal} onChange={event=>setUseLocal(event.target.checked)}/> 使用本地指令
      </label>}
    </div>
    <div className="paused-plan-suggestion-controls">
      <textarea id={field} value={instruction} onChange={event=>setInstruction(event.target.value)} rows={2} maxLength={2000}
        disabled={disabled} aria-describedby={field+'-scope'} placeholder={`例如，${example}`}/>
      <button className="button secondary" type="submit" disabled={disabled||!trimmed}>
        {!local&&<Sparkles size={15} aria-hidden="true"/>}{local
          ?suggesting?'正在检查本地修改…':'预览本地修改'
          :suggesting?'正在生成建议…':'让 AI 建议修改'}
      </button>
    </div>
    <p id={field+'-scope'}>{scope}</p>
  </form>;
}
