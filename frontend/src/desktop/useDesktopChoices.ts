import {useEffect, useMemo, useState} from 'react';
import {api} from '../shared/api';
import type {PurposeCapability} from '../workflows/purpose/types';

import {checkLabel,type InterfaceCheck} from './interfaceCheck';
type Entry = {id:string; inputs:string[]; interface_check?:InterfaceCheck};

// Material paths belong to the local operator. Do not add them to the planning
// catalog, model requests or the name used for executable authorization.
export function useDesktopChoices(capabilities?:PurposeCapability[]){
  const [labels,setLabels]=useState<{catalog:PurposeCapability[];entries:Entry[]}>();
  const repeated=useMemo(()=>{
    const seen=new Set<string>(), names=new Set<string>();
    for(const {name} of capabilities??[]){
      if(!name)continue;
      if(seen.has(name))names.add(name);
      seen.add(name);
    }
    return names;
  },[capabilities]);
  const needsLabels = repeated.size > 0 || capabilities?.some(item=>item.terminal_only);
  useEffect(()=>{
    if(!capabilities||!needsLabels)return;
    const request=new AbortController();
    api<{managed:Entry[]}>('desktop/environments',undefined,request.signal)
      .then(({managed})=>{if(!request.signal.aborted)setLabels({catalog:capabilities,entries:managed});})
      .catch(()=>{ /* Local labels are optional. Fall back to format and position. */ });
    return ()=>request.abort();
  },[capabilities,needsLabels]);
  return useMemo(()=>{
    if(!capabilities||!needsLabels)return capabilities;
    const entries=labels?.catalog===capabilities ? labels.entries : [];
    const names=capabilities.map(item=>{
      if(!item.name||(!repeated.has(item.name)&&!item.terminal_only))return;
      const entry=entries.find(entry=>entry.id===item.id);
      const sources=entry?.inputs;
      const input=sources?.length?sources.join('、'):item.input_format?.toUpperCase();
      const result=item.terminal_only ? checkLabel(entry?.interface_check)||'核对界面状态' : item.format.toUpperCase();
      return [item.name,input,result,entry?.interface_check?.select_if_needed&&'允许自动选中'].filter(Boolean).join(' · ');
    });
    return capabilities.map((item,index)=>{
      const name=names[index];
      if(!name)return item;
      const group=names.filter(label=>label===name);
      const ordinal=names.slice(0,index+1).filter(label=>label===name).length;
      return {...item,choiceLabel:group.length>1?name+'（授权 '+ordinal+'）':name};
    });
  },[capabilities,repeated,labels,needsLabels]);
}
