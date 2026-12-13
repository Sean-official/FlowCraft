import {useEffect,useId,useLayoutEffect,useRef,useState} from 'react';
import {AppWindow,Check,Plus,X} from 'lucide-react';
import {api} from '../shared/api';
import {errorFailure} from '../shared/failures';
import type {Failure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import WorkspaceFileField from '../workspace/WorkspaceFileField';
import type {WorkspaceFileInput} from '../workspace/fileReference';
import type {PurposeCapability} from '../workflows/purpose/types';
import './desktop-environments.css';

type InstalledApplication = {id:string; name:string};
type EnvironmentStatus = 'missing'|'authorized'|'verified';
type EnvironmentSnapshot = {computer:PurposeCapability[];managed:{id:string;name:string;inputs:string[];format:string;status:EnvironmentStatus}[]};
type Registration = EnvironmentSnapshot & {selected:string;sources:WorkspaceFileInput[]};
const formats = ['txt','csv','xlsx','png','jpeg','json','pdf','docx','zip'];
const statusLabel:Record<EnvironmentStatus,string> = {missing:'应用文件已找不到',authorized:'已授权，待首次运行核验',verified:'已有成功运行'};

export default function DesktopEnvironmentDialog({onClose,onCatalog,onSelected,initialApplication}:{
  onClose:()=>void;onCatalog:(capabilities:PurposeCapability[])=>void;
  initialApplication?:string;
  onSelected?: (capability:PurposeCapability,source?:WorkspaceFileInput)=>void;
}) {
  const id=useId();
  const dialog=useRef<HTMLDialogElement>(null);
  const sequence=useRef(1);
  const [applications,setApplications]=useState<InstalledApplication[]>([]);
  const [registered,setRegistered]=useState<EnvironmentSnapshot['managed']>([]);
  const [query,setQuery]=useState('');
  const [application,setApplication]=useState(initialApplication||'');
  const [format,setFormat]=useState('');
  const [sources,setSources]=useState<{id:number;value?:WorkspaceFileInput}[]>([{id:0}]);
  const [consent,setConsent]=useState(false);
  const [busy,setBusy]=useState(false);
  const [loading,setLoading]=useState(true);
  const [failure,setFailure]=useState<Failure|null>(null);
  const selectedApp=applications.find(item=>item.id===application);
  const needle=query.trim().toLocaleLowerCase();
  const visible=applications.filter(item=>item.id===application||item.name.toLocaleLowerCase().includes(needle));

  useLayoutEffect(()=>{
    const node=dialog.current;
    node?.showModal();
    return ()=>node?.close();
  },[]);

  useEffect(()=>{
    const controller=new AbortController();
    void Promise.allSettled([
      api<{apps:InstalledApplication[]}>('system-apps',undefined,controller.signal),
      api<EnvironmentSnapshot>('desktop/environments',undefined,controller.signal),
    ]).then(([system,saved])=>{
      if(controller.signal.aborted)return;
      if(system.status==='fulfilled')setApplications(system.value.apps);
      else setFailure(errorFailure(system.reason));
      if(saved.status==='fulfilled')setRegistered(saved.value.managed);
      else setFailure(errorFailure(saved.reason));
      setLoading(false);
    });
    return ()=>controller.abort();
  },[]);

  async function register() {
    if(busy||!selectedApp||!format||!consent||!sources.every(item=>item.value))return;
    setBusy(true);setFailure(null);
    try {
      const result=await api<Registration>('desktop/environments',{application:{id:application},
        sources:sources.map(item=>item.value),output_format:format,allow_synthetic_frames:true});
      onCatalog(result.computer);
      const capability=result.computer.find(item=>item.id===result.selected);
      if(capability)onSelected?.(capability,result.sources.length===1?result.sources[0]:undefined);
      onClose();
    } catch(error){setFailure(errorFailure(error));}
    finally{setBusy(false);}
  }

  async function revoke(environment:string) {
    setBusy(true);setFailure(null);
    try {
      const result=await api<EnvironmentSnapshot>(`desktop/environments/${encodeURIComponent(environment)}/revoke`,{});
      setRegistered(result.managed);onCatalog(result.computer);
    } catch(error){setFailure(errorFailure(error));}
    finally{setBusy(false);}
  }

  return <dialog ref={dialog} className="studio-layer-dialog desktop-environment-dialog" aria-labelledby={`${id}-heading`}
    onCancel={event=>{event.preventDefault();if(!busy)onClose();}}>
    <header><h2 id={`${id}-heading`}><AppWindow size={18}/>选择桌面应用</h2>
      <button type="button" className="icon-button" aria-label="关闭应用选择" disabled={busy} onClick={onClose}><X size={18}/></button></header>
    <form className="studio-layer-body desktop-environment-form" onSubmit={event=>{event.preventDefault();void register();}}>
      {failure&&<FailurePanel failure={failure}/>}
      {loading&&<p role="status">正在读取本机应用…</p>}
      <label>查找本机应用<input type="search" value={query} disabled={loading||busy} onChange={event=>setQuery(event.target.value)} /></label>
      <label>本机应用<select value={application} disabled={loading||busy} onChange={event=>{setApplication(event.target.value);setConsent(false);}}>
        <option value="">选择应用</option>{visible.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      {!loading&&!visible.length&&<p role="status">没有匹配的已安装应用。</p>}
      {selectedApp&&<>
        <fieldset><legend>本次授权的合成材料</legend>
          {sources.map((item,index)=><div className="desktop-environment-source" key={item.id}>
            <WorkspaceFileField label={`任务材料 ${index+1}`} value={item.value} readOnly={busy}
              onChange={value=>{setSources(current=>current.map(source=>source.id===item.id?{...source,value}:source));setConsent(false);}}/>
            {sources.length>1&&<button className="icon-button" type="button" aria-label={`移除任务材料 ${index+1}`} disabled={busy}
              onClick={()=>{setSources(current=>current.filter(source=>source.id!==item.id));setConsent(false);}}><X size={14}/></button>}
          </div>)}
          <button className="button secondary" type="button" disabled={busy||sources.length>=8}
            onClick={()=>{const next=sequence.current++;setSources(current=>[...current,{id:next}]);setConsent(false);}}><Plus size={14}/>添加同格式材料</button>
        </fieldset>
        <label>预期输出格式<select value={format} disabled={busy} onChange={event=>setFormat(event.target.value)}>
          <option value="">选择输出格式</option>{formats.map(value=><option key={value} value={value}>{value.toUpperCase()}</option>)}
        </select></label>
        <label className="authorization-option"><input type="checkbox" checked={consent} disabled={busy}
          onChange={event=>setConsent(event.target.checked)}/><span>允许将 {selectedApp.name} 的任务画面发送给执行模型
          <small>我确认以上文件是本次允许使用的合成材料。首次运行会核验私有窗口和可用动作。</small></span></label>
      </>}
      <div className="authorization-actions">
        <button className="button secondary" type="button" disabled={busy} onClick={onClose}>取消</button>
        <button className="button primary" type="submit" disabled={loading||busy||!selectedApp||!format||!consent||!sources.every(item=>item.value)}>
          <Check size={15}/>{busy?'正在更新…':'授权应用'}</button>
      </div>
      {!!registered.length&&<details><summary>管理已授权的应用</summary><ul className="desktop-environment-list">
        {registered.map(item=><li key={item.id}><div><strong>{item.name} · {item.format.toUpperCase()}</strong><small>{statusLabel[item.status]}</small><small>{item.inputs.join('、')}</small></div>
          <button className="button secondary" type="button" disabled={busy} onClick={()=>void revoke(item.id)}>撤销授权</button></li>)}
      </ul></details>}
    </form>
  </dialog>;
}
