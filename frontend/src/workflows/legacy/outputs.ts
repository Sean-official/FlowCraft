import type {ContentKind} from '../content';
import type {OutputRef} from '../types';
import type {ToolName} from '../tools';
import {isGoalNode} from './types';
import type {GoalOutputSpec,NodeSpec} from './types';

export function outputsFor(node:NodeSpec,kind?:'path'|'sha256'):OutputRef[] {
  if(!isGoalNode(node))return (kind?[kind]:['path','sha256','size']).map(output=>({node:node.id,output}));
  return Object.entries(node.outputs).flatMap(([output,spec])=>{
    if(kind)return isFileBacked(spec)?[{node:node.id,output:`${output}.${kind}`}]:[];
    const fields=isFileBacked(spec)?[output,`${output}.path`,`${output}.sha256`,`${output}.size`]:[output];
    return fields.map(field=>({node:node.id,output:field}));
  });
}

const fixedContent:Partial<Record<ToolName,ContentKind>>={
  'fs.list':'json','browser.browse':'json',
  'text.read':'text','text.index':'text','text.summarize':'text','app.save_text':'text',
  'excel.summarize':'table','excel.orders_summary':'table','excel.export_csv':'table',
};

export function isFileBacked(output:GoalOutputSpec){
  return output.kind==='table'||output.kind==='image'||output.kind==='file'||!!output.format||!!output.publish_path;
}

export function outputContent(node:NodeSpec,output:string):ContentKind|undefined {
  if(!isGoalNode(node)){
    if(output==='path')return fixedContent[node.tool]||'file';
    if(output==='sha256')return 'text';
    if(output==='size')return 'json';
    return undefined;
  }
  const [name,field]=output.split('.');
  const declaration=node.outputs[name];
  if(!declaration)return undefined;
  if(!field)return declaration.kind;
  if(!isFileBacked(declaration))return undefined;
  if(field==='path'||field==='sha256')return 'text';
  if(field==='size')return 'json';
  return undefined;
}
