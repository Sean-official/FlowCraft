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
  const [reload,setReload]=useState(0);
  const [loadFailed,setLoadFailed]=useState(false);
  const [savedListFailed,setSavedListFailed]=useState(false);
  const [revokeTarget,setRevokeTarget]=useState<string|null>(null);
  const [notice,setNotice]=useState('');
  const [failure,setFailure]=useState<Failure|null>(null);
  const selectedApp=applications.find(item=>item.id===application);
  const needle=query.trim().toLocaleLowerCase();
  const visible=applications.filter(item=>item.id===application||item.name.toLocaleLowerCase().includes(needle));
  const canRegister=!loading&&!loadFailed&&!busy&&!revokeTarget&&!!selectedApp&&!!format&&consent&&sources.every(item=>item.value);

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
      setLoadFailed(system.status==='rejected');
      setSavedListFailed(saved.status==='rejected');
      setLoading(false);
    });
    return ()=>controller.abort();
  },[reload]);

  async function register() {
    if(!canRegister)return;
    setBusy(true);setFailure(null);setNotice('');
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

  async function revoke(environment:EnvironmentSnapshot['managed'][number]) {
    setBusy(true);setFailure(null);setNotice('');
    try {
      const result=await api<EnvironmentSnapshot>(`desktop/environments/${encodeURIComponent(environment.id)}/revoke`,{});
      setRegistered(result.managed);onCatalog(result.computer);
      setRevokeTarget(null);setNotice(`已撤销「${environment.name}」的这项授权。`);
    } catch(error){setFailure(errorFailure(error));}
    finally{setBusy(false);}
  }

  return <dialog ref={dialog} className="studio-layer-dialog desktop-environment-dialog" aria-labelledby={`${id}-heading`}
    onCancel={event=>{event.preventDefault();if(!busy)onClose();}}>
    <header><h2 id={`${id}-heading`}><AppWindow size={18}/>选择桌面应用</h2>
      <button type="button" className="icon-button" aria-label="关闭应用选择" disabled={busy} onClick={onClose}><X size={18}/></button></header>
    <form className="studio-layer-body desktop-environment-form" onSubmit={event=>{event.preventDefault();void register();}}>
      <p className="desktop-environment-intro">为当前项目添加本机应用，选定它可以处理的测试文件和需要保存的格式。</p>
      {failure&&<FailurePanel failure={failure} alert/>}
      {notice&&<p role="status">{notice}</p>}
      {loading&&<p role="status">正在读取本机应用…</p>}
      {(loadFailed||savedListFailed)&&!loading&&<button className="button secondary" type="button" disabled={busy} onClick={()=>{
        setLoading(true);setFailure(null);setReload(current=>current+1);
      }}>重新读取应用与授权</button>}
      <label>查找本机应用<input type="search" value={query} placeholder="输入应用名称的一部分" disabled={loading||loadFailed||busy} onChange={event=>setQuery(event.target.value)} /></label>
      <label>本机应用<select value={application} disabled={loading||loadFailed||busy} onChange={event=>{setApplication(event.target.value);setConsent(false);}}>
        <option value="">选择应用</option>{visible.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
      </select></label>
      {!loading&&!loadFailed&&!visible.length&&<p role="status">{needle?'没有匹配的应用。试试更短的关键词。':'Windows 开始菜单中没有可列出的应用。'}</p>}
      {selectedApp&&<>
        <fieldset><legend>允许使用的测试文件</legend>
          <p className="desktop-environment-intro">选择同一种格式的合成文件，例如虚构名单或示例文档。请勿加入真实业务数据、个人信息或密码。</p>
          {sources.map((item,index)=><div className="desktop-environment-source" key={item.id}>
            <WorkspaceFileField label={`任务材料 ${index+1}`} value={item.value} readOnly={busy}
              onChange={value=>{setSources(current=>current.map(source=>source.id===item.id?{...source,value}:source));setConsent(false);}}/>
            {sources.length>1&&<button className="icon-button" type="button" aria-label={`移除任务材料 ${index+1}`} disabled={busy}
              onClick={()=>{setSources(current=>current.filter(source=>source.id!==item.id));setConsent(false);}}><X size={14}/></button>}
          </div>)}
          <button className="button secondary" type="button" disabled={busy||sources.length>=8}
            onClick={()=>{const next=sequence.current++;setSources(current=>[...current,{id:next}]);setConsent(false);}}><Plus size={14}/>添加同格式材料</button>
        </fieldset>
        <label>结果文件格式<select value={format} disabled={busy} onChange={event=>{setFormat(event.target.value);setConsent(false);}}>
          <option value="">选择输出格式</option>{formats.map(value=><option key={value} value={value}>{value.toUpperCase()}</option>)}
        </select></label>
        <label className="authorization-option"><input type="checkbox" checked={consent} disabled={busy}
          onChange={event=>setConsent(event.target.checked)}/><span>允许将 {selectedApp.name} 的任务截图发送给执行模型
          <small>我确认上面选择的都是合成测试文件，截图可能包含文件中显示的内容。授权会保存在当前项目，可在下方撤销。首次运行会核对任务窗口和允许的操作。</small></span></label>
      </>}
      <div className="authorization-actions">
        <button className="button secondary" type="button" disabled={busy} onClick={onClose}>取消</button>
        <button className="button primary" type="submit" disabled={!canRegister}>
          <Check size={15}/>{busy&&!revokeTarget?'正在保存授权…':'保存应用授权'}</button>
      </div>
      {!!registered.length&&<details><summary>管理已授权的应用</summary><ul className="desktop-environment-list">
        {registered.map(item=><li key={item.id}><div><strong>{item.name} · {item.format.toUpperCase()}</strong><small>{statusLabel[item.status]}</small><small>获准文件 {item.inputs.join('、')}</small></div>
          {revokeTarget===item.id?<div className="desktop-revoke-confirmation"><p>撤销后，后续运行将无法使用这项授权。</p>
            <div><button className="button secondary" type="button" disabled={busy} onClick={()=>setRevokeTarget(null)}>保留授权</button>
              <button className="button secondary" type="button" disabled={busy} onClick={()=>void revoke(item)}>{busy?'正在撤销…':'确认撤销'}</button></div>
          </div>:<button className="button secondary" type="button" aria-label={`撤销 ${item.name} 的授权`} disabled={busy} onClick={()=>setRevokeTarget(item.id)}>撤销授权</button>}</li>)}
      </ul></details>}
    </form>
  </dialog>;
}
