import {useEffect, useRef, useState} from 'react';
import {AppWindow, LoaderCircle, RotateCcw, X} from 'lucide-react';
import {api} from '../shared/api';
import {errorFailure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import type {Failure} from '../shared/failures';
import './system-apps.css';

type Inventory = {
  scanned_at: string;
  apps: {id: string; name: string}[];
};

export default function SystemApps({ready,onSelect}: {ready: boolean;onSelect?:(app:{id:string;name:string})=>void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const search = useRef<HTMLInputElement>(null);
  const request = useRef<AbortController | null>(null);
  const [snapshot, setSnapshot] = useState<Inventory | null>(null);
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [failure, setFailure] = useState<Failure | null>(null);

  useEffect(() => () => request.current?.abort(), []);

  async function refresh() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setFailure(null);
    try {
      const result = await api<Inventory>('system-apps', undefined, controller.signal);
      if (!controller.signal.aborted) setSnapshot(result);
    } catch (error) {
      if (!controller.signal.aborted) setFailure(errorFailure(error));
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  function open() {
    setQuery('');
    dialog.current?.showModal();
    search.current?.focus();
    void refresh();
  }

  const needle = query.trim().toLocaleLowerCase();
  const apps = snapshot?.apps.filter(app => app.name.toLocaleLowerCase().includes(needle)) ?? [];
  return <>
    <button className="system-apps-trigger" onClick={open} disabled={!ready} aria-haspopup="dialog">
      <AppWindow size={15}/>系统应用
    </button>
    <dialog ref={dialog} className="system-apps-dialog" aria-labelledby="system-apps-title"
      onClose={() => { if (!dialog.current?.open) request.current?.abort(); }}>
      <header>
        <div><h2 id="system-apps-title">系统应用</h2><p>{onSelect?'选择后解析启动文件；生成计划后另行确认后台启动授权。':'来自当前用户的 Windows 开始菜单。后台操作权限由宿主单独管理。'}</p></div>
        <button className="icon-button" aria-label="关闭系统应用" onClick={() => dialog.current?.close()}><X size={18}/></button>
      </header>
      <div className="system-apps-tools">
        <input ref={search} type="search" aria-label="搜索应用名称" placeholder="搜索应用名称"
          value={query} onChange={event => setQuery(event.target.value)}/>
        <button className="button secondary" aria-label="刷新系统应用" onClick={() => void refresh()} disabled={loading}>
          {loading ? <LoaderCircle size={14} className="spin"/> : <RotateCcw size={14}/>}刷新
        </button>
      </div>
      {failure && <FailurePanel failure={failure} alert/>}
      <div className="system-apps-status" role="status">
        {loading ? '正在探测应用…' : snapshot && (needle ? `匹配 ${apps.length} / ${snapshot.apps.length} 个应用` : `共 ${apps.length} 个应用`)}
        {snapshot && <time dateTime={snapshot.scanned_at}>上次成功刷新 {new Date(snapshot.scanned_at).toLocaleString()}</time>}
      </div>
      <div className="system-apps-list" aria-busy={loading}>
        {apps.length > 0 ? <ul aria-label="应用清单">{apps.map(app => <li key={app.id}>{onSelect?
          <button className="system-app-choice" onClick={()=>{dialog.current?.close();onSelect(app);}}>{app.name}<span>选择</span></button>:app.name}</li>)}</ul> :
          snapshot && <p>{needle ? '没有匹配的应用。' : '当前开始菜单未列出应用。'}</p>}
      </div>
    </dialog>
  </>;
}
