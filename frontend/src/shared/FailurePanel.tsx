import {AlertTriangle,ChevronRight} from 'lucide-react';
import type {Failure} from './failures';

export default function FailurePanel({failure,alert=false,onSelectNode}:{failure:Failure;alert?:boolean;onSelectNode?:(id:string)=>void}){
  const nodeId=failure.node_id;
  return <section className="failure-panel" role={alert?'alert':undefined} data-testid={alert?'error-banner':'failure-details'}>
    <AlertTriangle size={18} aria-hidden="true"/><div className="failure-content"><strong>{failure.title}</strong><p>{failure.message}</p>
      <p className="failure-next"><span>下一步</span>{failure.next_step}</p>
      {nodeId&&onSelectNode&&<button type="button" className="button secondary failure-node-link" onClick={()=>onSelectNode(nodeId)}>
        查看失败步骤 <ChevronRight size={14} aria-hidden="true"/>
      </button>}
    </div>
  </section>;
}
