import {resolveRunStep} from './runLabels';
import type {Run,RunEvent} from './types';

const BACKENDS:Record<string,string>={office_com:'Office COM',background_cu:'后台 CU',browser:'后台浏览器',browser_public:'公开网页浏览',local_chart:'专用图表'};
const REASONS:Record<string,string>={preferred:'优先专用能力',not_covered:'专用能力未覆盖',unavailable_before_dispatch:'专用能力在派发前不可用',no_side_effect:'专用操作未产生副作用',verified_cache:'复用已核验产物'};
const WAYS:Record<string,string>={office_com:'使用 Office',background_cu:'在后台操作应用界面',browser:'使用后台浏览器',browser_public:'读取公开网页',local_chart:'在本地生成图表'};
const CHANGES:Record<string,string>={not_covered:'切换方式以完成此步骤',unavailable_before_dispatch:'原执行方式暂不可用，已切换',
  no_side_effect:'原执行方式未更改内容，已切换',verified_cache:'已复用核验通过的结果'};

export default function ExecutionRoutes({run,events}:{run?:Run;events?:RunEvent[]}){
  const routes=(run?.events??events??[]).filter(event=>event.kind==='execution_route'&&event.backend&&BACKENDS[event.backend]);
  if(!routes.length)return null;
  return <div className="execution-routes" data-testid="execution-routes" aria-label="实际执行路线">
    {routes.slice(-4).map((event,index)=><div key={index}>
      <strong>{(run&&resolveRunStep(run,event.node)?.label)||`执行记录 ${routes.length-Math.min(4,routes.length)+index+1}`}</strong>
      {WAYS[event.backend!]}
      {CHANGES[event.reason||'']&&<span>{CHANGES[event.reason||'']}</span>}
      <details><summary>技术详情</summary>
        {event.previous_backend&&BACKENDS[event.previous_backend]?`${BACKENDS[event.previous_backend]} → `:''}{BACKENDS[event.backend!]}
        {' · '}{REASONS[event.reason||'']||'执行器已记录路线'}
        {event.node&&<> · <code>{event.node}</code></>}
      </details>
    </div>)}
  </div>;
}
