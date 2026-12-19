import {useEffect, useId, useLayoutEffect, useRef, useState} from 'react';
import {AppWindow, Check, Plus, X} from 'lucide-react';
import {api} from '../shared/api';
import {errorFailure, type Failure} from '../shared/failures';
import FailurePanel from '../shared/FailurePanel';
import WorkspaceFileField from '../workspace/WorkspaceFileField';
import type {WorkspaceFileInput} from '../workspace/fileReference';
import type {PurposeCapability} from '../workflows/purpose/types';
import {checkLabel, checkStates, controlRoles, type InterfaceCheck} from './interfaceCheck';
import './desktop-environments.css';

type InstalledApplication = {id: string; name: string};
type EnvironmentStatus = 'missing' | 'authorized' | 'verified';
type Environment = {id: string; name: string; inputs: string[]; format: string; status: EnvironmentStatus;
  interface_check?: InterfaceCheck};
type EnvironmentSnapshot = {computer: PurposeCapability[]; managed: Environment[]};
type Registration = EnvironmentSnapshot & {selected: string; sources: WorkspaceFileInput[]};
type CheckSource = {path: string} & ({state: 'ready'; source: WorkspaceFileInput} | {state: 'unavailable'});
type ApplicationCheck = {
  name?: string;
  executable?: string;
  model_configured: boolean;
  sources: CheckSource[];
} & ({state: 'ready'; application_digest: string} |
  {state: 'in_use' | 'office' | 'changed' | 'unsupported' | 'unavailable' | 'runtime_missing'});
type CheckState = {result: ApplicationCheck} | {failure: Failure};
type Material = {id: number; value?: WorkspaceFileInput};

const formats = ['txt', 'csv', 'xlsx', 'png', 'jpeg', 'json', 'pdf', 'docx', 'zip'];
const statusLabel: Record<EnvironmentStatus, string> = {
  missing: '应用启动文件已找不到',
  authorized: '已授权，待首次运行核验',
  verified: '曾成功运行',
};
const checkLabels: Record<ApplicationCheck['state'], string> = {
  ready: '启动文件已核对，应用当前未运行。',
  in_use: '应用正在运行。请保存现有工作并关闭该应用，再重新检查。',
  office: '请使用节点库中对应的 Office 操作。',
  changed: '启动文件已移动或变化。请在上方重新选择应用并授权。',
  unsupported: '无法核对此应用的启动文件。请选择开始菜单中可直接启动的另一款应用。',
  unavailable: '暂时无法核对本机应用。请确认应用仍已安装后重试。',
  runtime_missing: '缺少后台操作组件。请在 Windows 项目目录运行 scripts/bootstrap.ps1，重启工作台后再检查。',
};

function CheckResult({check}: {check: ApplicationCheck}) {
  return <div className="desktop-check-result" role="status" data-ready={check.state === 'ready'}>
    <strong>{checkLabels[check.state]}</strong>
    {check.executable && <small>启动文件 <span>{check.executable}</span></small>}
    {check.model_configured
      ? <small>已读取到执行模型配置。</small>
      : <small className="missing-computer-model">执行模型尚未配置，可以先保存授权。DeepSeek 规划与后台视觉执行需分别配置。</small>}
  </div>;
}

function materialProblems(materials: Material[]) {
  const paths = new Set<string>();
  let firstSuffix: string | undefined;
  const problems = new Map<number, string>();
  for (const {id, value} of materials) {
    if (!value) continue;
    const path = value.path.toLowerCase();
    if (paths.has(path)) {
      problems.set(id, '这份文件已选择。请移除此行或选择另一份文件。');
      continue;
    }
    paths.add(path);
    const name = path.split('/').at(-1) || '';
    const suffix = /^.+\.[a-z0-9]{1,12}$/.test(name) ? name.slice(name.lastIndexOf('.')) : '';
    if (!suffix) {
      problems.set(id, '请选择带有文件扩展名的测试文件，例如 .txt 或 .csv。');
      continue;
    }
    if (firstSuffix && firstSuffix !== suffix) {
      problems.set(id, '文件格式不一致。请换成与第一份文件扩展名相同的测试文件。');
      continue;
    }
    firstSuffix ??= suffix;
  }
  return problems;
}

