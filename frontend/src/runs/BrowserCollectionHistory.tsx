import {useEffect, useRef, useState} from 'react';
import {Maximize2, X} from 'lucide-react';
import {api, apiBlob, apiDownload} from '../shared/api';
import {isGoalNode, workflowNodeTitle} from '../workflows/legacy/types';
import {resolveRunStep} from './runLabels';
import type {BrowserNetwork,Run} from './types';
import './browser-collection-history.css';

type Bounds = [number, number, number, number];

export function PartialSampleDownload({runId,step}: {runId:string;step:string}) {
  const [pending,setPending]=useState(false);
  const [error,setError]=useState('');
  const download=async()=>{
    setPending(true);
    setError('');
    try{
      await apiDownload(`runs/${encodeURIComponent(runId)}/partial-sample?node_id=${encodeURIComponent(step)}`,
                        '已核验样本.json');
    }catch{
      setError('暂时无法下载样本，请刷新运行记录后再试。');
    }finally{setPending(false);}
  };
  return <div>
    <button className="button secondary" type="button" disabled={pending} onClick={()=>void download()}>下载已核验样本</button>
    {error&&<p role="alert">{error}</p>}
  </div>;
}
type Control = {id: string; role: string; label: string; href?: string; blocked?: string; bounds?: Bounds; active?: boolean;
  placeholder?:string;query_input?:boolean;query_filled?:boolean;focused?:boolean;query_trigger?:boolean};
type Observation = {url: string | null; frame_id?: string | null; frame?: {sha256: string; width: number; height: number};network?:BrowserNetwork};
type Action = {action: string; target?: string; direction?: string; amount?: number; target_unverified?: boolean};
type Status = 'pending' | 'observed' | 'no_action' | 'terminal' | 'failed' | 'unknown' | 'stopped';
export type BrowserHistoryTurn = {
  turn: number;
  time: string;
  kind: 'open' | 'decision' | 'close';
  model_turn?: number;
  decision_source?: 'host' | 'model';
  observation?: Observation & {controls?: Control[]; tabs?: Control[]};
  decision?: {kind: string; action?: Action; target?: Control};
  result: {status: Status; phase?: 'open' | 'decision' | 'action' | 'close'; after?: Observation; outcome?: 'observed' | 'stale';
    evidence?: 'navigation' | 'document' | 'tab' | 'pixels' | 'input'; url_changed?: boolean; code?: string;
    progress?:boolean;submitted_query?:boolean;query_filled?:boolean;http_status?:number;
    wait_condition?:'visible_text'|'page_change';wait_outcome?:'matched'|'changed'|'resample'|'timeout'};
};
export type BrowserHistoryPage = {turns: BrowserHistoryTurn[]; next_after: number | null};

const LIVE = ['QUEUED', 'RUNNING', 'PAUSING', 'CANCELLING'];
const ACTIONS: Record<string, string> = {click: '点击', search: '搜索', fill_query:'输入授权关键词',press_enter:'按 Enter 提交',
  switch_tab: '切换标签页', scroll: '滚动', back: '返回', wait: '等待'};
const DECISIONS: Record<string, string> = {act: '操作页面', record: '记录条目', capture: '保存页面', skip: '跳过页面', finish: '结束采集', blocked: '报告阻碍', invalid: '无效决策'};
const DIRECTIONS: Record<string, string> = {up: '向上', down: '向下', left: '向左', right: '向右'};
const EVIDENCE = {navigation: '导航', document: '页面内容变化', tab: '标签页变化', pixels: '画面变化', input:'关键词读回一致'};
const STATUS: Record<Status, string> = {pending: '等待结果', observed: '已观察到结果', no_action: '未执行界面动作',
  terminal: '已结束', failed: '失败', unknown: '结果未知', stopped: '已停止'};

function label(value: string, labels: Record<string, string>) {
  return Object.hasOwn(labels, value) ? labels[value] : value;
}

