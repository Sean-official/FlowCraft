import { Pencil, Trash2 } from 'lucide-react';
import { useEffect, useId, useLayoutEffect, useRef } from 'react';
import type { KeyboardEvent } from 'react';
import { createPortal } from 'react-dom';
import FailurePanel from '../shared/FailurePanel';
import type {Failure} from '../shared/failures';
import type {WorkspaceEntry} from './types';
import './workspace-entry-actions.css';

type MenuProps = {
  x: number;
  y: number;
  onRename: () => void;
  onDelete: () => void;
  onClose: (restoreFocus?: boolean) => void;
};

const viewportInset = 8;

export default function WorkspaceEntryMenu({ x, y, onRename, onDelete, onClose }: MenuProps) {
  const menu = useRef<HTMLDivElement>(null);
  const firstItem = useRef<HTMLButtonElement>(null);

  useLayoutEffect(() => {
    const element = menu.current;
    if (!element) return;
    const position = () => {
      const { width, height } = element.getBoundingClientRect();
      const { clientWidth, clientHeight } = document.documentElement;
      element.style.left = `${Math.max(viewportInset, Math.min(x, clientWidth - width - viewportInset))}px`;
      element.style.top = `${Math.max(viewportInset, Math.min(y, clientHeight - height - viewportInset))}px`;
    };
    position();
    firstItem.current?.focus({ preventScroll: true });
    window.addEventListener('resize', position);
    return () => window.removeEventListener('resize', position);
  }, [x, y]);

  useEffect(() => {
    const closeOutside = (event: PointerEvent) => {
      if (event.target instanceof Node && !menu.current?.contains(event.target)) onClose(false);
    };
    document.addEventListener('pointerdown', closeOutside, true);
    return () => document.removeEventListener('pointerdown', closeOutside, true);
  }, [onClose]);

  function handleKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const { key } = event;
    if (key === 'Tab') {
      onClose(true);
      return;
    }
    if (key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      onClose(true);
      return;
    }
    if (key !== 'ArrowUp' && key !== 'ArrowDown' && key !== 'Home' && key !== 'End') return;
    event.preventDefault();
    event.stopPropagation();

    const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]'));
    const current = items.findIndex(item => item === document.activeElement);
    const last = items.length - 1;
    switch (key) {
      case 'Home': items[0]?.focus(); break;
      case 'End': items[last]?.focus(); break;
      case 'ArrowUp': items[current > 0 ? current - 1 : last]?.focus(); break;
      case 'ArrowDown': items[current < last ? current + 1 : 0]?.focus(); break;
    }
  }

  return createPortal(
    <div ref={menu} className="workspace-entry-menu" role="menu" aria-label="文件操作"
      onKeyDown={handleKeyDown} onContextMenu={event => event.preventDefault()}>
      <button ref={firstItem} type="button" role="menuitem" tabIndex={-1} onClick={onRename}>
        <Pencil size={16} aria-hidden="true" />
        重命名
      </button>
      <button type="button" role="menuitem" tabIndex={-1} onClick={onDelete}>
        <Trash2 size={16} aria-hidden="true" />
        删除
      </button>
    </div>,
    document.body,
  );
}

type DeleteDialogProps = {
  entry: WorkspaceEntry;
  busy: boolean;
  failure: Failure | null;
  onConfirm: () => void;
  onClose: () => void;
};

export function WorkspaceDeleteDialog({ entry, busy, failure, onConfirm, onClose }: DeleteDialogProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const cancel = useRef<HTMLButtonElement>(null);
  const backdropPressed = useRef(false);
  const title = useId();
  const description = useId();
  const kind = entry.kind === 'directory' ? '文件夹' : '文件';

  useLayoutEffect(() => {
    const element = dialog.current;
    if (!element) return;
    element.showModal();
    cancel.current?.focus();
    return () => element.close();
  }, []);

  return createPortal(
    <dialog ref={dialog} className="workspace-delete-dialog" aria-labelledby={title}
      aria-describedby={description} aria-busy={busy}
      onCancel={event => {
        event.preventDefault();
        if (!busy) onClose();
      }}
      onPointerDown={event => {
        backdropPressed.current = event.target === event.currentTarget;
      }}
      onClick={event => {
        if (!busy && backdropPressed.current && event.target === event.currentTarget) onClose();
        backdropPressed.current = false;
      }}>
      <div className="workspace-delete-dialog-content">
        <div className="workspace-delete-dialog-heading">
          <span className="workspace-delete-dialog-icon"><Trash2 size={20} aria-hidden="true" /></span>
          <h2 id={title}>删除{kind}</h2>
        </div>
        <p id={description}>将{kind} <strong>{entry.name}</strong> 移到项目内的 <code>.flowcraft-trash</code>。</p>
        {failure && <FailurePanel failure={failure} alert />}
        <div className="workspace-delete-dialog-actions">
          <button ref={cancel} autoFocus type="button" className="button secondary" disabled={busy} onClick={onClose}>
            取消
          </button>
          <button type="button" className="button workspace-delete-confirm" disabled={busy} onClick={onConfirm}>
            删除
          </button>
        </div>
      </div>
    </dialog>,
    document.body,
  );
}
