import {useEffect,useMemo,useState} from 'react';
import {Copy,Download,FileCheck2,Image,Table2} from 'lucide-react';
import {apiArtifactPreview,apiDownload} from '../shared/api';
import type {ArtifactFile,TablePreview} from './types';
import './run-outputs.css';
import type {ContentKind} from '../workflows/content';

const MAX_TEXT=16384;
const fileSize=new Intl.NumberFormat('zh-CN',{maximumFractionDigits:1});

export function resultFileSize(bytes:number) {
  if(bytes>=1024*1024)return `${fileSize.format(bytes/(1024*1024))} MB`;
  if(bytes>=1024)return `${fileSize.format(bytes/1024)} KB`;
  return `${fileSize.format(bytes)} 字节`;
}

function InlineValue({text,structured=false}:{text:string;structured?:boolean}){
  const [status,setStatus]=useState('');
  const snippet=text.slice(0,MAX_TEXT);
  const truncated=snippet.length<text.length;
  // Decode escaped letters in the preview only. A literal double backslash,
  // the original copy text and every numeric token must stay unchanged.
  const display=structured?snippet.replace(/\\\\|\\u([0-9a-f]{4})/gi,(raw,hex?:string)=>{
    if(!hex)return raw;
    const character=String.fromCharCode(parseInt(hex,16));
    return /[\p{L}\p{N}\p{M}]/u.test(character)?character:raw;
  }):snippet;
  if(!text.length)return <p>文本内容为空。</p>;
  return <div className="run-inline-value">
    <pre>{display}</pre>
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

function StructuredValue({value}:{value:unknown}){
  const summary=Array.isArray(value)?`包含 ${value.length} 项数据。`
    :value&&typeof value==='object'?`包含 ${Object.keys(value).length} 个字段。`
    :value===null?'此结果没有值。':typeof value==='boolean'?(value?'是':'否'):'包含一个值。';
  return <>
    <p>{summary}</p>
    <details className="intermediate-files"><summary>查看原始数据</summary>
      <InlineValue text={JSON.stringify(value,null,2)}/>
    </details>
  </>;
}

function TableView({preview,label}:{preview:TablePreview;label:string}){
  if(!preview.rows.length)return <p>没有可预览的数据行。</p>;
  return <details className="run-file-text">
    <summary>{`预览表格（${preview.rows.length} 行）`}</summary>
    <TableGrid preview={preview} label={label}/>
  </details>;
}

function TableGrid({preview,label}:{preview:TablePreview;label:string}){
  return <div className="run-table-preview" tabIndex={0} aria-label={`${label} 表格预览`}>
      <table aria-label={`${label} 预览数据`}>
        <thead><tr>{preview.columns.map((column,index)=><th key={index} scope="col">{column}</th>)}</tr></thead>
        <tbody>{preview.rows.map((row,index)=><tr key={index}>{preview.columns.map((_,column)=>{
          const value=row[column];
          return <td key={column}>{typeof value==='boolean'?(value?'是':'否'):value}</td>;
        })}</tr>)}</tbody>
      </table>
    </div>;
}

function jsonTable(text:string):{preview:TablePreview;total:number}|null{
  if(text.length>1_048_576)return null;
  try{
    const data=JSON.parse(text,(_key,value,context?:{source?:string})=>{
      if(typeof value!=='number')return value;
      if(context?.source)return context.source;
      if(!Number.isSafeInteger(value))throw new Error('Use the source text for precise numbers');
      return value;
    });
    const records=Array.isArray(data)?data:data?.records;
    if(!Array.isArray(records)||!records.length)return null;
    const columns=Array.isArray(data)?Object.keys(records[0]??{}):data.columns;
    if(!Array.isArray(columns)||!columns.length||columns.length>64||!columns.every(c=>typeof c==='string'&&c.trim())||
       new Set(columns).size!==columns.length)return null;
    const rows:TablePreview['rows']=[];
    for(const row of records.slice(0,20)){
      if(!row||typeof row!=='object'||Array.isArray(row)||Object.keys(row).length!==columns.length||
         !columns.every(c=>Object.hasOwn(row,c)&&(row[c]===null||typeof row[c]!=='object')))return null;
      rows.push(columns.map(c=>row[c]));
    }
    return {preview:{columns,rows},total:records.length};
  }catch{return null;}
}

function JsonFilePreview({text,label}:{text:string;label:string}){
  const table=useMemo(()=>jsonTable(text),[text]);
  if(!table)return <InlineValue text={text} structured/>;
  return <>
    <p>共 {table.total} 行{table.total>table.preview.rows.length?'，显示前 '+table.preview.rows.length+' 行':''}</p>
    <TableGrid preview={table.preview} label={label}/>
    <details className="intermediate-files"><summary>查看原始数据</summary>
      <InlineValue text={text} structured/>
    </details>
  </>;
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

function FileTextView({path,structured,label}:{path:string;structured:boolean;label:string}){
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
    <summary>{structured?'预览数据':'阅读内容'}</summary>
    {open&&(failed?<small role="status">此文件暂不可在线阅读，请下载后打开。</small>:text===null?<small role="status">正在读取文件…</small>
      :structured?<JsonFilePreview text={text} label={label}/>:<InlineValue text={text}/>)}
  </details>;
}

export default function RunOutputValue({kind,value,file,path,label,location}:{
  kind:ContentKind;value?:unknown;file?:ArtifactFile&{name:string};path?:string;label:string;location?:string;
}){
  const [error,setError]=useState(''),[downloading,setDownloading]=useState(false);
  if(!file)return value===undefined?<p>暂无可查看的内容。</p>
    :kind!=='json'&&typeof value==='string'?<InlineValue text={value}/>:<StructuredValue value={value}/>;
  const Icon=kind==='image'?Image:kind==='table'?Table2:FileCheck2;
  const format=file.format?.toLowerCase();
  return <div className="run-result-value">
    <div className="result-file">
      <span className="result-file-icon" aria-hidden="true"><Icon size={18}/></span>
      <div className="result-file-details">
        {file.name!==label&&<strong>{file.name}</strong>}
        <small>{format?`${format.toUpperCase()} · `:''}{resultFileSize(file.size)}</small>
      </div>
      {path&&<button type="button" className="button secondary result-download" disabled={downloading}
        aria-label={`下载文件 ${file.name}`} onClick={()=>{
          setError('');setDownloading(true);
          void apiDownload(path,file.name).catch(()=>setError('暂时无法下载此文件。请刷新运行记录后再试。'))
            .finally(()=>setDownloading(false));
        }}><Download size={15} aria-hidden="true"/>{downloading?'正在下载…':'下载文件'}</button>}
    </div>
    {location&&<dl className="result-location"><div><dt>保存位置</dt><dd>{location}</dd></div></dl>}
    {file.preview&&<TableView preview={file.preview} label={label}/>}
    {path&&kind==='image'&&<ImageView path={path} label={label}/>}
    {path&&(kind==='text'||kind==='json'||format==='txt'||format==='md'||format==='json')&&
      <FileTextView path={path} label={label} structured={kind==='json'||format==='json'}/>}
    {error&&<small role="alert">{error}</small>}
  </div>;
}