function HistoryFrame({path, observation, caption, bounds}: {
  path: string; observation: Observation; caption: string; bounds?: Bounds;
}) {
  const [image, setImage] = useState<string | null>();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const controller = new AbortController();
    let url: string | undefined;
    void apiBlob(path, controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setImage(url);
    }).catch(() => {if (!controller.signal.aborted) setImage(null);});
    return () => {controller.abort(); if (url) URL.revokeObjectURL(url);};
  }, [path]);

  const frame = observation.frame;
  const mark = frame && bounds && bounds[0] < frame.width && bounds[1] < frame.height ? {
    left: `${100 * bounds[0] / frame.width}%`, top: `${100 * bounds[1] / frame.height}%`,
    width: `${100 * Math.min(bounds[2], frame.width - bounds[0]) / frame.width}%`,
    height: `${100 * Math.min(bounds[3], frame.height - bounds[1]) / frame.height}%`,
  } : null;
  const screenshot = () => <span className="browser-history-picture">
    {image && <img src={image} alt={caption} width={frame?.width} height={frame?.height}
      onError={() => {dialog.current?.close(); setImage(null);}}/>}
    {mark && <span className="browser-history-target" style={mark} aria-hidden="true"/>}
  </span>;
  return <>
    {image ? <button type="button" className="browser-history-thumbnail" aria-label={`放大${caption}`}
      onClick={() => dialog.current?.showModal()}>{screenshot()}<span><Maximize2 size={13} aria-hidden="true"/>查看大图</span></button>
      : <p role="status">{image === null ? '截图暂不可用' : '正在载入截图…'}</p>}
    <dialog className="browser-history-dialog" aria-label={caption} ref={dialog}>
      <div className="preview-dialog-heading"><div><h3>{caption}</h3><p>{observation.url}</p></div>
        <button type="button" className="icon-button" aria-label="关闭截图" onClick={() => dialog.current?.close()}><X size={18} aria-hidden="true"/></button>
      </div>
      <div className="browser-history-full-image">{screenshot()}</div>
    </dialog>
  </>;
}

function ControlInfo({control}: {control: Control}) {
  return <>
    <strong>{control.label || control.placeholder || (control.role === 'tab' ? '标签页' : '无标签')}</strong> <code>{control.id}</code> <code>{control.role}</code>
    {control.active && <span> · 当前标签页</span>}
    {control.query_input && <span> · 可输入关键词</span>}
    {control.query_trigger && <span> · 搜索提交控件</span>}
    {control.focused && <span> · 获得焦点</span>}
    {control.query_filled && <span> · 关键词读回一致</span>}
    {control.blocked && <span> · 受限 <code>{control.blocked}</code></span>}
    {control.href && <code className="browser-history-url">{control.href}</code>}
  </>;
}

