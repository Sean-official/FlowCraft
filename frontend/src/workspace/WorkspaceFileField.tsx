import {useEffect, useId, useRef, useState} from 'react';
import {X} from 'lucide-react';
import {apiArtifactPreview} from '../shared/api';
import {errorFailure} from '../shared/failures';
import {workspaceDragType} from './types';
import {invalidControl, ValidationFieldMessage} from '../workflows/ValidationField';
import {readWorkspaceFileReference, type WorkspaceFileInput} from './fileReference';

function WorkspaceImagePreview({path, sha256}: WorkspaceFileInput) {
  const [url, setUrl] = useState('');
  const [failed, setFailed] = useState(false);
  const dialog = useRef<HTMLDialogElement>(null);
  const name = path.split('/').at(-1) || path;

  useEffect(() => {
    const controller = new AbortController();
    let preview = '';
    const query = new URLSearchParams({path, sha256});
    void apiArtifactPreview(`workspace/image-preview?${query}`, 'image', controller.signal).then(blob => {
      if (controller.signal.aborted) return;
      preview = URL.createObjectURL(blob);
      setUrl(preview);
    }).catch(() => {if (!controller.signal.aborted) setFailed(true);});
    return () => {
      controller.abort();
      if (preview) URL.revokeObjectURL(preview);
    };
  }, [path, sha256]);

  if (failed) return <small role="status">图片无法预览，请核对文件或重新选择。</small>;
  if (!url) return null;
  return <>
    <button type="button" className="desktop-preview-image workspace-image-thumbnail" aria-label={`放大图片 ${name}`}
      onClick={() => dialog.current?.showModal()}><img src={url} alt={name}/></button>
    <dialog ref={dialog} className="preview-dialog child-evidence-dialog" aria-label={name}>
      <div className="preview-dialog-heading">
        <h3>{name}</h3>
        <button type="button" className="icon-button" aria-label="关闭图片预览" onClick={() => dialog.current?.close()}><X size={18}/></button>
      </div>
      <img src={url} alt={name}/>
    </dialog>
  </>;
}

export default function WorkspaceFileField({label, value, placeholder, readOnly, problem, onChange, kind}: {
  label: string;
  value?: string | WorkspaceFileInput;
  placeholder?: string;
  readOnly?: boolean;
  problem?: string;
  kind?: 'image';
  onChange: (value: WorkspaceFileInput | undefined) => void;
}) {
  const problemId = useId();
  const errorId = useId();
  const [draft, setDraft] = useState<string | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const confirm = useRef<HTMLButtonElement>(null);
  const request = useRef<{path: string; controller: AbortController} | null>(null);
  const current = useRef({value, readOnly, onChange, kind});
  current.current = {value, readOnly, onChange, kind};
  useEffect(() => () => request.current?.controller.abort(), []);
  useEffect(() => {
    if (value === undefined) return;
    request.current?.controller.abort();
    request.current = null;
    setDraft(null);
    setPending(false);
    setError('');
  }, [value, kind]);
  const selectedPath = typeof value === 'string' ? value : value?.path ?? '';
  const path = draft ?? selectedPath;
  const invalid = invalidControl(problem, problemId, Boolean(error));
  const descriptions = [invalid['aria-describedby'], error && errorId].filter(Boolean).join(' ');

  function edit(next: string) {
    request.current?.controller.abort();
    request.current = null;
    setPending(false);
    setError('');
    setDraft(next);
    if (value !== undefined && next !== selectedPath) onChange(undefined);
  }

  async function select(input: string, renew = false) {
    const selected = input.trim();
    if (readOnly || !selected || request.current?.path === selected ||
        (!renew && typeof value === 'object' && value.path === selected)) return;
    request.current?.controller.abort();
    const controller = new AbortController();
    const previous = current.current.value;
    request.current = {path: selected, controller};
    setPending(true);
    setError('');
    try {
      const ref = await readWorkspaceFileReference(selected, controller.signal, kind);
      if (controller.signal.aborted || current.current.readOnly || current.current.value !== previous
          || current.current.kind !== kind) return;
      current.current.onChange(ref);
      setDraft(null);
    } catch (failure) {
      if (!controller.signal.aborted) setError(errorFailure(failure).message);
    } finally {
      if (request.current?.controller === controller) {
        request.current = null;
        setPending(false);
      }
    }
  }

  return <div onDragOver={event => {
    if (readOnly || !event.dataTransfer.types.includes(workspaceDragType)) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = 'copy';
  }} onDrop={event => {
    if (readOnly || !event.dataTransfer.types.includes(workspaceDragType)) return;
    event.preventDefault();
    event.stopPropagation();
    const next = event.dataTransfer.getData(workspaceDragType);
    void select(next, true);
  }}>
    <label>{label}<input value={path} placeholder={placeholder || (kind === 'image' ? '项目内 PNG 或 JPEG 路径' : '项目内相对路径')} disabled={readOnly}
      {...invalid} aria-describedby={descriptions || undefined} onChange={event => edit(event.target.value)}
      onBlur={event => {if (event.relatedTarget !== confirm.current) void select(path);}}
      onKeyDown={event => {if (event.key === 'Enter') {event.preventDefault(); void select(path);}}} /></label>
    <ValidationFieldMessage id={problemId} message={problem} />
    {typeof value === 'object' && (kind === 'image' || /\.(png|jpe?g)$/i.test(value.path)) &&
      <WorkspaceImagePreview key={value.path + ':' + value.sha256} {...value}/>}
    {!readOnly && <div className="workflow-deliverable-actions">
      <button ref={confirm} className="button secondary" type="button" disabled={pending || !path.trim()}
        onClick={() => void select(path, typeof value === 'object')}>
        {typeof value === 'object' ? '重新选择文件' : '选择文件'}
      </button>
    </div>}
    {pending && <small role="status">正在选择文件…</small>}
    {error && <small id={errorId} className="purpose-error" role="alert">{error}</small>}
  </div>;
}
