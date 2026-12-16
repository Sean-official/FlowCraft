import {randomUUID} from 'node:crypto';
import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect,test} from '@playwright/test';
import type {APIRequestContext,Page,Response} from '@playwright/test';
import type {Run,RunEvent} from '../src/runs/types';
import {action,tree} from '../tests/fileStudio';

const sourceText='本次已核验的交接材料\n';
const runStatus=(page:Page)=>page.locator('.studio-run-strip .run-status');
const details=(page:Page)=>page.getByRole('region',{name:'运行状态说明'});
const postPath=(path:string)=>(response:Response)=>
  response.url().endsWith('/api/'+path)&&response.request().method()==='POST';

async function startPaused(page:Page,request:APIRequestContext,{second=false,existing=false}={}){
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const headers={'X-FlowCraft-Session':session_token,'X-FlowCraft-Local':'1'};
  const suffix=randomUUID().slice(0,8);
  const name='导出前停点 '+suffix;
  const filename=name+'.workflow.json';
  const source='material-'+suffix+'.txt';
  const target='handoff-'+suffix+'.txt';
  const secondTarget='archive-'+suffix+'.txt';
  const read={node:'read',output:'path'};
  const workflow={schema_version:5,name,nodes:[
    {id:'read',name:'读取核验材料',tool:'text.read',inputs:{path:source}},
    {id:'publish',name:'发布交接副本',tool:'file.copy',inputs:{target}},
    ...(second?[{id:'archive',name:'归档交接材料',tool:'file.copy',inputs:{target:secondTarget}}]:[]),
  ],bindings:[
    {source:read,target:{node:'publish',input:'source'}},
    ...(second?[{source:read,target:{node:'archive',input:'source'}}]:[]),
  ],order:second?[{source:'publish',target:'archive'}]:[],
    deliverables:[{name:'交接副本',source:{node:'publish',output:'path'}}]};

  await writeFile(join(workspace,source),sourceText);
  if(existing)await writeFile(join(workspace,target),'已有的交接副本\n');
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const validated=page.waitForResponse(postPath('validate'));
  await action(page,'查看计划').click();
  const validation=await validated;
  expect(validation.ok(),await validation.text()).toBe(true);
  const {version,schedule}=await validation.json();
  const plan=page.getByRole('dialog',{name:'确认执行计划'});
  const first=plan.getByRole('checkbox',{name:'执行此步前暂停 · 发布交接副本'});
  await first.press('Space');
  await expect(first).toBeChecked();
  if(second){
    const preset=plan.getByRole('button',{name:'选中保存文件的步骤（2）'});
    const clear=plan.getByRole('button',{name:'清除停点'});
    const readStop=plan.getByRole('checkbox').first();
    await readStop.check();
    await preset.press('Enter');
    await expect(plan.getByRole('status')).toHaveText('已选 3 个停点');
    await clear.press('Space');
    await expect(plan.getByRole('checkbox',{checked:true})).toHaveCount(0);
    await preset.press('Space');
    await expect(readStop).not.toBeChecked();
    await expect(plan.getByRole('checkbox',{name:'执行此步前暂停 · 归档交接材料'})).toBeChecked();
    await expect(first).toBeChecked();
  }

  const admitted=page.waitForResponse(postPath('runs'));
  await plan.getByRole('button',{name:'按计划执行'}).click();
  const admission=await admitted;
  expect(admission.status(),await admission.text()).toBe(202);
  expect(admission.request().postDataJSON()).toMatchObject({version,pause_before:schedule.slice(1)});
  const {run_id}=await admission.json();
  const runPath='/api/runs/'+run_id;
  const report=async():Promise<Run>=>{
    const result=await request.get(runPath,{headers});
    expect(result.ok(),await result.text()).toBe(true);
    return result.json();
  };
  const startedAt=async()=>{
    const log=await readFile(join(workspace,'..','.runtime','workflows',run_id,'events.jsonl'),'utf8');
    const events:RunEvent[]=log.trim().split(/\r?\n/).map(line=>JSON.parse(line));
    return events.filter(event=>event.kind==='node_started').map(event=>event.node);
  };
  await expect(runStatus(page)).toHaveText('已暂停');
  const paused=await report();
  expect(paused).toMatchObject({run_id,status:'PAUSED',paused_before:'publish',nodes:{read:'SUCCEEDED',publish:'PENDING'}});
  expect(paused.checkpoint_id).toBeTruthy();
  expect(await startedAt()).toEqual(['read']);
  await expect(details(page)).toContainText('已到达预设停点');
  await expect(details(page)).toContainText('下一步 发布交接副本');
  await expect(details(page)).toContainText('预计写入 '+target);
  await expect(page.getByTestId('task-publish')).toHaveAttribute('data-execution-state','PAUSED');
  const stopped=page.getByTestId('task-publish');
  await expect(stopped).toContainText('继续后执行这一步');
  await expect(stopped.locator('.operation-controls')).toHaveCount(0);
  await expect(stopped.getByRole('button',{name:/已暂停，查看运行详情/})).toBeVisible();
  return {workspace,source,target,secondTarget,name,run_id,runPath,headers,report,paused,startedAt};
}

