import {useEffect,useState} from 'react';
import {Image,LoaderCircle,Maximize2,X} from 'lucide-react';
import {apiBlob} from '../shared/api';
import {resolveRunStep} from './runLabels';
import type {Run} from './types';

const STAGES:Record<string,string>={opened:'已打开',edited:'已填写',saved:'已保存',extracted:'已提取',summarized:'已汇总',reported:'已生成报告',exported:'已导出',verified:'已核验'};

export default function DesktopPreview({run}:{run:Run}){
  const frame=run.desktop_preview;
  const key=frame?`${run.run_id}:${frame.frame_id}:${frame.image_sha256}`:'';
  const [image,setImage]=useState<{key:string;url:string}|null>(null);
  const [failure,setFailure]=useState<{key:string;message:string}|null>(null);
  const [expanded,setExpanded]=useState(false);
  const validFrame=frame?.status==='ready'&&['browser','office','isolated'].includes(frame.execution);
  const artifact=frame?.kind==='artifact';
  const heading=artifact?'后台产物预览':'后台应用预览';
  const contentName=artifact?'产物预览':'阶段截图';
  useEffect(()=>{
    setExpanded(false);
    if(!frame||!validFrame)return;
    const controller=new AbortController();
    let objectUrl:string|null=null,disposed=false;
    void apiBlob(`runs/${encodeURIComponent(run.run_id)}/preview/${encodeURIComponent(frame.frame_id)}`,controller.signal).then(blob=>{
      if(disposed)return;
      objectUrl=URL.createObjectURL(blob);setFailure(null);setImage({key,url:objectUrl});
    }).catch(error=>{
      if(!disposed&&(error as Error).name!=='AbortError')setFailure({key,message:`${contentName}暂不可用，运行状态仍可在下方查看。`});
    });
    return()=>{disposed=true;controller.abort();if(objectUrl)URL.revokeObjectURL(objectUrl);};
  },[key,validFrame,contentName]);
  useEffect(()=>{
    if(!expanded)return;
    const close=(event:KeyboardEvent)=>{if(event.key==='Escape')setExpanded(false);};
    window.addEventListener('keydown',close);return()=>window.removeEventListener('keydown',close);
  },[expanded]);

  const hasModernApp=run.workflow?.nodes.some(node=>node.tool&&/^(browser|excel|word)\./.test(node.tool));
  const hasApp=hasModernApp||run.workflow?.nodes.some(node=>node.tool==='app.save_text');
  if(!frame&&(!hasApp||(!hasModernApp&&run.runtime?.execution!=='background')))return null;
  const url=image?.key===key?image.url:null;
  const unavailable=failure?.key===key?failure.message:null;
  const live=['QUEUED','RUNNING','PAUSING','CANCELLING'].includes(run.status);
  const stage=frame?STAGES[frame.stage]||'运行画面':'';
  const step=frame&&resolveRunStep(run,frame.node);
  const caption=frame?[frame.application,stage,step?.label].filter(Boolean).join(' · '):'后台应用阶段截图';
  const imageFailed=()=>{setFailure({key,message:`${contentName}暂不可用，运行状态仍可在下方查看。`});setExpanded(false);};
  return <section className="desktop-preview" data-testid="desktop-preview" aria-label={artifact?'后台产物预览':'后台应用阶段截图'}>
    <div className="desktop-preview-heading"><div><Image size={15}/><strong>{heading}</strong><span>{artifact?'由产物渲染':'只读阶段截图'}</span></div>{url&&!unavailable&&<button className="preview-expand" onClick={()=>setExpanded(true)} aria-label={`查看完整${contentName}`}><Maximize2 size={13}/>查看大图</button>}</div>
    {validFrame&&url&&!unavailable?<>
      <button className="desktop-preview-image" onClick={()=>setExpanded(true)} aria-label={`展开后台${contentName}`}><img src={url} alt={caption} onError={imageFailed} data-testid="desktop-preview-image"/><span><Maximize2 size={13}/>查看大图</span></button>
      <div className="desktop-preview-caption"><span>{caption}</span><small><time dateTime={frame.captured_utc} title={frame.captured_utc}>{new Date(frame.captured_utc).toLocaleTimeString()}</time> · {frame.width} × {frame.height}</small></div>
    </>:<div className="desktop-preview-placeholder" role="status">{validFrame&&!unavailable?<LoaderCircle className="spin" size={18}/>:<Image size={20}/>}<span>{unavailable||(!validFrame?(live?'等待应用阶段截图…':'本次运行没有可用的阶段截图。'):`正在载入${contentName}…`)}</span></div>}
    <p className="desktop-preview-note">{artifact?'根据已生成产物渲染，不是 Office 原生窗口截图。':'画面随任务阶段更新，不接管当前鼠标与键盘。'}</p>
    {expanded&&validFrame&&url&&!unavailable&&<div className="preview-overlay" onClick={()=>setExpanded(false)}>
      <section className="preview-dialog" role="dialog" aria-modal="true" aria-labelledby="preview-title" onClick={event=>event.stopPropagation()}>
        <div className="preview-dialog-heading"><div><h3 id="preview-title">{artifact?'后台产物预览':'后台应用阶段截图'}</h3><p>{caption}</p></div>
          <button className="icon-button" onClick={()=>setExpanded(false)} aria-label={`关闭完整${contentName}`} autoFocus><X size={20}/></button>
        </div>
        <img src={url} alt={caption} onError={imageFailed}/>
        <p className="desktop-preview-note">{artifact?'仅查看产物预览；这不是 Office 原生界面。':'仅查看截图；在画面上点击不会操作应用。'}</p>
      </section>
    </div>}
  </section>;
}
