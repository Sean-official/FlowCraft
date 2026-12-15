import {useId,useLayoutEffect,useRef} from 'react';
import {X} from 'lucide-react';

type Props={
  title:string;description:string;note:string;
  back:string;confirm:string;destructive?:boolean;onClose:()=>void;onConfirm:()=>void;
};

export default function WorkflowDecision({title,description,note,back,confirm,destructive,onClose,onConfirm}:Props){
  const dialog=useRef<HTMLDialogElement>(null);
  const keep=useRef<HTMLButtonElement>(null);
  const id=useId();
  useLayoutEffect(()=>{
    const layer=dialog.current!;
    layer.showModal();
    keep.current?.focus();
    return ()=>layer.close();
  },[]);
  return <dialog ref={dialog} className="studio-layer-dialog workflow-consequence-dialog"
    aria-labelledby={id} aria-describedby={id+'-consequence'} onCancel={event=>{event.preventDefault();onClose();}}>
    <header><h2 id={id}>{title}</h2>
      <button type="button" className="icon-button" aria-label="关闭" onClick={onClose}><X size={18}/></button>
    </header>
    <div className="studio-layer-body">
      <div id={id+'-consequence'}>
        <p className="dialog-explanation">{description}</p>
        <p className="dialog-explanation">{note}</p>
      </div>
      <div className="draft-actions">
        <button type="button" className="button secondary" ref={keep} onClick={onClose}>{back}</button>
        <button type="button" className={destructive?'button end-run':'button primary'} onClick={onConfirm}>{confirm}</button>
      </div>
    </div>
  </dialog>;
}
