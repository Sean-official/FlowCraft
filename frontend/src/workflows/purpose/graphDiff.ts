import {stable} from '../../shared/stable';
import type {PurposeGraph, PurposeGraphNode} from './types';

export const CHANGE_LABELS = {added:'新增', removed:'移除', changed:'修改'};
export type PreviewChange = keyof typeof CHANGE_LABELS;
type ComparedNode = {spec:PurposeGraphNode; diff?:PreviewChange};

// Match authored identities within one graph. A step in a different group may have the same ID.
export function compareNodes(graph:PurposeGraph, baseline?:PurposeGraph,
  directlyEdited?:(id:string)=>boolean):ComparedNode[] {
  if(!baseline)return graph.nodes.map(spec=>({spec}));
  const previous=new Map(baseline.nodes.map(node=>[node.id,node]));
  const current=graph.nodes.map((spec):ComparedNode=>{
    const before=previous.get(spec.id);
    previous.delete(spec.id);
    if(!before)return {spec,diff:'added'};
    const changed=directlyEdited?.(spec.id)||stable(before)!==stable(spec);
    return {spec,diff:changed?'changed':undefined};
  });
  for(const spec of previous.values())current.push({spec,diff:'removed'});
  return current;
}
