import {useEffect, useRef, useState} from 'react';
import {Maximize2, ShieldCheck, X} from 'lucide-react';
import {ActionTrail, ActivityHeader, activityFor, phaseLabel, type Activity, type BackgroundSummary} from './BackgroundActivity';
import {api, apiBlob, ApiError} from '../shared/api';
import {resolveRunStep} from './runLabels';
import {checkLabel, type InterfaceCheck} from '../desktop/interfaceCheck';
import {activeBackgroundApproval, type LiveBackgroundApproval, type Run} from './types';
import './background-evidence.css';
import '../desktop/desktop-review.css';

const STAGES = {
  observe: '观察窗口', reobserve: '重新观察窗口', refresh: '刷新动作前画面', action: '准备或执行动作',
  before_input: '派发前检查', dispatch: '向窗口发送输入', dispatch_receipt: '保存窗口投递回执', effect_observation: '读取动作后画面',
  effect_verification: '核验动作效果', ledger_commit: '保存动作结果',
};
const POINTS = {
  owner: '核对窗口归属', window_selection: '选择任务窗口', window_geometry: '核对窗口位置和尺寸',
  window_render: '读取窗口画面', hit_test: '定位点击接收窗口', target_rebind: '重新定位动作目标',
};
type FailureDiagnostic = {stage: keyof typeof STAGES; point?: keyof typeof POINTS};
type DispatchReceipt = {messages: {state: 'queued' | 'rejected' | 'unknown' | 'not_attempted'}[]};

function failureLocation({stage, point}: FailureDiagnostic) {
  return [STAGES[stage], point && POINTS[point]].filter(Boolean).join(' · ');
}

function queueSummary({messages}: DispatchReceipt) {
  const queued = messages.filter(message => message.state === 'queued').length;
  const detail = messages.some(message => message.state === 'rejected') ? '系统拒绝投递'
    : messages.some(message => message.state === 'unknown') ? '投递结果未明'
    : queued < messages.length ? '其余消息尚未投递' : '';
  return [`窗口消息已入队 ${queued}/${messages.length}`, detail].filter(Boolean).join(' · ');
}

export type ChildAction = {
  id: string;
  action: string;
  state: string;
  backend: string | null;
  verification: string | null;
  before_frame_id: string;
  after_frame_id: string | null;
  dispatch_receipt?: DispatchReceipt;
  failure_diagnostic?: FailureDiagnostic;
};
export type Evidence = {
  run_id: string;
  application_name?: string;
  activity?: Activity;
  readback_only?: boolean;
  observation_count?: number;
  recovery_count?: number;
  decision_source?: 'local' | 'controls' | 'combined' | 'screenshot';
  child_run_id: string | null;
  node_id: string;
  version: string;
  state: string;
  route: {state: string; backend: string; previous_backend: string | null};
  ledger_state: string | null;
  latest_frame_id: string | null;
  actions: ChildAction[];
  window_admission?: {state: keyof typeof WINDOW_ADMISSION; initial_surface?: 'owned_modal'};
  capture_status?: 'unavailable' | 'controls_incomplete';
  artifact_readback?: keyof typeof READBACK;
  interface_check?: InterfaceCheck;
  video_observation?: {state: 'unverified'} | {state: 'verified'; frame_id: string; frame_sha256: string; at_ms: number};
  decision_stop?: keyof typeof DECISION_STOPS;
  failure_diagnostic?: FailureDiagnostic;
  cleanup: {confirmed: boolean | null; worker_released: boolean | null; desktop_released: boolean | null;
    window_released?: boolean; root_process_released?: boolean; job_released?: boolean; launcher_released?: boolean} | null;
  publication: {
    state: string;
    target: string | null;
    backend: string | null;
    artifact: {size: number; sha256: string} | null;
  };
};
const STATES: Record<string, string> = {
  PREPARING: '准备中', RUNNING: '执行中', NEEDS_APPROVAL: '等待你的确认', SUCCEEDED: '已完成', FAILED: '未完成',
  VERIFIED: '效果已核对', UNKNOWN: '结果待核对', UNCONFIRMED: '尚未确认', DENIED: '已拒绝', REJECTED: '已拒绝',
  CONFLICT: '资源冲突', UNSUPPORTED: '能力不可用', CANCELLED: '已取消', BUDGET_EXCEEDED: '预算已用尽',
  NO_PROGRESS: '未检测到进展', MODEL_UNCONFIRMED: '模型请求未确认',
  BLOCKED: '无法继续', STOPPED: '已停止', IN_FLIGHT: '等待确认操作结果', CLEAR: '没有待核对的操作', NOT_STARTED: '未启动',
  PUBLISHED: '已保存到目标位置', WAITING_APPROVAL: '等待确认是否覆盖已有文件', NOT_PUBLISHED: '尚未保存到目标位置',
};
const ACTIONS: Record<string, string> = {click: '点击', open: '打开', press_key: '按键', type_text: '输入文本', scroll: '滚动',
  drag: '拖拽', key_combo: '组合快捷键'};
