import {Plus, X} from 'lucide-react';
import './goal-checks.css';

export type Segment = {index:boolean;text:string};
const emptySegment=():Segment=>({index:false,text:''});

export function fieldSegments(path?:(number|string)[]):Segment[]{
  return path?.length ? path.map(part=>({index:typeof part==='number',
    text:typeof part==='number'?String(part+1):part})) : [emptySegment()];
}

export const validFieldText=(s:string)=>!!s.trim()&&!/[\p{Cc}\p{Cf}]|(?:sk|rk)-[\w-]{10,}|[0-9a-f]{48,}|https?:\/\/|[\\]|^\/|\bbearer\s+\S+|\b(?:password|secret|token|api[_-]?key)\s*[:=]\s*\S+/iu.test(s.trim());

export function fieldPath(path:Segment[]){
  if (!path.every(part=>part.index?/^[1-9]\d*$/.test(part.text)&&Number(part.text)<=2147483648
    :validFieldText(part.text)&&part.text.trim().length<=120))return;
  return path.map(part=>part.index?Number(part.text)-1:part.text.trim());
}

export default function FieldPathEditor({path,onChange}:{path:Segment[];onChange:(path:Segment[])=>void}){
  const setSegment=(index:number,segment:Segment)=>onChange(path.map((p,i)=>i===index?segment:p));
  return <>
      {path.map((p,i)=><div key={i} className="goal-path-segment">
        <select aria-label={`第 ${i+1} 层类型`} value={p.index?'index':'key'}
          onChange={e=>setSegment(i,{index:e.target.value==='index',text:''})}>
          <option value="key">字段</option><option value="index">第几项</option>
        </select>
        <input aria-label={`第 ${i+1} 层${p.index?'序号':'字段名'}`} maxLength={p.index?10:120}
          inputMode={p.index?'numeric':'text'} value={p.text} placeholder={p.index?'从 1 开始':'字段名'}
          onChange={e=>setSegment(i,{...p,text:e.target.value})}/>
        {path.length>1&&<button type="button" className="button secondary" aria-label={`移除第 ${i+1} 层`}
          onClick={()=>onChange(path.filter((_,k)=>i!==k))}><X size={14}/></button>}
      </div>)}
      {path.length<16&&<button type="button" className="button secondary" onClick={()=>onChange([...path,emptySegment()])}>
        <Plus size={13}/>下一层</button>}
  </>;
}
