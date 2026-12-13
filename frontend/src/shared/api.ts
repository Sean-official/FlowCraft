import {errorFailure,structuredFailure} from './failures';
import type {Failure} from './failures';

let sessionToken='';
export function setSessionToken(token:string){sessionToken=token;}
const projectRoute=/^\/projects\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?:\/|$)/i;
export function projectIdFromLocation(){return projectRoute.exec(window.location.pathname)?.[1]||'';}
export function projectHref(id:string){return '/projects/'+encodeURIComponent(id)+'/';}
export function apiPath(path:string){
  const id=projectIdFromLocation();
  return (id?projectHref(id):'/')+'api/'+path;
}
export class ApiError extends Error{
  failure:Failure;
  status:number;
  constructor(failure:Failure,status:number){super(failure.message);this.name='ApiError';this.failure=failure;this.status=status;}
}
export async function api<T>(path:string, body?:unknown,signal?:AbortSignal,extraHeaders?:Record<string,string>):Promise<T> {
  let response:Response;
  try{
    response=await fetch(apiPath(path), {method:body===undefined?'GET':'POST',headers:{...extraHeaders,'Content-Type':'application/json','X-FlowCraft-Local':'1','X-FlowCraft-Session':sessionToken},body:body===undefined?undefined:JSON.stringify(body),cache:'no-store',signal});
  }catch(error){if((error as Error).name==='AbortError')throw error;throw new ApiError(errorFailure(error),0);}
  let result;
  try{result=await response.json();}catch{throw new ApiError({code:'INVALID_RESPONSE',title:'本地服务响应异常',message:'服务没有返回可读取的结果。',next_step:'确认服务正在运行，刷新页面后重试。',technical_details:{http_status:response.status}},response.status);}
  if(!response.ok)throw new ApiError(structuredFailure(result.failure)||errorFailure(typeof result.detail==='string'?result.detail:'请求失败，请稍后重试'),response.status);
  return result as T;
}

export async function apiBlob(path:string,signal?:AbortSignal):Promise<Blob>{
  const response=await fetch(apiPath(path),{method:'GET',headers:{'X-FlowCraft-Local':'1','X-FlowCraft-Session':sessionToken},cache:'no-store',signal});
  if(!response.ok)throw new Error('阶段截图暂不可用');
  if(response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()!=='image/png')throw new Error('阶段截图格式不可用');
  const maximumBytes=8*1024*1024;
  const length=response.headers.get('Content-Length');
  if(length&&Number(length)>maximumBytes)throw new Error('阶段截图超出显示上限');
  const blob=await response.blob();
  if(blob.size>maximumBytes)throw new Error('阶段截图超出显示上限');
  const signature=new Uint8Array(await blob.slice(0,8).arrayBuffer());
  if(![137,80,78,71,13,10,26,10].every((value,index)=>signature[index]===value))throw new Error('阶段截图格式不可用');
  return blob;
}

export async function apiDownload(path:string,filename:string){
  const response=await fetch(apiPath(path),{headers:{'X-FlowCraft-Local':'1','X-FlowCraft-Session':sessionToken},cache:'no-store'});
  if(!response.ok)throw new Error('文件暂不可下载，请核对当前运行与产物。');
  const url=URL.createObjectURL(await response.blob());
  const link=document.createElement('a');
  link.href=url;
  link.download=filename;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),0);
}

export async function apiArtifactPreview(path:string,kind:'image'|'text',signal:AbortSignal):Promise<Blob>{
  const response=await fetch(apiPath(path),{headers:{'X-FlowCraft-Local':'1','X-FlowCraft-Session':sessionToken},cache:'no-store',signal});
  if(!response.ok)throw new Error('文件暂不可预览');
  const mime=response.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase();
  if(kind==='image'&&!['image/png','image/jpeg','image/webp','image/gif','image/bmp'].includes(mime||''))throw new Error('图片格式不可预览');
  const limit=8*1024*1024;
  if(Number(response.headers.get('Content-Length')||0)>limit)throw new Error('文件超出预览上限');
  const blob=await response.blob();
  if(blob.size>limit)throw new Error('文件超出预览上限');
  return blob;
}
