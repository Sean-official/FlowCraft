import {useEffect,useState} from 'react';
import {Copy,Download,FileCheck2,Image,Table2} from 'lucide-react';
import {apiArtifactPreview,apiDownload,apiPath} from '../shared/api';
import type {ArtifactFile,TablePreview} from './types';
import './run-outputs.css';
import type {ContentKind} from '../workflows/content';

const MAX_TEXT=16384;

function InlineValue({text}:{text:string}){
  const [status,setStatus]=useState('');
  const snippet=text.slice(0,MAX_TEXT);
  const truncated=snippet.length<text.length;
  return <div className="run-inline-value">
    <pre>{snippet}</pre>
    <div>
      <button type="button" className="button secondary" onClick={()=>{
        setStatus('');
        void navigator.clipboard.writeText(snippet).then(()=>setStatus('已复制。')).catch(()=>setStatus('无法写入剪贴板。'));
      }}><Copy size={13}/>{truncated?'复制节选':'复制内容'}</button>
      {truncated&&<small>显示前 {MAX_TEXT.toLocaleString()} 个字符</small>}
      {status&&<small role="status">{status}</small>}
    </div>
  </div>;
}

function TableView({preview,label}:{preview:TablePreview;label:string}){
  return <div className="run-table-preview" tabIndex={0} aria-label={`${label} 表格预览`}>
    <table aria-label={`${label} 预览数据`}>
      <thead><tr>{preview.columns.map((column,index)=><th key={index} scope="col">{column}</th>)}</tr></thead>
      <tbody>{preview.rows.map((row,index)=><tr key={index}>{preview.columns.map((_,column)=><td key={column}>
        {row[column]===null||row[column]===undefined?'':String(row[column])}
      </td>)}</tr>)}</tbody>
    </table>
  </div>;
}

function ImageView({path,label}:{path:string;label:string}){
  const [url,setUrl]=useState(''),[failed,setFailed]=useState(false);
  useEffect(()=>{
    const request=new AbortController();
    let created='';
    setUrl('');setFailed(false);
    void apiArtifactPreview(`${path}?inline=true`,'image',request.signal).then(blob=>{
      if(request.signal.aborted)return;
      created=URL.createObjectURL(blob);setUrl(created);
    }).catch(()=>{if(!request.signal.aborted)setFailed(true);});
    return ()=>{request.abort();if(created)URL.revokeObjectURL(created);};
  },[path]);
  if(failed)return <small role="status">图片暂不可预览。</small>;
  return url?<figure className="run-image-preview">
    <img src={url} alt={`${label}预览`} onError={()=>setFailed(true)}/>
    <a className="button secondary" href={url} target="_blank" rel="noreferrer">打开原图</a>
  </figure>:<small role="status">正在读取图片…</small>;
}

function FileTextView({path}:{path:string}){
  const [open,setOpen]=useState(false),[text,setText]=useState<string|null>(null),[failed,setFailed]=useState(false);
  useEffect(()=>{
    setText(null);setFailed(false);
    if(!open)return;
    const request=new AbortController();
    void apiArtifactPreview(path,'text',request.signal).then(async blob=>{
      const source=new TextDecoder('utf-8',{fatal:true}).decode(await blob.arrayBuffer());
      if(!request.signal.aborted)setText(source);
    }).catch(()=>{if(!request.signal.aborted)setFailed(true);});
    return ()=>request.abort();
  },[path,open]);
  return <details className="run-file-text" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>阅读内容</summary>
    {failed?<small role="status">此文件暂不可在线阅读。</small>:text===null?<small role="status">正在读取文件…</small>:<InlineValue text={text}/>}
  </details>;
}

export default function RunOutputValue({kind,value,file,path,label}:{
  kind:ContentKind;value?:unknown;file?:ArtifactFile&{name:string};path?:string;label:string;
}){
  const [error,setError]=useState('');
  if(!file)return value===undefined?null:<InlineValue text={typeof value==='string'?value:JSON.stringify(value,null,2)}/>;
  const Icon=kind==='image'?Image:kind==='table'?Table2:FileCheck2;
  return <div className="run-result-value">
    {path&&<a href={apiPath(path)} download={file.name} className="result-file" onClick={event=>{
      event.preventDefault();setError('');
      void apiDownload(path,file.name).catch(()=>setError('下载失败。请刷新后核对内容是否仍可用。'));
    }}>
      <span className="result-file-icon"><Icon size={18}/></span>
      <span className="result-file-details"><strong>{file.name}</strong><small>{label} · {file.format?`${file.format.toUpperCase()} · `:''}{file.size.toLocaleString()} B</small></span>
      <Download size={15} aria-hidden="true"/>
    </a>}
    {kind==='table'&&file.preview&&<TableView preview={file.preview} label={label}/>}
    {path&&kind==='image'&&<ImageView path={path} label={label}/>}
    {path&&(kind==='text'||kind==='json')&&<FileTextView path={path}/>}
    {error&&<small role="alert">{error}</small>}
  </div>;
}
