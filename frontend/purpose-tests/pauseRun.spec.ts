import {randomUUID} from 'node:crypto';
import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect,test} from '@playwright/test';
import type {APIRequestContext,Page,Response} from '@playwright/test';
import {action,tree} from '../tests/fileStudio';

const runStatus=(page:Page)=>page.locator('.studio-run-strip .run-status');
const postPath=(path:string)=>(response:Response)=>
  response.url().endsWith('/api/'+path)&&response.request().method()==='POST';

async function pauseWhileReading(page:Page,request:APIRequestContext,name:string){
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const suffix=randomUUID().slice(0,8);
  const nameWithSuffix=name+' '+suffix;
  const filename=nameWithSuffix+'.workflow.json';
  const filePath=join(workspace,filename);
  const gateStem='pause-gate-'+suffix;
  const target='pause-result-'+suffix+'.txt';
  await writeFile(join(workspace,gateStem+'.txt'),'本地核对材料\n');
  const workflow={schema_version:5,name:nameWithSuffix,nodes:[
    {id:'read_source',name:'读取交接资料',tool:'text.read',inputs:{path:'source.txt'}},
    {id:'read_stable',name:'读取核对依据',tool:'text.read',inputs:{path:'source.txt'}},
    {id:'pause_gate',name:'核对材料',tool:'text.read',inputs:{path:gateStem+'.txt'}},
    {id:'publish_result',name:'交付新副本',tool:'file.copy',inputs:{target}},
    {id:'drop_later',name:'待移除的节点',tool:'text.read',inputs:{path:'source.txt'}},
  ],bindings:[{source:{node:'read_source',output:'path'},target:{node:'publish_result',input:'source'}}],
    order:[{source:'read_source',target:'pause_gate'},{source:'read_stable',target:'pause_gate'},
      {source:'pause_gate',target:'publish_result'},{source:'pause_gate',target:'drop_later'}],
    deliverables:[{name:'交接副本',source:{node:'publish_result',output:'path'}}]};
  await writeFile(filePath,JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const admitted=page.waitForResponse(postPath('runs'));
  await action(page,'执行').click();
  const admission=await admitted;
  expect(admission.status(),await admission.text()).toBe(202);
  const {run_id}=await admission.json();
  const report=async()=>{
    const result=await request.get('/api/runs/'+run_id,{headers:{'X-FlowCraft-Session':session_token}});
    expect(result.ok(),await result.text()).toBe(true);
    return result.json();
  };
  try{
    await expect.poll(async()=>(await report()).nodes.pause_gate).toBe('RUNNING');
    const pauseResponse=page.waitForResponse(postPath('runs/'+run_id+'/pause'));
    await action(page,'暂停运行').click();
    const receipt=await pauseResponse;
    expect(receipt.status(),await receipt.text()).toBe(202);
    expect(await receipt.json()).toMatchObject({run_id,status:'PAUSING'});
    await expect(runStatus(page)).toHaveText('正在暂停');
    await expect(page.getByRole('region',{name:'运行状态说明'})).toContainText('「核对材料」正在执行');
    await expect(action(page,'编辑计划')).toHaveCount(0);
    await expect(readFile(join(workspace,target))).rejects.toMatchObject({code:'ENOENT'});
  }finally{
    await writeFile(join(workspace,gateStem+'.release'),'释放测试步骤\n');
  }
  await expect(runStatus(page)).toHaveText('已暂停');
  const checkpoint=await report();
  expect(checkpoint).toMatchObject({run_id,status:'PAUSED',nodes:{
    read_source:'SUCCEEDED',read_stable:'SUCCEEDED',pause_gate:'SUCCEEDED',publish_result:'PENDING',
  }});
  expect(checkpoint.checkpoint_id).toBeTruthy();
  await expect(readFile(join(workspace,target))).rejects.toMatchObject({code:'ENOENT'});
  return {run_id,report,checkpoint,workspace,target,filePath,filename,nameWithSuffix};
}

async function chooseSource(page:Page,id:string,filename:string){
  const node=page.getByTestId('task-'+id);
  await node.getByRole('button',{name:/来源文件/}).click();
  const picker=page.getByRole('dialog',{name:'选择来源文件'});
  await picker.getByRole('button',{name:filename,exact:true}).click();
  await picker.getByRole('button',{name:'用作节点输入'}).click();
  await expect(node.getByRole('button',{name:'来源文件 · '+filename})).toBeVisible();
}

test('pauses at the current step and continues the same run without editing',async({page,request})=>{
  const {run_id,report,checkpoint,workspace,target}=await pauseWhileReading(page,request,'继续暂停运行');
  const resumed=page.waitForResponse(postPath('runs/'+run_id+'/resume'));
  await action(page,'继续运行').click();
  const response=await resumed;
  expect(response.ok(),await response.text()).toBe(true);
  expect(response.request().postDataJSON()).toMatchObject({checkpoint_id:checkpoint.checkpoint_id});
  await expect(runStatus(page)).toHaveText('已完成');
  expect(await report()).toMatchObject({run_id,status:'SUCCEEDED',runtime:{model_calls:0}});
  expect(await readFile(join(workspace,target),'utf8')).toBe(await readFile(join(workspace,'source.txt'),'utf8'));
});

test('reopens a paused run, cancels a draft, and applies a reviewed change to the same run',async({page,request})=>{
  const {run_id,report,checkpoint,workspace,target,filePath,nameWithSuffix}=await pauseWhileReading(page,request,'编辑暂停运行');
  const authored=await readFile(filePath,'utf8');
  const browser=page.context();
  await page.close();
  const reopened=await browser.newPage();
  await reopened.goto('/');
  await reopened.getByRole('region',{name:'待处理的运行'}).getByRole('button',{name:new RegExp(nameWithSuffix+'.*已暂停')}).click();
  await expect(runStatus(reopened)).toHaveText('已暂停');
  await action(reopened,'编辑计划').click();
  await expect(reopened.getByRole('region',{name:'编辑暂停的计划'})).toBeVisible();
  await chooseSource(reopened,'read_source','replacement.txt');
  await action(reopened,'取消编辑').click();
  const discard=reopened.getByRole('dialog',{name:'放弃这次计划修改？'});
  await discard.getByRole('button',{name:'继续编辑'}).click();
  await expect(reopened.getByTestId('task-read_source')).toContainText('replacement.txt');
  await action(reopened,'取消编辑').click();
  await discard.getByRole('button',{name:'放弃修改'}).click();
  await expect(runStatus(reopened)).toHaveText('已暂停');
  await expect(reopened.getByTestId('task-read_source')).toContainText('source.txt');
  expect((await report()).checkpoint_id).toBe(checkpoint.checkpoint_id);
  expect(await readFile(filePath,'utf8')).toBe(authored);

  await action(reopened,'编辑计划').click();
  await chooseSource(reopened,'read_source','replacement.txt');
  await reopened.getByTestId('task-drop_later').locator('.purpose-card-title').click();
  await action(reopened,'移除节点').click();
  await expect(reopened.getByTestId('task-drop_later')).toHaveCount(0);
  await action(reopened,'添加节点').click();
  const library=reopened.getByRole('dialog',{name:'节点库'});
  await library.getByRole('combobox',{name:'读取文件方式'}).selectOption('text.read');
  await library.getByRole('button',{name:'添加读取文件'}).click();
  await chooseSource(reopened,'read_1','source.txt');

  const checked=reopened.waitForResponse(postPath('runs/'+run_id+'/paused-edit/preview'));
  await action(reopened,'检查修改影响').click();
  const previewResponse=await checked;
  expect(previewResponse.ok(),await previewResponse.text()).toBe(true);
  const preview=await previewResponse.json();
  expect(preview.invalidated_steps).toContain('read_source');
  expect(preview.retained_steps).toContain('read_stable');
  expect(preview.pending_steps).toContain('read_1');
  expect(preview.pending_steps).not.toContain('drop_later');
  const impact=reopened.getByRole('region',{name:'修改影响'});
  await expect(reopened.getByTestId('task-drop_later')).toHaveAttribute('data-change','removed');
  await expect(reopened.getByTestId('task-read_1')).toHaveAttribute('data-change','added');
  await impact.getByRole('button',{name:'展开明细'}).click();
  await expect(impact.getByRole('region',{name:'重新计算'})).toContainText('读取交接资料');
  await expect(impact.getByRole('region',{name:'保留结果'})).toContainText('读取核对依据');
  await expect(impact.getByRole('region',{name:'待执行'})).toContainText('读取文件');

  const applied=reopened.waitForResponse(postPath('runs/'+run_id+'/paused-edit'));
  const resumed=reopened.waitForResponse(postPath('runs/'+run_id+'/resume'));
  await action(reopened,'按新计划继续').click();
  const applyResponse=await applied;
  expect(applyResponse.ok(),await applyResponse.text()).toBe(true);
  const submitted=applyResponse.request().postDataJSON();
  expect(submitted.workflow.nodes.map((node:{id:string})=>node.id)).not.toContain('drop_later');
  expect(submitted.layout.positions).not.toHaveProperty('drop_later');
  expect(submitted.layout).toEqual(previewResponse.request().postDataJSON().layout);
  const revised=await applyResponse.json();
  expect(revised.checkpoint_id).not.toBe(checkpoint.checkpoint_id);
  const resumeResponse=await resumed;
  expect(resumeResponse.ok(),await resumeResponse.text()).toBe(true);
  expect(resumeResponse.request().postDataJSON()).toMatchObject({version:revised.version,checkpoint_id:revised.checkpoint_id});
  await expect(runStatus(reopened)).toHaveText('已完成');
  await expect(reopened.getByTestId('workflow-canvas').locator('[data-change]')).toHaveCount(0);
  expect(await report()).toMatchObject({run_id,status:'SUCCEEDED',runtime:{model_calls:0},
    nodes:{read_source:'SUCCEEDED',read_stable:'SUCCEEDED',read_1:'SUCCEEDED',publish_result:'SUCCEEDED'}});
  expect(await readFile(join(workspace,target),'utf8')).toBe(await readFile(join(workspace,'replacement.txt'),'utf8'));
  expect(await readFile(filePath,'utf8')).toBe(authored);
  await expect(reopened.getByRole('region',{name:'运行中的计划调整'})).toContainText('暂停后编辑');
});
