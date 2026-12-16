import {useLayoutEffect,useRef,useState} from 'react';

const minimum=184;
const maximum=()=>Math.min(440, Math.floor(window.innerWidth*.38));

export default function ExplorerResizeHandle(){
  const handle=useRef<HTMLDivElement>(null);
  const [width,setWidth]=useState(0);
  const [limit,setLimit]=useState(maximum);
  useLayoutEffect(()=>{
    const panel=handle.current!.parentElement!;
    const measure=()=>{
      if(panel.offsetWidth)setWidth(panel.offsetWidth);
      setLimit(maximum());
    };
    const observer=new ResizeObserver(measure);
    observer.observe(panel);
    window.addEventListener('resize',measure);
    return ()=>{observer.disconnect();window.removeEventListener('resize',measure);};
  },[]);

  const resize=(next?:number)=>{
    const grid=handle.current?.closest<HTMLElement>('.workspace-grid');
    if(next===undefined)grid?.style.removeProperty('--explorer-width');
    else grid?.style.setProperty('--explorer-width',Math.round(Math.max(minimum,Math.min(maximum(),next)))+'px');
  };

  return <div ref={handle} role="separator" tabIndex={0} className="studio-explorer-resize"
    aria-label="调整目录宽度" aria-controls="studio-sidebar" aria-orientation="vertical"
    aria-valuemin={minimum} aria-valuemax={limit} aria-valuenow={width||minimum}
    title="拖动调整宽度，双击还原"
    onPointerDown={event=>{
      if(event.button===0)event.currentTarget.setPointerCapture(event.pointerId);
    }}
    onPointerMove={event=>{
      if(event.currentTarget.hasPointerCapture(event.pointerId)){
        resize(event.clientX-event.currentTarget.parentElement!.getBoundingClientRect().left);
      }
    }}
    onDoubleClick={()=>resize()}
    onKeyDown={event=>{
      if(event.key==='ArrowLeft'||event.key==='ArrowRight'){
        // A breakpoint can change the panel width before ResizeObserver runs.
        const current=event.currentTarget.parentElement!.offsetWidth;
        resize(current+(event.key==='ArrowRight'?16:-16));
      }else if(event.key==='Home')resize(minimum);
      else if(event.key==='End')resize(maximum());
      else if(event.key==='Enter')resize();
      else return;
      event.preventDefault();
    }}/>;
}