function TurnDetails({turn, frameEndpoint, live}: {turn: BrowserHistoryTurn; frameEndpoint: (id: string) => string; live: boolean}) {
  const [open, setOpen] = useState(false);
  const {decision, observation, result} = turn;
  const action = decision?.action;
  const selected = decision?.target;
  const after = result.after;
  const controls = [...observation?.controls ?? [], ...observation?.tabs ?? []];
  const host = turn.decision_source === 'host';
  const heading = turn.kind === 'open' ? '打开网页' : turn.kind === 'close' ? '关闭浏览器'
    : [host && '执行器', decision ? label(decision.kind, DECISIONS) : host ? '准备操作' : '模型决策', action && label(action.action, ACTIONS), selected?.label].filter(Boolean).join(' · ');
  const details = [action?.direction && label(action.direction, DIRECTIONS), typeof action?.amount === 'number' && `${action.amount} 格`].filter(Boolean).join(' ');
  const status = result.outcome === 'stale' ? '观察已过期'
    : result.status === 'pending' && !live ? '结果尚未确认'
    : result.status === 'pending' && result.phase === 'decision' ? (host ? '准备操作' : '等待模型决策') : STATUS[result.status];
  const outcome = [result.outcome === 'stale' ? '页面已变化，原观察失效' : result.evidence && EVIDENCE[result.evidence],
    result.url_changed && '页面地址已变化', result.submitted_query&&'已触发搜索提交', result.progress===false&&'本次操作未推进任务',
    result.query_filled&&result.evidence!=='input'&&'关键词仍与授权值一致',
    result.wait_condition==='visible_text'&&'等待指定文字',result.wait_condition==='page_change'&&'等待页面变化',
    result.wait_outcome&&({matched:'已观察到指定文字',changed:'页面状态已变化',resample:'重新观察页面',timeout:'等待时间内条件未满足'}[result.wait_outcome])].filter(Boolean).join(' · ');
  const opening = turn.kind === 'open';
  const frames = [
    {caption: '操作前截图', observation: opening ? undefined : observation, bounds: selected?.bounds},
    {caption: opening ? '打开后截图' : '操作后截图', observation: after, bounds: undefined},
  ];

  return <li className="browser-history-turn"><details onToggle={event => setOpen(event.currentTarget.open)}>
    <summary><span className="browser-history-turn-heading">
      <strong>{turn.turn}. {heading}</strong><span className="browser-history-status" data-status={result.status}>{status}</span>
    </span></summary>
    {open && <div className="browser-history-turn-body">
      <p className="browser-history-turn-time"><time dateTime={turn.time} title={turn.time}>{new Date(turn.time).toLocaleTimeString()}</time>
        {turn.model_turn !== undefined && ` · 第 ${turn.model_turn} 次模型决策`}</p>
      <dl className="browser-history-fields">
        {observation && <div><dt>{opening ? '获准入口' : '操作前地址'}</dt><dd><code>{observation.url ?? '未记录'}</code></dd></div>}
        {after && <div><dt>{opening ? '实际到达地址' : '操作后地址'}</dt><dd><code>{after.url ?? '未记录'}</code></dd></div>}
        {action && <div><dt>所选操作</dt><dd>{label(action.action, ACTIONS)}{details && ` · ${details}`}</dd></div>}
        {selected ? <div><dt>所选控件</dt><dd><ControlInfo control={selected}/></dd></div>
          : action?.target_unverified && <div><dt>所选控件</dt><dd>{host ? '未核实执行器所选的控件' : '未核实模型所选的控件'}</dd></div>}
        {(outcome || result.code) && <div><dt>结果详情</dt><dd>
          {outcome}
          {result.url_changed && observation?.url === after?.url && <small className="browser-history-url">历史地址省略查询参数和片段。</small>}
          {result.code && <code className="browser-history-url">{result.code}</code>}
          {result.http_status !== undefined && <code className="browser-history-url">HTTP {result.http_status}</code>}
        </dd></div>}
        {after?.network&&<div><dt>当前会话资源请求</dt><dd>
          已获准 {Object.values(after.network.accepted??{}).reduce((sum,count)=>sum+count,0)} 次 ·
          已拒绝 {Object.values(after.network.refused??{}).reduce((sum,count)=>sum+count,0)} 次
          {after.network.bytes!==undefined&&` · ${after.network.bytes.toLocaleString()} 字节`}
        </dd></div>}
      </dl>
      {(observation?.controls || observation?.tabs) && <details className="browser-history-controls">
        <summary>{host ? '执行器观察的控件' : '发送给模型的控件'}（{controls.length}）</summary>
        {controls.length ? <ul>{controls.map(control => <li key={control.id}
          data-selected={control.id === selected?.id || undefined}><ControlInfo control={control}/></li>)}</ul>
          : <p>{host ? '当前帧未发现可操作控件。' : '本次观察未向模型提供控件。'}</p>}
      </details>}
      {frames.map(({caption, observation: frame, bounds}) => frame && <figure key={caption}>
        <figcaption>{caption}</figcaption>
        {frame.frame ? <HistoryFrame key={frame.frame.sha256} path={frameEndpoint(frame.frame.sha256)} observation={frame} caption={caption} bounds={bounds}/>
          : <p>没有已保存的截图</p>}
      </figure>)}
    </div>}
  </details></li>;
}