export default function DesktopEnvironmentDialog({onClose, onCatalog, onSelected, initialApplication, fromLibrary}: {
  onClose: () => void;
  onCatalog: (capabilities: PurposeCapability[]) => void;
  onSelected?: (capability: PurposeCapability, source?: WorkspaceFileInput, replaceFile?: boolean) => void;
  initialApplication?: string;
  fromLibrary?: boolean;
}) {
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  const sequence = useRef(1);
  const applicationRequest = useRef<AbortController | null>(null);
  const savedRequest = useRef<AbortController | null>(null);
  const [applications, setApplications] = useState<InstalledApplication[]>([]);
  const [snapshot, setSnapshot] = useState<EnvironmentSnapshot>({computer: [], managed: []});
  const [query, setQuery] = useState('');
  const [application, setApplication] = useState(initialApplication || '');
  const [format, setFormat] = useState('');
  const [checkOnly, setCheckOnly] = useState(false);
  const [controlName, setControlName] = useState('');
  const [controlRole, setControlRole] = useState<InterfaceCheck['role']>();
  const [condition, setCondition] = useState<InterfaceCheck['state']>('selected');
  const [selectIfNeeded, setSelectIfNeeded] = useState(false);
  const [sources, setSources] = useState<Material[]>([{id: 0}]);
  const [consent, setConsent] = useState(false);
  const [busy, setBusy] = useState<'register' | 'revoke' | 'reuse' | null>(null);
  const [applicationsLoading, setApplicationsLoading] = useState(true);
  const [savedLoading, setSavedLoading] = useState(true);
  const [reload, setReload] = useState(0);
  const [applicationsFailure, setApplicationsFailure] = useState<Failure | null>(null);
  const [savedFailure, setSavedFailure] = useState<Failure | null>(null);
  const [checkAttempt, setCheckAttempt] = useState(0);
  const [applicationCheck, setApplicationCheck] = useState<CheckState | null>(null);
  const [savedCheck, setSavedCheck] = useState<{id: string; value: CheckState | 'checking'} | null>(null);
  const [revokeTarget, setRevokeTarget] = useState<string | null>(null);
  const [notice, setNotice] = useState('');
  const [failure, setFailure] = useState<Failure | null>(null);

  const selectedApp = applications.find(item => item.id === application);
  const selectedId = selectedApp?.id;
  const needle = query.trim().toLocaleLowerCase();
  const visible = applications.filter(item => item.id === application || item.name.toLocaleLowerCase().includes(needle));
  const check = applicationCheck && 'result' in applicationCheck ? applicationCheck.result : null;
  const savedCheckFailed = savedCheck && savedCheck.value !== 'checking' && 'failure' in savedCheck.value;
  const problems = materialProblems(sources);
  const materialsReady = !problems.size && sources.every(item => item.value);
  const canConfirm = !busy && !revokeTarget && check?.state === 'ready' && materialsReady
    && Boolean(checkOnly ? controlName.trim() : format);
  const canRegister = !applicationsLoading && !savedLoading && !applicationsFailure && canConfirm && consent;

  useLayoutEffect(() => {
    const node = dialog.current;
    node?.showModal();
    return () => node?.close();
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void api<{apps: InstalledApplication[]}>('system-apps', undefined, controller.signal).then(value => {
      if (!controller.signal.aborted) setApplications(value.apps);
    }).catch(error => {
      if (!controller.signal.aborted) setApplicationsFailure(errorFailure(error));
    }).finally(() => {
      if (!controller.signal.aborted) setApplicationsLoading(false);
    });
    void api<EnvironmentSnapshot>('desktop/environments', undefined, controller.signal).then(value => {
      if (!controller.signal.aborted) setSnapshot(value);
    }).catch(error => {
      if (!controller.signal.aborted) setSavedFailure(errorFailure(error));
    }).finally(() => {
      if (!controller.signal.aborted) setSavedLoading(false);
    });
    return () => controller.abort();
  }, [reload]);

  useEffect(() => {
    if (!selectedId || applicationsLoading || applicationsFailure) return;
    const controller = new AbortController();
    applicationRequest.current = controller;
    void api<ApplicationCheck>('desktop/environments/check', {application: {id: selectedId}}, controller.signal)
      .then(result => {
        if (!controller.signal.aborted) setApplicationCheck({result});
      }).catch(error => {
        if (!controller.signal.aborted) setApplicationCheck({failure: errorFailure(error)});
      });
    return () => controller.abort();
  }, [applicationsFailure, applicationsLoading, checkAttempt, selectedId]);

  useEffect(() => () => savedRequest.current?.abort(), []);

  function invalidateApplicationCheck() {
    applicationRequest.current?.abort();
    setApplicationCheck(null);
    setConsent(false);
  }

  function selectApplication(value: string) {
    invalidateApplicationCheck();
    setApplication(value);
    setSources([{id: sequence.current++}]);
    setFormat('');
    setControlName('');
    setSelectIfNeeded(false);
    setControlRole(undefined);
    setCheckOnly(false);
    setCondition('selected');
    setFailure(null);
  }

  function retryApplicationCheck() {
    invalidateApplicationCheck();
    setFailure(null);
    setCheckAttempt(current => current + 1);
  }

  function reloadApplications() {
    invalidateApplicationCheck();
    savedRequest.current?.abort();
    setSavedCheck(null);
    setRevokeTarget(null);
    setApplicationsLoading(true);
    setSavedLoading(true);
    setApplicationsFailure(null);
    setSavedFailure(null);
    setFailure(null);
    setReload(current => current + 1);
  }

  async function register() {
    if (!canRegister || check?.state !== 'ready') return;
    setBusy('register');
    setFailure(null);
    setNotice('');
    try {
      const result = await api<Registration>('desktop/environments', {
        application: {id: application},
        application_digest: check.application_digest,
        sources: sources.map(item => item.value),
        output_format: checkOnly ? 'json' : format,
        ...(checkOnly ? {interface_check:{label:controlName.trim(),state:condition,role:controlRole,
          ...(selectIfNeeded&&controlRole==='listitem'&&condition==='selected'?{select_if_needed:true}:{})}} : {}),
        allow_synthetic_frames: true,
      });
      onCatalog(result.computer);
      const capability = result.computer.find(item => item.id === result.selected);
      if (capability) onSelected?.(capability, result.sources.length === 1 ? result.sources[0] : undefined);
      onClose();
    } catch (error) {
      invalidateApplicationCheck();
      setApplicationCheck({failure: errorFailure(error)});
    } finally {
      setBusy(null);
    }
  }

  async function checkSaved(environment: Environment, selectedSource?: WorkspaceFileInput) {
    const capability = snapshot.computer.find(item => item.id === environment.id);
    if (selectedSource && (!capability || !onSelected)) return;
    savedRequest.current?.abort();
    const controller = new AbortController();
    savedRequest.current = controller;
    if (selectedSource) setBusy('reuse');
    setSavedCheck({id: environment.id, value: 'checking'});
    setFailure(null);
    setNotice('');
    try {
      const result = await api<ApplicationCheck>('desktop/environments/check', {environment_id: environment.id}, controller.signal);
      if (controller.signal.aborted) return;
      setSavedCheck({id: environment.id, value: {result}});
      if (selectedSource && onSelected && capability && result.state === 'ready') {
        const match = result.sources.find(item => item.state === 'ready' && item.source.path === selectedSource.path &&
          item.source.sha256 === selectedSource.sha256);
        if (match?.state === 'ready') {
          onCatalog(snapshot.computer);
          onSelected(capability, match.source, true);
          onClose();
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) setSavedCheck({id: environment.id, value: {failure: errorFailure(error)}});
    } finally {
      if (!controller.signal.aborted && selectedSource) setBusy(null);
    }
  }

  async function revoke(environment: Environment) {
    setBusy('revoke');
    setFailure(null);
    setNotice('');
    try {
      const result = await api<EnvironmentSnapshot>(`desktop/environments/${encodeURIComponent(environment.id)}/revoke`, {});
      setSnapshot(result);
      onCatalog(result.computer);
      setRevokeTarget(null);
      setNotice(`已撤销「${environment.name}」的这项授权。`);
    } catch (error) {
      setFailure(errorFailure(error));
    } finally {
      setBusy(null);
    }
  }

  return <dialog ref={dialog} className="studio-layer-dialog desktop-environment-dialog" aria-labelledby={`${id}-heading`}
    onCancel={event => {event.preventDefault(); if (!busy) onClose();}}>
    <header><h2 id={`${id}-heading`}><AppWindow size={18}/>选择桌面应用</h2>
      <button type="button" className="icon-button" aria-label="关闭应用选择" disabled={!!busy} onClick={onClose}><X size={18}/></button>
    </header>
    <form className="studio-layer-body desktop-environment-form" onSubmit={event => {event.preventDefault(); void register();}}>
      {failure && <FailurePanel failure={failure} alert/>}
      {notice && <p role="status">{notice}</p>}
      {applicationsFailure && <FailurePanel failure={applicationsFailure} alert/>}
      {savedFailure && <FailurePanel failure={savedFailure} alert/>}
      {(applicationsFailure || savedFailure || savedCheckFailed) && <button className="button secondary" type="button" disabled={!!busy}
        onClick={reloadApplications}>重新读取应用与授权</button>}
      <p className="desktop-environment-intro"><strong>实验性功能</strong>　选中应用后会自动检查本机环境。检查不会启动应用或上传内容，实际兼容性需试运行确认。</p>
      {applicationsLoading && <p role="status">正在读取本机应用…</p>}
      <div className="desktop-app-select">
        <label>查找本机应用<input type="search" value={query} placeholder="输入应用名称的一部分"
          disabled={applicationsLoading || !!applicationsFailure || !!busy}
          onChange={event => setQuery(event.target.value)}/></label>
        <label>本机应用<select value={application} disabled={applicationsLoading || !!applicationsFailure || !!busy}
          onChange={event => selectApplication(event.target.value)}>
          <option value="">选择应用</option>
          {visible.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
      </div>
      {!applicationsLoading && !applicationsFailure && !visible.length && <p role="status">
        {needle ? '没有匹配的应用。试试更短的关键词。' : 'Windows 开始菜单中没有可列出的应用。'}
      </p>}
      {selectedApp && !applicationsLoading && !applicationsFailure && <>
        {applicationCheck === null && <p role="status">正在检查应用…</p>}
        {applicationCheck && <div className="desktop-check">
          {check && <CheckResult check={check}/>}
          {'failure' in applicationCheck && <FailurePanel failure={applicationCheck.failure} alert/>}
          <button className="button secondary desktop-recheck" type="button" disabled={!!busy}
            onClick={retryApplicationCheck}>重新检查应用</button>
        </div>}
        {check?.state === 'ready' && <>
          <fieldset><legend>允许使用的测试文件</legend>
            <p className="desktop-environment-intro">仅限同一格式的合成材料，请勿使用真实业务数据、个人信息或密码。</p>
            {sources.map((item, index) => <div className="desktop-environment-source" key={item.id}>
              <WorkspaceFileField label={`任务材料 ${index + 1}`} value={item.value} readOnly={!!busy} problem={problems.get(item.id)}
                onChange={value => {
                  setSources(current => current.map(source => source.id === item.id ? {...source, value} : source));
                  setConsent(false);
                }}/>
              {sources.length > 1 && <button className="icon-button" type="button" aria-label={`移除任务材料 ${index + 1}`}
                disabled={!!busy} onClick={() => {
                  setSources(current => current.filter(source => source.id !== item.id));
                  setConsent(false);
                }}><X size={14}/></button>}
            </div>)}
            <button className="button secondary" type="button" disabled={!!busy || sources.length >= 8}
              onClick={() => {
                const next = sequence.current++;
                setSources(current => [...current, {id: next}]);
                setConsent(false);
              }}><Plus size={14}/>添加同格式材料</button>
          </fieldset>
          <label>完成条件<select value={checkOnly?'interface':'file'} disabled={!!busy}
            onChange={event=>{setCheckOnly(event.target.value==='interface');setSelectIfNeeded(false);setConsent(false);}}>
            <option value="file">保存结果文件</option>
            <option value="interface">核对界面状态</option>
          </select></label>
          {checkOnly ? <fieldset>
            <legend>要核对的界面状态</legend>
            <label>控件或条目名称<input maxLength={128} value={controlName} disabled={!!busy}
              placeholder="例如，月报.txt" onChange={e=>{setControlName(e.target.value);setSelectIfNeeded(false);setConsent(false);}}/></label>
            <label>控件类型<select value={controlRole||''} disabled={!!busy} onChange={e=>{
              setControlRole((e.target.value||undefined) as InterfaceCheck['role']);setSelectIfNeeded(false);setConsent(false);
            }}>
              <option value="">不限类型</option>
              {Object.entries(controlRoles).map(([key,name])=><option value={key} key={key}>{name}</option>)}
            </select></label>
            <label>预期状态<select value={condition} disabled={!!busy} onChange={e=>{
              setCondition(e.target.value as InterfaceCheck['state']);setSelectIfNeeded(false);setConsent(false);
            }}>{Object.entries(checkStates).map(([key,name])=><option value={key} key={key}>{name}</option>)}</select></label>
            <small>名称相同时请选择类型，如压缩包中的文件选「列表项」。状态已满足时会直接通过，无需另存文件。</small>
            {((controlRole==='checkbox' && (condition==='checked'||condition==='unchecked')) ||
              (controlRole==='treeitem' && (condition==='expanded'||condition==='collapsed'))) &&
              <small>如果能在本机确定要改动的控件，会先请你确认操作，无需调用模型。</small>}
            {controlRole==='listitem' && condition==='selected' && <label className="authorization-option">
              <input type="checkbox" disabled={!!busy||!controlName.trim()} checked={selectIfNeeded}
                onChange={event=>{setSelectIfNeeded(event.target.checked);setConsent(false);}}/>
              <span>允许自动选中「{controlName.trim()||'指定条目'}」
                <small>仅限原窗口中唯一匹配的可见列表项。选中后会核对结果。打开、修改等操作仍需单独确认。</small>
              </span>
            </label>}
          </fieldset> : <label>结果文件格式<select value={format} disabled={!!busy} onChange={event => {
            setFormat(event.target.value);
            setConsent(false);
          }}>
            <option value="">选择输出格式</option>
            {formats.map(value => <option key={value} value={value}>{value.toUpperCase()}</option>)}
          </select></label>}
          <label className="authorization-option">
            <input type="checkbox" checked={consent} disabled={!canConfirm} onChange={event => setConsent(event.target.checked)}/>
            <span>允许将 {check.name || selectedApp.name} 的控件信息和必要的任务截图发送给执行模型
              <small>我确认所选文件都是合成材料，允许发送其中显示的内容。授权仅用于当前项目，可随时撤销。</small>
            </span>
          </label>
        </>}
      </>}
      <div className="authorization-actions">
        <button className="button secondary" type="button" disabled={!!busy} onClick={onClose}>取消</button>
        <button className="button primary" type="submit" disabled={!canRegister}>
          <Check size={15}/>{busy === 'register' ? '正在保存授权…' : fromLibrary ? '保存应用授权并添加节点' : '保存应用授权'}
        </button>
      </div>
      {savedLoading && <p role="status">正在读取已授权的应用…</p>}
      {!!snapshot.managed.length && <details><summary>管理已授权的应用</summary>
        <ul className="desktop-environment-list">
          {snapshot.managed.map(environment => {
            const current = savedCheck?.id === environment.id ? savedCheck.value : null;
            const result = current && current !== 'checking' && 'result' in current ? current.result : null;
            const capabilityAvailable = snapshot.computer.some(item => item.id === environment.id);
            const disabled = !!busy || savedLoading || !!savedFailure;
            return <li key={environment.id}>
              <div className="desktop-saved-heading">
                <div><strong>{environment.name} · {checkLabel(environment.interface_check) || environment.format.toUpperCase()}</strong>
                  <small>{environment.interface_check?.select_if_needed && '允许自动选中 · '}{statusLabel[environment.status]}</small></div>
                <div className="desktop-saved-actions">
                  <button className="button secondary" type="button" disabled={disabled || current === 'checking' || !!revokeTarget}
                    onClick={() => void checkSaved(environment)}>检查授权文件</button>
                  <button className="button secondary" type="button" aria-label={`撤销 ${environment.name} 的授权`}
                    disabled={disabled || !!revokeTarget} onClick={() => {
                      savedRequest.current?.abort();
                      setSavedCheck(null);
                      setRevokeTarget(environment.id);
                    }}>撤销授权</button>
                </div>
              </div>
              {current === 'checking' && <p role="status">正在核对授权和文件…</p>}
              {current && current !== 'checking' && 'failure' in current && <FailurePanel failure={current.failure} alert/>}
              {result && <CheckResult check={result}/>}
              <ul className="desktop-saved-files">
                {environment.inputs.map(path => {
                  const checked = result?.sources.find(item => item.path === path);
                  return <li key={path}>
                    <div><strong>{path}</strong>
                      {checked?.state === 'ready' && <small>文件已核对</small>}
                      {checked?.state === 'unavailable' && <small>文件已变化或无法读取。请恢复原文件，或重新选择测试文件并授权。</small>}
                    </div>
                    {onSelected && capabilityAvailable && checked?.state === 'ready' && result?.state === 'ready' &&
                      <button className="button secondary" type="button" disabled={disabled || !!revokeTarget}
                        aria-label={`使用已授权文件 ${path}`} onClick={() => void checkSaved(environment, checked.source)}>
                        {fromLibrary ? '使用此文件添加节点' : '使用此文件'}
                      </button>}
                  </li>;
                })}
              </ul>
              {revokeTarget === environment.id && <div className="desktop-revoke-confirmation">
                <p>撤销后，后续运行将无法使用这项授权。</p>
                <div><button className="button secondary" type="button" disabled={!!busy} onClick={() => setRevokeTarget(null)}>保留授权</button>
                  <button className="button secondary" type="button" disabled={!!busy} onClick={() => void revoke(environment)}>
                    {busy === 'revoke' ? '正在撤销…' : '确认撤销'}
                  </button></div>
              </div>}
            </li>;
          })}
        </ul>
      </details>}
    </form>
  </dialog>;
}