const SHORTCUTS = {select_all: '全选', undo: '撤销'};
const DIRECTIONS = {up: '上', down: '下', left: '左', right: '右'};
const BACKENDS: Record<string, string> = {background_cu: '后台 CU', local_chart: '专用图表'};
const LIVE = ['QUEUED', 'RUNNING', 'PAUSING', 'CANCELLING'];
const WINDOW_ADMISSION = {
  OBSERVING: '正在核对', MATCHED: '正在核对', CONFIRMED: '已确认',
  NO_VISIBLE_WINDOW: '后台未出现可用窗口', TASK_DOCUMENT_UNCONFIRMED: '未能确认已打开任务材料',
  AMBIGUOUS_TASK_WINDOWS: '发现多个匹配窗口', TASK_WINDOW_BLOCKED: '受到其他窗口阻挡',
  STARTUP_MODAL_BLOCKED: '启动对话框阻挡，尚未确认任务文档',
  STARTUP_DIALOG_VISIBLE: '应用显示了对话框，尚未确认任务文档',
  WINDOWS_CHANGING: '窗口状态仍在变化', OBSERVATION_TIMEOUT: '核对超时', OBSERVATION_INTERRUPTED: '核对中断',
};
const READBACK = {
  verified: '已核对关闭前后的暂存文件', not_observed: '尚未发现暂存文件', writing: '暂存文件仍在写入',
  invalid_format: '暂存文件未通过格式核验', changed_after_close: '关闭应用后文件发生变化',
  cleanup_unconfirmed: '等待核对应用回收', unconfirmed: '尚未确认暂存文件',
};
const DECISION_STOPS = {
  local_file_dialog: '系统文件对话框可能显示个人目录，本帧留在本机；尚未核实可用的本地保存操作',
  invalid_model_action: '视觉模型返回的动作与当前帧或可用操作不符，本步未发出输入',
  click_target_unavailable: '模型提供了窗内坐标，宿主未在该处观察到可核验的点击目标，本步在派发前停止',
  repeated_control_query: '同一帧上重复了相同的控件查询，执行已停止，本次查询未发出输入',
  unverified_frame: '宿主未能核实窗口控件，本帧未发送给视觉模型',
  target_unavailable: '执行 Agent 未定位到任务目标',
  method_unavailable: '执行 Agent 未找到可用操作',
  evidence_insufficient: '执行 Agent 尚未取得完成任务的证据',
  repeated_unavailable_method: '执行 Agent 在相同控件状态下再次选择了宿主已拒绝的方法，两次均未发出输入',
};
const STOP_SUMMARIES: Record<keyof typeof DECISION_STOPS,string> = {
  local_file_dialog:'应用打开了可能显示个人目录的文件对话框，截图留在本机。正在进行的保存尚未确认。',
  invalid_model_action:'系统无法核对模型提出的操作，这一步未向应用发送输入。',
  click_target_unavailable:'系统无法确认要点击的位置，这一步未向应用发送输入。',
  repeated_control_query:'反复查看窗口仍未找到可用操作，本次查看未向应用发送输入。',
  unverified_frame:'系统无法核实窗口内容，这张截图留在本机。',
  target_unavailable:'无法在窗口中找到任务需要的对象。',
  method_unavailable:'应用当前没有可用的任务操作。',
  evidence_insufficient:'还没有足够的信息确认任务完成。',
  repeated_unavailable_method:'系统再次遇到同一个不可用的操作，两次都未向应用发送输入。',
};