test('reopens a fast stopped run and consumes each selected breakpoint once',async({page,request})=>{
  const {workspace,target,secondTarget,name,run_id,report,paused,startedAt}=await startPaused(page,request,{second:true});
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
  expect(paused.pause_before).toEqual(['archive']);
  await expect(page.getByRole('region',{name:'步骤进度'}).getByRole('listitem').filter({hasText:'归档交接材料'}))
    .toContainText('执行此步前暂停');
  const browser=page.context();
  await page.close();
  const reopened=await browser.newPage();
  await reopened.goto('/');
  await reopened.getByRole('region',{name:'待处理的运行'}).getByRole('button',{name:new RegExp(name+'.*已暂停')}).click();
  await expect(runStatus(reopened)).toHaveText('已暂停');
  await expect(reopened.getByLabel('选择运行')).toHaveValue(run_id);
  await expect(details(reopened)).toContainText('已完成 1/3 步');
  expect((await report()).checkpoint_id).toBe(paused.checkpoint_id);
  await expect(readFile(join(workspace,secondTarget))).rejects.toHaveProperty('code','ENOENT');

  const requestBodies:unknown[]=[];
  reopened.on('request',incoming=>{
    if(incoming.method()==='POST'&&incoming.url().endsWith('/api/runs/'+run_id+'/resume'))requestBodies.push(incoming.postDataJSON());
  });
  const continued=reopened.waitForResponse(postPath('runs/'+run_id+'/resume'));
  await action(reopened,'继续运行').evaluate(element=>{
    const button=element as HTMLButtonElement;
    button.click();
    button.click();
  });
  expect((await continued).status()).toBe(202);
  await expect.poll(async()=>(await report()).paused_before).toBe('archive');
  await expect(details(reopened)).toContainText('已完成 2/3 步');
  await expect(details(reopened)).toContainText('下一步 归档交接材料');
  expect(requestBodies).toMatchObject([{checkpoint_id:paused.checkpoint_id}]);
  expect(await startedAt()).toEqual(['read','publish']);
  expect(await readFile(join(workspace,target),'utf8')).toBe(sourceText);
  await expect(readFile(join(workspace,secondTarget))).rejects.toHaveProperty('code','ENOENT');

  await action(reopened,'继续运行').click();
  await expect(runStatus(reopened)).toHaveText('已完成');
  expect(await startedAt()).toEqual(['read','publish','archive']);
  expect((await report()).pause_before).toEqual([]);
  expect(await readFile(join(workspace,secondTarget),'utf8')).toBe(sourceText);
});

test('keeps overwrite approval separate from a breakpoint on the same step',async({page,request})=>{
  const {workspace,target,paused,report}=await startPaused(page,request,{existing:true});
  expect(paused.pending_approval).toBeNull();
  await action(page,'继续运行').click();
  const dialog=page.getByRole('dialog',{name:'确认覆盖已有文件'});
  await expect(dialog).toBeVisible();
  await dialog.getByRole('button',{name:'稍后处理审批'}).click();
  await expect(runStatus(page)).toHaveText('等待审批');
  await expect(details(page)).toContainText('目标文件已存在');
  await expect(details(page)).toContainText(target);
  await expect(action(page,'继续运行')).toHaveCount(0);
  await expect(action(page,'暂停运行')).toHaveCount(0);
  expect(await readFile(join(workspace,target),'utf8')).toBe('已有的交接副本\n');
  expect((await report()).pending_approval?.target).toContain(target);

  await action(page,'审阅覆盖操作').click();
  await dialog.getByRole('button',{name:'批准覆盖并继续'}).click();
  await expect(runStatus(page)).toHaveText('已完成');
  expect(await readFile(join(workspace,target),'utf8')).toBe(sourceText);
});

test('blocks recovery after an input changes and disallows resuming after cancel',async({page,request})=>{
  const {workspace,source,target,runPath,headers,report,paused,startedAt}=await startPaused(page,request);
  await writeFile(join(workspace,source),'停点之后更新的材料\n');
  await action(page,'继续运行').click();
  await expect.poll(async()=>(await report()).failure?.code).toBe('RESOURCE_CHANGED');
  await expect(runStatus(page)).toHaveText('已暂停');
  await expect(page.getByTestId('failure-details')).toContainText('文件或版本已发生变化');
  expect(await startedAt()).toEqual(['read']);
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');

  await action(page,'取消运行').click();
  const decision=page.getByRole('dialog',{name:'确定取消这次运行？'});
  await expect(decision.getByRole('button',{name:'保留进度'})).toBeFocused();
  await decision.press('Escape');
  await expect(runStatus(page)).toHaveText('已暂停');
  expect((await report()).checkpoint_id).toBe(paused.checkpoint_id);
  await action(page,'取消运行').click();
  await decision.getByRole('button',{name:'确认取消运行'}).click();
  await expect(runStatus(page)).toHaveText('已取消');
  await expect(action(page,'继续运行')).toHaveCount(0);
  const attempted=await request.post(runPath+'/resume',{headers,data:{
    version:paused.version,checkpoint_id:paused.checkpoint_id,request_id:randomUUID(),
  }});
  expect(attempted.status()).toBe(409);
  expect(await startedAt()).toEqual(['read']);
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
});
