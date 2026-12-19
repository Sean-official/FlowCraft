import {useState} from 'react';
import {Check, CircleAlert, Clock3, Monitor, Eye, MousePointer2, ScanLine, Power} from 'lucide-react';
import type {ChildAction, Evidence} from './BackgroundEvidence';
import './background-activity.css';

const phases = [
  ['观察', Eye], ['操作', MousePointer2], ['核验', ScanLine], ['关闭', Power],
] as const;

const activity = {
  launch: [0, '正在打开应用'], observe: [0, '正在观察窗口'], wait: [0, '等待界面更新'],
  decide: [1, '正在选择操作'], act: [1, '正在操作'], approval: [1, '等待你的确认'],
  verify: [2, '正在核对结果'], cleanup: [3, '正在关闭应用'], complete: [-1, '核验完成'],
  review: [-1, '需要核对'], stopped: [-1, '已停止'],
} as const;

export type Activity = keyof typeof activity;

const decisionSources = {
  local: '本机判断', controls: '模型读取控件', combined: '模型结合控件和截图', screenshot: '模型查看截图',
} as const;

export type BackgroundSummary = {
  runId:string; version:string; nodeId:string; app?:string; readback?:boolean; phase?:string;
};

export function phaseLabel(kind?:Activity) {
  return kind && activity[kind][1];
}

const effects: Record<string,string> = {
  target_selected: '已选中条目', target_focused:'已定位输入位置', toggle_state_changed:'勾选状态已变化',
  expand_state_changed:'展开状态已变化', owned_scope_changed:'已切换任务窗口', list_navigation_verified:'已确认打开目标',
  text_and_caret_match:'已核对文字和光标', value_matches:'已核对输入值', scroll_position_changed:'已滚动到新位置',
  document_bytes_match:'文件内容已核对', dialog_dismissed:'对话框已关闭', grid_selection_moved_from_target:'选中位置已变化',
  save_menu_opened:'已打开保存菜单', owned_save_as_dialog_observed:'已打开另存为窗口',
  target_all_text_selected:'已全选', target_text_range_selected:'已选中文字', edit_undone:'已撤销编辑',
  stable_visual_region_transition:'画面变化已稳定', new_visual_landmark_observed:'已发现新的画面内容',
};

export function activityFor(evidence: Evidence, approving: boolean): Activity | undefined {
  const uncertain = evidence.ledger_state==='UNKNOWN' || evidence.state==='UNKNOWN'
    || evidence.route.state==='UNKNOWN' || evidence.actions.some(item=>item.state==='UNKNOWN')
    || evidence.cleanup && Object.values(evidence.cleanup).some(item=>item===false);
  if(uncertain || evidence.activity==='review') return 'review';
  if(approving) return 'approval';
  if(evidence.activity && Object.hasOwn(activity,evidence.activity)) return evidence.activity;
  return undefined;
}

export function ActivityHeader({evidence, approving, heading, fallback}: {
  evidence:Evidence; approving:boolean; heading:string; fallback:string;
}) {
  const kind=activityFor(evidence,approving);
  const [active,title]=kind?activity[kind]:[-1,fallback];
  const tone=kind==='review'||kind==='approval'?'attention':kind==='complete'?'success':kind==='stopped'?'muted':'live';
  const observed=evidence.observation_count;
  const verified=evidence.actions.filter(item=>item.state==='VERIFIED').length;
  return <div className="cu-activity" data-tone={tone}>
    <div className="cu-activity-line">
      <span className="cu-application"><Monitor size={16} aria-hidden="true"/>{evidence.application_name||heading}</span>
      <strong role="status">{title}</strong>
    </div>
    {active>=0 && <ol className="cu-phases" aria-label="后台操作阶段">
      {phases.map(([label,Icon],index)=><li key={label} aria-current={index===active?'step':undefined}>
        <Icon size={13} aria-hidden="true"/>{label}
      </li>)}
    </ol>}
    {(observed!==undefined||verified>0||!!evidence.recovery_count)&&<div className="cu-counts">
      {observed!==undefined&&<span>已观察 {observed} 次</span>}
      <span>已核实 {verified} 次操作</span>
      {evidence.decision_source && Object.hasOwn(decisionSources, evidence.decision_source) &&
        <span title="最近一次判断方式">{decisionSources[evidence.decision_source]}</span>}
      {!!evidence.recovery_count&&<span>重新观察 {evidence.recovery_count} 次</span>}
    </div>}
  </div>;
}

function effect(item:ChildAction) {
  if(item.state==='UNKNOWN')return '结果待核对';
  if(item.state!=='VERIFIED')return item.state==='IN_FLIGHT'?'正在核对效果':'尚未核实';
  return item.verification&&Object.hasOwn(effects,item.verification)?effects[item.verification]:'效果已核对';
}

export function ActionTrail({items,selected,choose,label}:{
  items:ChildAction[];selected:string|null;choose:(id:string)=>void;label:(action:string)=>string;
}){
  const [expanded,setExpanded]=useState(false);
  if(!items.length)return null;
  const visible=expanded?items:items.slice(-2);
  return <section className="cu-history" aria-label="操作回看">
    <div className="cu-history-heading"><strong>操作回看</strong>
      {items.length>2&&<button type="button" className="preview-expand" aria-expanded={expanded}
        onClick={()=>setExpanded(!expanded)}>{expanded?'只看最近两次':`查看全部 ${items.length} 次`}</button>}
    </div>
    <ol>{visible.slice().reverse().map(item=>{
      const Icon=item.state==='VERIFIED'?Check:item.state==='UNKNOWN'?CircleAlert:Clock3;
      const name=item.backend==='native_uia_selection'?'选择':label(item.action);
      return <li key={item.id} data-state={item.state}>
        <div className="cu-effect"><Icon size={14} aria-hidden="true"/><b>{name}</b><span>{effect(item)}</span></div>
        <div className="cu-compare" role="group" aria-label={name+'的截图'}>
          <button type="button" aria-pressed={selected===item.before_frame_id}
            onClick={()=>choose(item.before_frame_id)}>操作前</button>
          {item.after_frame_id&&<button type="button" aria-pressed={selected===item.after_frame_id}
            onClick={()=>choose(item.after_frame_id!)}>操作后</button>}
        </div>
      </li>;
    })}</ol>
  </section>;
}