function statusLabel(state:string) {
  return Object.hasOwn(STATES,state) ? STATES[state] : '状态待确认';
}

function actionLabel(action:string) {
  return Object.hasOwn(ACTIONS,action) ? ACTIONS[action] : '应用操作';
}

function useEvidence(endpoint: string, live: boolean, runStatus: string, approval: string | undefined) {
  const [result, setResult] = useState<{endpoint: string; evidence: Evidence | null; unavailable?: boolean} | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      try {
        const evidence = await api<Evidence>(endpoint, undefined, controller.signal);
        if (!controller.signal.aborted) setResult({endpoint, evidence});
      } catch (error) {
        if (!controller.signal.aborted) setResult({endpoint, evidence: null, unavailable: !(error instanceof ApiError && error.status === 404)});
      } finally {
        if (live && !controller.signal.aborted) timer = setTimeout(() => void read(), 700);
      }
    };
    void read();
    return () => {controller.abort(); clearTimeout(timer);};
  }, [endpoint, live, runStatus, approval]);
  return result?.endpoint === endpoint ? result : null;
}

function useFrame(endpoint: string, frameId: string | null, retry = false, expectedHash?: string) {
  const path = frameId ? `${endpoint}/frames/${encodeURIComponent(frameId)}` : '';
  const [result, setResult] = useState<{path: string; expectedHash?: string; url: string | null; mismatch?: boolean} | null>(null);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    let objectUrl: string | undefined;
    let timer: ReturnType<typeof setTimeout>;
    const read = async () => {
      try {
        const blob = await apiBlob(path, controller.signal);
        if (expectedHash !== undefined) {
          const hash = await crypto.subtle.digest('SHA-256', await blob.arrayBuffer());
          const actual = Array.from(new Uint8Array(hash), value => value.toString(16).padStart(2,'0')).join('');
          if (actual !== expectedHash) {
            if (!controller.signal.aborted) setResult({path, expectedHash, url: null, mismatch: true});
            return;
          }
        }
        if (controller.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setResult({path, expectedHash, url: objectUrl});
      } catch {
        if (controller.signal.aborted) return;
        setResult({path, expectedHash, url: null});
        if (retry) timer = setTimeout(() => void read(), 700);
      }
    };
    void read();
    return () => {
      controller.abort();
      clearTimeout(timer);
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [path, retry, expectedHash]);
  return result?.path === path && result.expectedHash === expectedHash ? result : null;
}

function ActionDecision({runId, approval, frameVisible}: {runId: string; approval: LiveBackgroundApproval; frameVisible: boolean}) {
  const [state, setState] = useState<'idle' | 'sending' | 'sent'>('idle');
  const [error, setError] = useState('');
  const choices = useRef<Partial<Record<'allow' | 'deny', string>>>({});
  const {action, key, shortcut, x, y, characters, mode, direction, amount} = approval.action;
  const sharing = action === 'share_frame';
  const path = approval.pointer_path;
  const points = path ? `从 (${path.start.join(', ')}) 到 (${path.end.join(', ')})`
    : x !== undefined && y !== undefined ? `坐标 (${x}, ${y})` : '';
  const details = [key, shortcut && SHORTCUTS[shortcut], points,
    typeof characters === 'number' ? `${mode === 'replace' ? '替换为' : '输入'} ${characters} 个字符` : '',
    direction ? `向${DIRECTIONS[direction]}滚动 ${amount ?? 1} 格` : ''].filter(Boolean).join(' · ');
  const answer = async (allowed: boolean) => {
    const choice = allowed ? 'allow' : 'deny';
    const decisionId = choices.current[choice] ??= crypto.randomUUID();
    setState('sending');
    setError('');
    try {
      await api(`runs/${runId}/background/approval`, {
        version: approval.version, node_id: approval.node_id, child_run_id: approval.child_run_id,
        action_digest: approval.action_digest, allowed, decision_id: decisionId,
      });
      setState('sent');
    } catch (failure) {
      setError(failure instanceof ApiError && failure.status >= 400 && failure.status < 500 ? failure.failure.message :
        '暂时无法确认决定是否送达。请先查看运行状态，确认仍在等待处理。');
      setState('idle');
    }
  };
  return <div className="child-evidence-approval" aria-label={sharing ? '截图外发审批' : '界面动作审批'}>
    <section><strong><ShieldCheck size={14}/>{sharing ? '发送前，请确认截图只包含获准的任务材料。' :
      `拟执行${approval.action.mouse_button === 'right' ? '右键点击' : actionLabel(action)}${details ? ` · ${details}` : ''}`}</strong>
      <p>{sharing ? '允许后，这一张完整截图会发送给模型处理。如果看不清截图或发现个人信息，请拒绝。' :
        '允许后，系统会在截图对应的后台窗口执行这一次操作。请先核对操作目标。'}</p>
    </section>
    <div>
      <button className="button secondary" disabled={state !== 'idle'} onClick={() => void answer(false)}>{sharing ? '拒绝发送' : '拒绝此界面动作'}</button>
      <button className="button dark" disabled={state !== 'idle' || !frameVisible} onClick={() => void answer(true)}>{sharing ? '允许发送此截图' : '允许本次操作'}</button>
    </div>
    {state !== 'idle' && <span role="status">{state==='sending'?'正在提交决定…':'决定已提交，正在更新运行状态。'}</span>}
    {error && <span role="alert">{error}</span>}
  </div>;
}

function ApprovalReview({run, approval}: {run: Run; approval: LiveBackgroundApproval}) {
  const endpoint = `runs/${encodeURIComponent(run.run_id)}/background-evidence/${encodeURIComponent(approval.node_id)}`;
  const result = useEvidence(endpoint, true, run.status, approval.action_digest);
  const sharing = approval.action.action === 'share_frame';
  const image = useFrame(endpoint, approval.frame_id, true, sharing ? approval.action.frame_sha256 ?? '' : undefined);
  const [loaded, setLoaded] = useState('');
  const [dimensions, setDimensions] = useState<[number,number]>([0,0]);
  const [decodeFailed, setDecodeFailed] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const evidence = result?.evidence;
  const bound = evidence?.version === run.version && evidence.child_run_id === approval.child_run_id;
  const frameVisible = bound && Boolean(image?.url && loaded === image.url);
  const path = approval.pointer_path;
  const title = sharing ? '确认是否发送截图给模型' : '确认是否允许后台操作';
  const step=resolveRunStep(run,approval.node_id)?.label||'后台应用操作';
  const {x,y,effect_region:region} = approval.action;

  return <div className="background-approval-strip" role="region" aria-label="待审批操作">
    <span role="status"><ShieldCheck size={16}/> {sharing ? '发送截图需要确认' : '后台操作需要确认'} · {step}</span>
    <button className="button primary" type="button" onClick={() => dialog.current?.showModal()}>查看截图并决定</button>
    <dialog className="background-approval-dialog" ref={dialog} aria-label={title}>
      <div className="preview-dialog-heading">
        <div><h3>{title}</h3><p>{step}</p></div>
        <button className="icon-button" type="button" aria-label="稍后处理界面审批" onClick={() => dialog.current?.close()}><X size={20}/></button>
      </div>
      <div className="background-approval-frame">
        {bound && image?.url && <div className="background-approval-image">
          <img src={image.url} alt={sharing ? '待发送的后台窗口截图' : '待审批动作的后台窗口截图'} onLoad={event => {
            setDimensions([event.currentTarget.naturalWidth,event.currentTarget.naturalHeight]); setLoaded(image.url || '');
          }}
            onError={() => {setLoaded('');setDecodeFailed(true);}}/>
          {frameVisible && path && ([['起点', path.start], ['终点', path.end]] as const).map(([label, [x, y]]) =>
            <span key={label} className="background-drag-point" style={{left: `${100 * x / path.width}%`, top: `${100 * y / path.height}%`}}>
              {label}
            </span>)}
          {frameVisible && dimensions[0] > 0 && approval.action.action === 'click' && x !== undefined && y !== undefined &&
            <span className="background-click-point" aria-label="点击位置" style={{left:`${100*x/dimensions[0]}%`,top:`${100*y/dimensions[1]}%`}}/>}
          {frameVisible && dimensions[0] > 0 && region && <span className="background-effect-region" aria-label="预期变化区域" style={{
            left:`${100*region[0]/dimensions[0]}%`,top:`${100*region[1]/dimensions[1]}%`,
            width:`${100*region[2]/dimensions[0]}%`,height:`${100*region[3]/dimensions[1]}%`}}/>}
        </div>}
        {!frameVisible && <p role="status">{image?.mismatch ? '读取到的截图与待发送的截图不一致，请拒绝发送。' : decodeFailed ? '截图无法显示，暂不能允许这次请求。' : image?.url === null
          ? '截图暂不可用，正在重新读取。' : '正在核对截图是否属于这次请求…'}</p>}
      </div>
      <details className="child-evidence-details"><summary>技术详情</summary>
        <p>执行步骤 <code>{approval.node_id}</code> · 截图标识 <code>{approval.frame_id}</code></p>
      </details>
      <ActionDecision runId={run.run_id} approval={approval} frameVisible={frameVisible}/>
    </dialog>
  </div>;
}

export function BackgroundApproval({run}: {run: Run}) {
  const approval = activeBackgroundApproval(run);
  return approval ? <ApprovalReview key={`${run.run_id}:${approval.child_run_id}:${approval.action_digest}`} run={run} approval={approval}/> : null;
}

type SummarySink = (summary:BackgroundSummary)=>void;
function NodeEvidence({run, nodeId, onActivity}: {run: Run; nodeId: string; onActivity:SummarySink}) {
  const endpoint = `runs/${encodeURIComponent(run.run_id)}/background-evidence/${encodeURIComponent(nodeId)}`;
  const live = LIVE.includes(run.status);
  const result = useEvidence(endpoint, live, run.status, run.live_approval?.action_digest);
  const snapshot = result?.evidence;
  const approval = activeBackgroundApproval(run);
  const evidence = snapshot && snapshot.run_id===run.run_id && snapshot.version===run.version
    && snapshot.node_id===nodeId && (!approval || approval.child_run_id===snapshot.child_run_id) ? snapshot : null;
  const [choice, chooseFrame] = useState<string | null>(null);
  const video = evidence?.video_observation;
  const selectedFrame = choice && ((video?.state === 'verified' && video.frame_id === choice) ||
    evidence?.actions.some(action=>action.before_frame_id===choice||action.after_frame_id===choice)) ? choice : null;
  const frameId = selectedFrame || evidence?.latest_frame_id || null;
  const historical = !!selectedFrame && selectedFrame !== evidence?.latest_frame_id;
  const expectedHash = video?.state === 'verified' && video.frame_id === frameId ? video.frame_sha256 : undefined;
  const image = useFrame(endpoint, frameId, false, expectedHash);
  const [decodeFailed, setDecodeFailed] = useState('');
  const imageUrl = image?.url && image.url !== decodeFailed ? image.url : null;
  const dialog = useRef<HTMLDialogElement>(null);
  const caption = '后台窗口截图';
  const heading = evidence && !evidence.child_run_id ? '结果文件核验' : '后台应用记录';
  const admissionState = evidence?.window_admission?.state;
  const checkingWindow = admissionState === 'OBSERVING' || admissionState === 'MATCHED';
  const confirmedWindow = admissionState === 'CONFIRMED';
  const admittedWithDialog = confirmedWindow && evidence?.window_admission?.initial_surface === 'owned_modal';
  const windowStatus = admissionState && Object.hasOwn(WINDOW_ADMISSION, admissionState)
    ? checkingWindow && !live ? '尚未确认' : WINDOW_ADMISSION[admissionState] : null;
  const cleanup = evidence?.cleanup;
  const resources = cleanup ? ([
    ['应用窗口', cleanup.window_released], ['应用主进程', cleanup.root_process_released], ['任务进程组', cleanup.job_released],
    ['启动器', cleanup.launcher_released],
    ['工作进程', cleanup.worker_released], ['私有桌面', cleanup.desktop_released],
  ] as const).filter(([, released]) => released !== undefined) : [];
  const resourceState = (confirmed?: boolean | null) => confirmed == null ? '待确认' : confirmed ? '已确认' : '未确认';
  const incompleteCleanup = cleanup?.confirmed === false || resources.some(([,released])=>released===false);
  const publication = evidence?.publication;
  const terminalReadback = evidence?.readback_only ?? !!evidence?.interface_check;
  const phase = evidence && activityFor(evidence, approval?.node_id===nodeId);
  const app = evidence?.application_name;
  const readback = evidence?.readback_only;
  const available = !!evidence;
  useEffect(()=>{
    if(!result)return;
    onActivity({runId:run.run_id,version:run.version,nodeId,app,readback,
      phase:available ? phaseLabel(phase||undefined) : undefined});
  },[onActivity,run.run_id,run.version,nodeId,app,readback,phase,available,!!result]);
  const publicationState = publication && !terminalReadback && (publication.state !== 'NOT_PUBLISHED' || publication.artifact) ? publication.state : null;

  const pinned = selectedFrame && evidence?.actions.find(item =>
    item.before_frame_id===selectedFrame || item.after_frame_id===selectedFrame);
  const frameLabel = pinned ? (pinned.before_frame_id===selectedFrame?'操作前截图':'操作后截图')
    : selectedFrame?'核验截图':'最近截图';
  return <section className="desktop-preview child-evidence" data-testid="background-evidence" aria-label={heading}>
    {evidence && <ActivityHeader evidence={evidence} approving={approval?.node_id===nodeId}
      heading={resolveRunStep(run,nodeId)?.label||heading}
      fallback={evidence.state==='SUCCEEDED'?'窗口操作已结束':statusLabel(evidence.state)}/>}
    {frameId && <>
      {imageUrl ? <>
        <button className="desktop-preview-image" aria-haspopup="dialog" aria-label={`放大${caption}`} onClick={() => dialog.current?.showModal()}>
          <img src={imageUrl} alt={caption} onError={()=>{dialog.current?.close();setDecodeFailed(imageUrl);}} data-testid="background-evidence-image"/>
          <span><Maximize2 size={13}/>放大截图</span>
        </button>
        <dialog ref={dialog} className="preview-dialog desktop-inspection-dialog" aria-label={caption}>
          <div className="preview-dialog-heading"><h3>{caption}</h3><button className="icon-button" aria-label="关闭后台截图" onClick={() => dialog.current?.close()}><X size={20}/></button></div>
          <img src={imageUrl} alt={caption}/>
        </dialog>
      </> : <div className="desktop-preview-placeholder" role="status">{image?.mismatch ? '截图与核验记录不一致，请勿用这张图确认结果。' : image ? '截图暂不可用。可查看下方的执行结果和操作记录。' : '正在加载后台截图…'}</div>}
      <div className="desktop-preview-caption"><span>{frameLabel}{historical?' · 历史画面':''}</span>
        {selectedFrame && evidence?.latest_frame_id && <button type="button" className="preview-expand"
          onClick={() => chooseFrame(null)}>返回最新画面</button>}
      </div>
    </>}
    {evidence ? <>
      <div className="child-evidence-outcome" role="status">
        {video && (image?.mismatch ? <span data-state="UNCONFIRMED">视频内容需要重新核对</span> : video.state === 'verified' ? <span data-state="VERIFIED">
            已核对视频第 {video.at_ms / 1000} 秒的画面
            <button className="preview-expand" onClick={() => chooseFrame(video.frame_id)}>查看核验截图</button>
          </span> : <span data-state="UNCONFIRMED">
            {evidence.latest_frame_id ? '窗口已取得，视频内容尚未核验' : confirmedWindow ? '已识别任务窗口，尚未取得窗口截图' : live ? '等待取得任务窗口，视频内容尚未核验' : '未取得任务窗口，视频内容尚未核验'}
          </span>)}
        {windowStatus && (!confirmedWindow || !frameId) && <span data-state={confirmedWindow || checkingWindow && live ? undefined : 'UNCONFIRMED'}>
          任务窗口 · {windowStatus}
        </span>}
        {publicationState && <span data-state={publicationState}>结果文件 · {statusLabel(publicationState)}</span>}
        {publicationState && publication?.target && <span>目标位置 {publication.target}</span>}
        {evidence.interface_check ? <span data-state={phase==='complete'?'VERIFIED':undefined}>
          {phase==='complete'?'':'核验条件 · '}{checkLabel(evidence.interface_check)}
        </span> : terminalReadback && phase==='complete' && <span data-state="VERIFIED">已核对任务结束时的结果</span>}
        {evidence.ledger_state === 'UNKNOWN' && <span data-state="UNKNOWN">有操作的效果尚未确认。请核对截图及结果文件，确认前不要重复操作。</span>}
        {evidence.capture_status === 'unavailable' && <span data-state="UNCONFIRMED">无法读取已确认的任务窗口画面。</span>}
        {evidence.capture_status === 'controls_incomplete' && <span data-state="UNCONFIRMED">已取得截图，系统只读到了部分窗口内容。</span>}
        {evidence.decision_stop && <span data-state="UNCONFIRMED">{STOP_SUMMARIES[evidence.decision_stop]}</span>}
        {evidence.artifact_readback && evidence.artifact_readback !== 'verified' &&
          <span data-state="UNCONFIRMED">{READBACK[evidence.artifact_readback]}</span>}
        {incompleteCleanup && <span data-state="UNCONFIRMED">尚未确认后台应用已完全关闭。请查看技术详情中的关闭记录。</span>}
      </div>
      <ActionTrail items={evidence.actions} selected={selectedFrame} label={actionLabel} choose={chooseFrame}/>
      <details className="child-evidence-details">
        <summary>技术详情</summary>
        <dl className="child-evidence-summary">
          <div><dt>执行步骤</dt><dd><code>{nodeId}</code></dd></div>
          {evidence.child_run_id && <div><dt>子运行</dt><dd><code>{evidence.child_run_id}</code></dd></div>}
          {frameId && <div><dt>截图 ID</dt><dd><code>{frameId}</code></dd></div>}
          <div><dt>执行路线</dt><dd>{evidence.route.previous_backend && <>{BACKENDS[evidence.route.previous_backend] || evidence.route.previous_backend} → </>}{BACKENDS[evidence.route.backend] || evidence.route.backend} · {statusLabel(evidence.route.state)}</dd></div>
          {evidence.ledger_state && <div><dt>动作账本</dt><dd>{statusLabel(evidence.ledger_state)}</dd></div>}
          {windowStatus && <div><dt>任务窗口</dt><dd>{windowStatus}</dd></div>}
          {admittedWithDialog && <div><dt>初始画面</dt><dd>任务窗口所属的对话框</dd></div>}
          {evidence.artifact_readback && <div><dt>暂存文件核验</dt><dd>{READBACK[evidence.artifact_readback]}</dd></div>}
          {cleanup && <div><dt>关闭记录</dt><dd>应用清理 {resourceState(cleanup.confirmed)}
            {resources.map(([label, released]) => ` · ${label} ${resourceState(released)}`).join('')}
          </dd></div>}
          {evidence.decision_stop && <div><dt>停止原因</dt><dd>{DECISION_STOPS[evidence.decision_stop]}</dd></div>}
          {evidence.failure_diagnostic && <div><dt>停止位置</dt><dd>{failureLocation(evidence.failure_diagnostic)}</dd></div>}
          {!terminalReadback && <div><dt>产物发布</dt><dd>{statusLabel(evidence.publication.state)} · <code>{evidence.publication.target}</code>{evidence.publication.backend && <> · <code>{evidence.publication.backend}</code></>}</dd></div>}
          {evidence.publication.artifact && <div><dt>{terminalReadback ? '终态核验记录' : '产物核验'}</dt><dd>已核验 · {evidence.publication.artifact.size} B · <code>{evidence.publication.artifact.sha256}</code></dd></div>}
        </dl>
      {!!evidence.actions.length &&
        <ol className="child-evidence-actions" aria-label="后台操作记录">
          {evidence.actions.map(action => <li key={action.id}>
            <strong>{actionLabel(action.action)}</strong><span>{statusLabel(action.state)}</span>
            {action.verification === 'list_navigation_verified' && <span>已确认打开目标</span>}
            <details><summary>操作技术详情</summary><dl className="child-evidence-summary">
              <div><dt>操作编号</dt><dd><code>{action.id}</code></dd></div>
              {action.backend && <div><dt>执行方式</dt><dd><code>{action.backend}</code></dd></div>}
              {action.dispatch_receipt && <div><dt>投递回执</dt><dd>{queueSummary(action.dispatch_receipt)}</dd></div>}
              {action.failure_diagnostic && <div><dt>停止位置</dt><dd>{failureLocation(action.failure_diagnostic)}</dd></div>}
              {action.verification && <div><dt>核验记录</dt><dd><code>{action.verification}</code></dd></div>}
            </dl></details>
          </li>)}
        </ol>}
      </details>
    </> : <p className="desktop-preview-caption" role="status">{result?.unavailable || snapshot ? '暂时无法核对后台记录。请先查看当前运行状态。' :
      !result ? '正在读取后台记录…' : live ? '后台应用开始操作后，记录会显示在这里。' : '这一步没有可查看的后台操作记录。'}</p>}
  </section>;
}

export default function BackgroundEvidence({run,nodeId,onActivity}: {run:Run;nodeId?:string;onActivity:SummarySink}) {
  const nodes = run.workflow?.nodes.filter(node => node.tool === 'app.background_artifact') || [];
  const approval = activeBackgroundApproval(run);
  const [pinned,setPinned]=useState('');
  const relevant=nodes.filter(item=>item.id===approval?.node_id ||
    (run.nodes[item.id] && !['PENDING','BLOCKED','QUEUED','SKIPPED'].includes(run.nodes[item.id])));
  const active=relevant.find(item=>item.id===approval?.node_id)
    || relevant.find(item=>run.nodes[item.id]==='RUNNING')
    || relevant.find(item=>item.id===run.failure?.node_id)
    || relevant.find(item=>item.id===nodeId) || relevant.at(-1);
  const node=(!approval && relevant.find(item=>item.id===pinned))||active;
  if(!node)return null;
  return <div className="cu-inspector">
    {relevant.length>1&&!approval&&<label className="cu-step-picker">
      后台步骤<select value={pinned===node.id?pinned:''} onChange={event=>setPinned(event.target.value)}>
        <option value="">{LIVE.includes(run.status)?'跟随当前步骤':'自动定位'} · {resolveRunStep(run,active?.id)?.label||'后台操作'}</option>
        {relevant.map(item=><option key={item.id} value={item.id}>
          {resolveRunStep(run,item.id)?.label||'后台操作'} · {statusLabel(run.nodes[item.id])}
        </option>)}
      </select>
    </label>}
    <NodeEvidence key={`${run.run_id}:${run.version}:${node.id}`} run={run} nodeId={node.id} onActivity={onActivity}/>
  </div>;
}
