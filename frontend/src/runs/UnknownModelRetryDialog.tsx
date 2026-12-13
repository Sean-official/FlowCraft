import {useLayoutEffect,useRef} from 'react';

export default function UnknownModelRetryDialog({busy,onClose,onConfirm}:{
  busy:boolean;
  onClose:()=>void;
  onConfirm:()=>void;
}) {
  const dialog=useRef<HTMLDialogElement>(null);
  useLayoutEffect(()=>{
    const element=dialog.current;
    element?.showModal();
    return ()=>element?.close();
  },[]);

  return <dialog ref={dialog} className="studio-layer-dialog model-retry-dialog"
    aria-labelledby="model-retry-title" aria-describedby="model-retry-description"
    onCancel={event=>{event.preventDefault();onClose();}}>
    <header><h2 id="model-retry-title">重新生成这一步的结果？</h2></header>
    <div className="studio-layer-body">
      <p id="model-retry-description">上次模型请求的结果尚未确认。本次确认只授权一次额外模型调用，可能产生费用。FlowCraft 会复用已核验的材料，从本次运行停止的步骤继续。</p>
      <div className="authorization-actions">
        <button type="button" className="button secondary" onClick={onClose}>取消</button>
        <button type="button" className="button primary" disabled={busy} onClick={onConfirm}>重新生成并继续</button>
      </div>
    </div>
  </dialog>;
}
