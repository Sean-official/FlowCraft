type WindowCheck = {
  target?: {label?: string; role?: string; capability?: string};
  value?: string;
  focused?: boolean;
  selected?: boolean;
  present?: boolean;
  toggle_state?: string;
  expand_state?: string;
};
type FileCheck = {path: string; utf8_text: string};
export type Completion = {checks: WindowCheck[]; files: FileCheck[]};

const TOGGLE: Record<string,string> = {off:'关闭',on:'打开',indeterminate:'部分选中'};
const EXPANSION: Record<string,string> = {collapsed:'收起',expanded:'展开',partially_expanded:'部分展开',leaf:'无子项'};
const ROLES: Record<string,string> = {edit:'文字输入区',button:'按钮',document:'文档区',window:'窗口',list:'列表',list_item:'列表项'};

export function hasCompletion(completion:Completion|null):completion is Completion {
  return !!completion && (completion.checks.length>0 || completion.files.length>0) &&
    completion.files.every(file=>file.utf8_text.length>0);
}

export function readCompletion(value:string):Completion|null {
  try {
    const parsed:Completion = JSON.parse(value);
    if (parsed && Array.isArray(parsed.checks) && Array.isArray(parsed.files) &&
        parsed.checks.every(check=>check && typeof check==='object') &&
        parsed.files.every(file=>file && typeof file.path==='string' && typeof file.utf8_text==='string')) {
      return {checks:parsed.checks,files:parsed.files};
    }
  } catch {
    // Keep unfinished expert edits in the editor until the user fixes them.
  }
  return null;
}

function WindowCondition({check}:{check:WindowCheck}) {
  const {target,value,focused,selected,present,toggle_state,expand_state}=check;
  const targetName=typeof target?.label==='string' && target.label ? `「${target.label}」` :
    typeof target?.capability==='string' && target.capability.startsWith('type_text') ? '可输入文字的区域' :
    typeof target?.role==='string' && Object.hasOwn(ROLES,target.role) ? ROLES[target.role] : '任务窗口中的目标';
  const states=[present===true?'可见':present===false?'消失':'',focused===true?'获得焦点':focused===false?'失去焦点':'',
    selected===true?'已选中':selected===false?'未选中':'',toggle_state&&TOGGLE[toggle_state],expand_state&&EXPANSION[expand_state]]
    .filter(Boolean).join('、');
  const textCheck=typeof value==='string';
  return <li>{targetName}{states&&`应为${states}状态`}{!states&&!textCheck&&'按设定条件核对'}
    {textCheck&&(value?<><span>{states?'，文字还应':'的文字应'}与以下内容一致</span><pre>{value}</pre></>:
      <span>{states?'，文字应为空':'的文字应为空'}</span>)}</li>;
}

export default function DesktopCompletion({completion,disabled,onChange}:{
  completion:Completion|null;disabled:boolean;onChange:(completion:Completion)=>void;
}) {
  return <section className="desktop-completion" aria-label="完成条件">
    <h3>怎样确认这一步完成</h3>
    {completion?<>
      {!!completion.checks.length&&<ul>{completion.checks.map((check,index)=><WindowCondition key={index} check={check}/>)}</ul>}
      {completion.files.map((file,index)=><label className="desktop-field" key={index}>
        {completion.files.length>1?`保存后的预期文字（条件 ${index+1}）`:'保存后的预期文字'}
        <textarea value={file.utf8_text} disabled={disabled} maxLength={4096} onChange={event=>onChange({
          ...completion,files:completion.files.map((item,itemIndex)=>itemIndex===index?{...item,utf8_text:event.target.value}:item),
        })}/>
      </label>)}
      {!completion.checks.length&&!completion.files.length&&<p role="status">请在技术详情中为这一步补充至少一条完成条件。</p>}
      {completion.files.some(file=>!file.utf8_text)&&<p role="status">请输入保存后的预期文字。</p>}
    </>:<p role="status">技术详情中的条件格式暂时有误，请修正后再保存。</p>}
  </section>;
}
