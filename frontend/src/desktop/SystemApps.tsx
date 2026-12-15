import {useEffect, useId, useRef, useState} from 'react';
import {AppWindow, LoaderCircle, RotateCcw, X} from 'lucide-react';
import {api} from '../shared/api';
import {errorFailure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import type {Failure} from '../shared/failures';
import './system-apps.css';

type Inventory = {
  apps: {id: string; name: string}[];
};

export default function SystemApps({ready,onSelect}: {ready: boolean;onSelect:(app:{id:string;name:string})=>void}) {
  const titleId = useId();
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
    <button type="button" className="system-apps-trigger" onClick={open} disabled={!ready} aria-haspopup="dialog">
      <AppWindow size={15}/>选择应用
    </button>
    <dialog ref={dialog} className="system-apps-dialog" aria-labelledby={titleId}
      onClose={() => { if (!dialog.current?.open) request.current?.abort(); }}>
      <header>
        <div><h2 id={titleId}>选择桌面应用</h2><p>请选择能打开文本文件的应用。开始前会显示应用的启动文件，并请你确认是否允许后台启动。</p></div>
        <button className="icon-button" aria-label="关闭应用选择" onClick={() => dialog.current?.close()}><X size={18}/></button>
      </header>
      <div className="system-apps-tools">
        <input ref={search} type="search" aria-label="搜索应用名称" placeholder="搜索应用名称"
          value={query} onChange={event => setQuery(event.target.value)}/>
        <button className="button secondary" aria-label="刷新应用列表" onClick={() => void refresh()} disabled={loading}>
          {loading ? <LoaderCircle size={14} className="spin"/> : <RotateCcw size={14}/>}刷新
        </button>
      </div>
      {failure && <FailurePanel failure={failure} alert/>}
      <div className="system-apps-status" role="status">
        {loading ? '正在读取应用列表…' : snapshot && (needle ? `找到 ${apps.length} 个匹配的应用` : `共 ${apps.length} 个应用`)}
        {failure && snapshot && <span>下方显示上次成功读取的列表。</span>}
      </div>
      <div className="system-apps-list" aria-busy={loading}>
        {apps.length > 0 ? <ul aria-label="应用清单">{apps.map(app => <li key={app.id}>
          <button type="button" className="system-app-choice" disabled={loading||!!failure} onClick={()=>{dialog.current?.close();onSelect(app);}}>{app.name}<span aria-hidden="true">选择</span></button></li>)}</ul> :
          !loading && snapshot && <p>{needle ? '没有匹配的应用。试试输入应用名称的一部分。' : '开始菜单中没有可列出的应用。安装应用后可点“刷新”。'}</p>}
      </div>
    </dialog>
  </>;
}