function HistoryList({run, nodeId}: {run: Run; nodeId: string}) {
  const endpoint = `runs/${encodeURIComponent(run.run_id)}/cu-history`;
  const query = `node_id=${encodeURIComponent(nodeId)}`;
  const live = LIVE.includes(run.status);
  const [page, setPage] = useState<BrowserHistoryPage | null>(null);
  const [loading, setLoading] = useState(false);
  const [failed, setFailed] = useState(false);
  const [request, setRequest] = useState(0);
  const latest = useRef<{page: BrowserHistoryPage; after: number} | null>(null);
  const nextRequest = useRef<number | undefined>(undefined);

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      const current = latest.current;
      const lastTurn = current?.page.turns.at(-1)?.turn ?? 1;
      const after = nextRequest.current ?? (current?.page.next_after != null ? current.after : Math.max(0, lastTurn - 1));
      try {
        const response = await api<BrowserHistoryPage>(`${endpoint}?${query}&after=${after}`, undefined, controller.signal);
        if (controller.signal.aborted) return;
        const turns = [...(current?.page.turns.filter(turn => turn.turn <= after) ?? []), ...response.turns];
        const combined = {...response, turns};
        latest.current = {page: combined, after};
        nextRequest.current = undefined;
        setPage(combined);
        setFailed(false);
      } catch {
        if (!controller.signal.aborted) setFailed(true);
      } finally {
        if (!controller.signal.aborted) {
          setLoading(false);
          if (live && latest.current?.page.next_after == null) timer = setTimeout(() => void read(), 1600);
        }
      }
    };
    void read();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [endpoint, query, request, live, run.status]);

  function load(after?: number) {
    nextRequest.current = after;
    setLoading(true);
    setRequest(value => value + 1);
  }

  return <div className="browser-history-content">
    {!page && !failed && <p role="status">正在载入界面操作历史…</p>}
    {failed && <p role="status" className="browser-history-error">界面操作历史暂不可用。</p>}
    {page && !page.turns.length && !failed && <p role="status">{live ? '等待已记录的界面操作…'
      : run.browser_collection_progress?.[nodeId] ? '此运行仅有采集汇总。' : '此节点没有已保存的界面操作。'}</p>}
    {!!page?.turns.length && <ol aria-label="按时间排列的界面操作">
      {page.turns.map(turn => <TurnDetails key={turn.turn} turn={turn} live={live}
        frameEndpoint={id => `${endpoint}/frames/${encodeURIComponent(id)}?${query}`}/>)}
    </ol>}
    {!failed && page?.next_after != null && <button type="button" className="button secondary" disabled={loading}
      onClick={() => load(page.next_after!)}>加载更多操作</button>}
    {failed && <button type="button" className="button secondary" disabled={loading} onClick={() => load(nextRequest.current)}>重新载入</button>}
  </div>;
}

function NodeHistory({run, nodeId, name, visible}: {run: Run; nodeId: string; name: string; visible: boolean}) {
  const [open, setOpen] = useState(false);
  return <details className="browser-history" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>界面操作历史 <span>{name}</span></summary>
    {open && visible && <HistoryList run={run} nodeId={nodeId}/>}
  </details>;
}

export default function BrowserCollectionHistory({run, visible}: {run: Run; visible: boolean}) {
  const nodes = new Map(Object.keys(run.browser_collection_progress ?? {}).map(id => [id, '网页采集']));
  for (const node of run.workflow?.nodes ?? []) {
    if (!isGoalNode(node) && (node.tool === 'browser.collect' || node.tool === 'browser.collect_pages')) nodes.set(node.id, workflowNodeTitle(node));
  }
  return <>{Array.from(nodes, ([id,name],index) => <NodeHistory key={`${run.run_id}:${id}`} run={run} nodeId={id}
    name={resolveRunStep(run,id)?.label||(nodes.size>1?`${name} ${index+1}`:name)} visible={visible}/>)}</>;
}
