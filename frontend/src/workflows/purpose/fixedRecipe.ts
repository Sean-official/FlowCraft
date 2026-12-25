import type {Run} from '../../runs/types';
import type {PurposeFixedNode, PurposeGraphNode, PurposeWorkflowSpec} from './types';

// Only one-material routes with equivalent output contracts can become a single fixed operation.
export function fixedRecipe(graph:PurposeWorkflowSpec, run:Run, owner:string, stepId:string):PurposeWorkflowSpec|null {
  const card=graph.nodes.find(node=>node.id===owner);
  const origin=run.purpose_trace?.steps[stepId];
  const receipt=run.business_agents?.[owner]?.steps[stepId];
  const decision=receipt?.decision;
  const call=decision?.tool_calls?.find(item=>item.number===decision.selected_call);
  if(!card||origin?.node!==owner||receipt?.status!=='SUCCEEDED'||decision?.status!=='SUCCEEDED'||
    call?.status!=='VERIFIED'||call.tool_version!==1||call.sha256!==decision.output?.sha256)return null;
  const scoped=card.kind==='purpose'?card.subflow:graph;
  const node=scoped?.nodes.find(item=>item.id===(origin.step||owner));
  if(!node||node.kind!=='content'||!node.agent?.tools.includes(call.tool)||node.output.kind!=='json'||
    Object.keys(node.inputs).length!==1)return null;
  const fields=node.output.required_fields||[];
  if(fields.length&&(call.tool!=='data.transform'||fields.some(field=>field!=='columns'&&field!=='records')))return null;
  const material=node.inputs[call.material];
  if(!material||!scoped)return null;
  if(material.value&&(material.value.sha256!==call.source.sha256||material.value.path!==call.source.path))return null;
  const fixed:PurposeFixedNode={id:node.id,tool:call.tool as PurposeFixedNode['tool'],goal:node.instruction,
    inputs:{...call.parameters,...(material.value?{source:material.value}:{})}};
  const rename=(target:{node:string;input:string})=>target.node===node.id&&target.input===call.material?
    {...target,input:'source'}:target;
  const bindings=scoped.bindings.map(link=>({...link,target:rename(link.target)}));
  const replace=(item:PurposeGraphNode)=>item.id===node.id?fixed:item;
  if(card.kind!=='purpose')return {...graph,nodes:graph.nodes.map(replace),bindings};
  if(!card.subflow)return null;
  const subflow={...card.subflow,nodes:card.subflow.nodes.map(item=>item.id===node.id?fixed:item),bindings,
    input_map:card.subflow.input_map.map(entry=>({...entry,...rename(entry)}))};
  return {...graph,nodes:graph.nodes.map(item=>item===card?{...card,subflow}:item)};
}
