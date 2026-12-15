import {useEffect,useRef,useState} from 'react';
import {Image,LoaderCircle,Maximize2,X} from 'lucide-react';
import {apiBlob} from '../shared/api';
import {resolveRunStep} from './runLabels';
import type {Run} from './types';
import '../desktop/desktop-review.css';

const STAGES:Record<string,string>={opened:'已打开',edited:'已填写',saved:'已保存',extracted:'已提取',summarized:'已汇总',reported:'已生成报告',exported:'已导出',verified:'已核验'};

export default function DesktopPreview({run}:{run:Run}){
  const frame=run.desktop_preview;
  const key=frame?`${run.run_id}:${frame.frame_id}:${frame.image_sha256}`:'';
  const [image,setImage]=useState<{key:string;url:string}|null>(null);
  const [failure,setFailure]=useState<{key:string;message:string}|null>(null);
  const dialog=useRef<HTMLDialogElement>(null);
  const validFrame=frame?.status==='ready'&&['browser','office','isolated'].includes(frame.execution);
  const artifact=frame?.kind==='artifact';
  const heading=artifact?'结果文件预览':'后台应用截图';
  const unavailableMessage=`${heading}暂不可用。请查看运行状态或结果文件。`;
  useEffect(()=>{
    if(!frame||!validFrame)return;
    const controller=new AbortController();
    let objectUrl:string|null=null,disposed=false;
    void apiBlob(`runs/${encodeURIComponent(run.run_id)}/preview/${encodeURIComponent(frame.frame_id)}`,controller.signal).then(blob=>{
      if(disposed)return;
      objectUrl=URL.createObjectURL(blob);setFailure(null);setImage({key,url:objectUrl});
    }).catch(error=>{
      if(!disposed&&(error as Error).name!=='AbortError')setFailure({key,message:unavailableMessage});
    });
    return()=>{disposed=true;controller.abort();if(objectUrl)URL.revokeObjectURL(objectUrl);};
  },[key,validFrame,unavailableMessage]);

  const hasModernApp=run.workflow?.nodes.some(node=>node.tool&&/^(browser|excel|word)\./.test(node.tool));
  const hasApp=hasModernApp||run.workflow?.nodes.some(node=>node.tool==='app.save_text');
  if(!frame&&(!hasApp||(!hasModernApp&&run.runtime?.execution!=='background')))return null;
  const url=image?.key===key?image.url:null;
  const unavailable=failure?.key===key?failure.message:null;
  const live=['QUEUED','RUNNING','PAUSING','CANCELLING'].includes(run.status);
  const stage=frame?STAGES[frame.stage]||'运行画面':'';
  const step=frame&&resolveRunStep(run,frame.node);
  const caption=frame?[frame.application,stage,step?.label].filter(Boolean).join(' · '):heading;
  const imageFailed=()=>{dialog.current?.close();setFailure({key,message:unavailableMessage});};
  const imageNote=artifact?'这张预览根据生成的文件制作，用于查看文件内容。':'这是此步骤的记录截图。在图上点击不会操作后台应用。';
  return <section className="desktop-preview" data-testid="desktop-preview" aria-label={heading}>
    <div className="desktop-preview-heading"><div><Image size={15}/><strong>{heading}</strong></div></div>
    {validFrame&&url&&!unavailable?<>
      <button className="desktop-preview-image" type="button" onClick={()=>dialog.current?.showModal()} aria-haspopup="dialog" aria-label={`放大${heading}`}>
        <img src={url} alt={caption} onError={imageFailed} data-testid="desktop-preview-image"/><span><Maximize2 size={13}/>查看大图</span>
      </button>
      <div className="desktop-preview-caption"><span>{caption}</span><small><time dateTime={frame.captured_utc}>{new Date(frame.captured_utc).toLocaleTimeString()}</time></small></div>
      <p className="desktop-preview-note">{imageNote}</p>
      <details className="child-evidence-details"><summary>技术详情</summary><dl className="child-evidence-summary">
        <div><dt>图片尺寸</dt><dd>{frame.width} × {frame.height}</dd></div>
        <div><dt>图片编号</dt><dd><code>{frame.frame_id}</code></dd></div>
      </dl></details>
      <dialog key={key} ref={dialog} className="preview-dialog desktop-inspection-dialog" aria-label={heading}>
        <div className="preview-dialog-heading"><div><h3>{heading}</h3><p>{caption}</p></div>
          <button className="icon-button" type="button" onClick={()=>dialog.current?.close()} aria-label={`关闭${heading}`} autoFocus><X size={20}/></button>
        </div>
        <img src={url} alt={caption} onError={imageFailed}/>
        <p className="desktop-preview-note">{imageNote}</p>
      </dialog>
    </>:<div className="desktop-preview-placeholder" role="status">{validFrame&&!unavailable?<LoaderCircle className="spin" size={18}/>:<Image size={20}/>}<span>
      {unavailable||(!validFrame?(live?'后台应用准备好画面后会在这里显示。':'本次运行没有可用的画面。可查看步骤结果了解完成情况。'):`正在加载${heading}…`)}
    </span></div>}
  </section>;
}
