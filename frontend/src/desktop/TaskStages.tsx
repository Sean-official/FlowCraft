import {Check, ChevronRight, CirclePlay, ListChecks, MessageSquareText} from 'lucide-react';

const stages = [
  {title:'描述任务', Icon:MessageSquareText},
  {title:'核对计划', Icon:ListChecks},
  {title:'运行与查看结果', Icon:CirclePlay},
];

export default function TaskStages({stage}: {stage: 0 | 1 | 2}) {
  return <ol className="task-stages" aria-label="任务进度">
    {stages.map(({title,Icon},index)=><li key={title} aria-current={index===stage?'step':undefined}
      className={index<stage?'stage-done':undefined}>
      {index>0&&<ChevronRight size={13} className="stage-separator" aria-hidden="true"/>}
      <span>{index<stage?<Check size={14} aria-hidden="true"/>:<Icon size={14} aria-hidden="true"/>}{title}</span>
    </li>)}
  </ol>;
}
