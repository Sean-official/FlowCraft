import {readFile,writeFile} from 'node:fs/promises';
import {dirname,join,resolve} from 'node:path';
import {expect,test} from '@playwright/test';
import type {APIRequestContext,Page} from '@playwright/test';
import {action,tree} from '../tests/fileStudio';
import type {Run} from '../src/runs/types';
import type {PurposeWorkflowSpec} from '../src/workflows/purpose/types';

const source=resolve('..','examples','goal-review');
const review=(page:Page)=>page.getByRole('region',{name:'核对业务要求'});
const impact=(page:Page)=>page.getByRole('region',{name:'修改影响',exact:true});
const status=(page:Page)=>page.locator('.studio-run-strip .run-status');

async function openExample(page:Page,request:APIRequestContext,name='作业用时核对',badDirectory=false){
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const file=join(workspace,name+'.workflow.json');
  const material=JSON.parse(await readFile(join(source,'作业用时核对.workflow.json'),'utf8'));
  material.filename=name+'.workflow.json';
  material.workflow.name=name;
  const result=name+'.csv';
  material.workflow.nodes.find((n:{id:string})=>n.id==='publish').inputs.target=result;
  if(badDirectory){
    const directory=JSON.parse(await readFile(join(source,'课程目录.json'),'utf8'));
    directory.本学期.records[2]=directory.本学期.records[1];
    const filename='不完整的课程目录.json';
    await writeFile(join(workspace,filename),JSON.stringify(directory));
    material.workflow.nodes.find((n:{id:string})=>n.id==='directory').inputs.path=filename;
  }
  const initial=JSON.stringify(material);
  for(const input of ['作业清单.csv','课程目录.json']){
    await writeFile(join(workspace,input),await readFile(join(source,input)));
  }
  await writeFile(file,initial);
  await page.goto('/');
  await tree(page).getByRole('button',{name:material.filename,exact:true}).click();
  await action(page,'查看计划').click();
  const dialog=page.getByRole('dialog',{name:'确认执行计划'});
  await expect(dialog).toContainText('按「预计分钟」求和');
  const admitted=page.waitForResponse(r=>r.url().endsWith('/api/runs')&&r.request().method()==='POST');
  await dialog.getByRole('button',{name:'按计划执行'}).click();
  const response=await admitted;
  expect(response.status(),await response.text()).toBe(202);
  const {run_id}=await response.json();
  const report=async():Promise<Run>=>{
    const r=await request.get('/api/runs/'+run_id,{headers:{'X-FlowCraft-Session':session_token}});
    expect(r.ok()).toBeTruthy();
    return r.json();
  };
  const events=async()=> (await readFile(join(dirname(workspace),'.runtime','workflows',run_id,'events.jsonl'),'utf8'))
    .trim().split('\n').map(l=>JSON.parse(l)).filter(e=>e.kind==='node_started').map(e=>e.node);
  await expect(review(page)).toBeVisible({timeout:25000});
  return {file,result:join(workspace,result),initial,run_id,report,events};
}

test('goal mismatch can be inspected and repaired without replaying existing work',async({page,request},testInfo)=>{
  const {file,result,initial,run_id,report,events}=await openExample(page,request);
  const before=await report();
  expect(before).toMatchObject({run_id,status:'PAUSED',goal_review:{kind:'sum',step:'total'}});
  await expect(status(page)).toHaveText('需人工核对');
  await expect(review(page)).toContainText('合计 121');
  await expect(review(page)).toContainText('合计 85');
  await expect(page.getByRole('button',{name:'继续运行',exact:true})).toHaveCount(0);
  await expect(readFile(result)).rejects.toMatchObject({code:'ENOENT'});
  const started=await events();
  expect(started).toHaveLength(6);
  await page.screenshot({path:testInfo.outputPath('goal-review.png'),animations:'disabled'});
  await review(page).getByRole('button',{name:'预览建议修改'}).click();
  await expect(impact(page)).toContainText('原有冲突已解决');
  await expect(impact(page)).toContainText('保留 6 步');
  await expect(impact(page)).toContainText('合计 121 · 3 组 → 合计 85 · 3 组');
  await expect(page.getByTestId('task-total')).toHaveAttribute('data-change','changed');
  await expect(impact(page).getByRole('region',{name:'新计划依赖图'})).toHaveCount(0);
  await expect(impact(page)).toContainText('预计分钟');
  await expect(impact(page)).toContainText('已用分钟');
  expect((await report()).checkpoint_id).toBe(before.checkpoint_id);
  expect(await events()).toEqual(started);
  await page.screenshot({path:testInfo.outputPath('goal-preview.png'),animations:'disabled'});
  await action(page,'按新计划继续').click();
  await expect(status(page)).toHaveText('已完成',{timeout:25000});
  const completed=await report();
  expect(completed).toMatchObject({run_id,status:'SUCCEEDED',task_progress:{state:'VERIFIED',verified:5,total:5}});
  expect(completed.goal_review).toBeUndefined();
  expect(await events()).toEqual([...started,'total','publish']);
  expect(await readFile(file,'utf8')).toBe(initial);
  const csv=await readFile(result,'utf8');
  for(const entry of ['操作系统,50','数据库,25','计算机网络,10'])expect(csv).toContain(entry);
  await page.screenshot({path:testInfo.outputPath('goal-success.png'),animations:'disabled'});
});

test('manual edits cannot bypass a mismatch and a deliberate requirement change is shown',async({page,request})=>{
  const {report,events,file,initial}=await openExample(page,request,'调整用时要求');
  const pause=await report();
  const started=await events();
  await review(page).getByRole('button',{name:'手动调整计划'}).click();
  await action(page,'检查修改影响').click();
  await expect(impact(page)).toContainText('仍需核对');
  await expect(action(page,'按新计划继续')).toBeDisabled();
  await action(page,'关闭预览').click();
  const settings=page.getByRole('tabpanel',{name:'节点配置'});
  await settings.getByRole('button',{name:'编辑求和列要求'}).click();
  await settings.getByLabel('要求求和的列').fill('已用分钟');
  await settings.getByRole('button',{name:'保存要求'}).click();
  await action(page,'检查修改影响').click();
  await expect(impact(page)).toContainText('本次修改会改变核对要求');
  await expect(impact(page).getByRole('table')).toContainText('核对要求');
  expect((await report()).checkpoint_id).toEqual(pause.checkpoint_id);
  await action(page,'确认要求变更并继续').click();
  await expect(status(page)).toHaveText('已完成',{timeout:22000});
  expect(await events()).toEqual([...started,'total','publish']);
  expect(await readFile(file,'utf8')).toBe(initial);
  const final=await report();
  expect(final.task_progress?.items).toContainEqual(expect.objectContaining({kind:'business',state:'VERIFIED',label:'按「已用分钟」求和'}));
});

test('changing one branch fixes an incomplete directory and exposes the next independent check',async({page,request},testInfo)=>{
  const {report,events,result,run_id}=await openExample(page,request,'补齐课程目录',true);
  await expect(review(page)).toContainText('1 行未匹配，1 行匹配多条');
  await expect(review(page).getByRole('button',{name:'预览建议修改'})).toHaveCount(0);
  expect(await events()).not.toContain('match');
  await review(page).getByRole('button',{name:'手动调整计划'}).click();
  await page.getByRole('tabpanel',{name:'节点配置'}).getByRole('combobox',{name:'选择节点'}).selectOption('directory');
  await page.getByTestId('task-directory').getByRole('button',{name:/来源文件/}).click();
  const picker=page.getByRole('dialog',{name:'选择来源文件'});
  await picker.getByRole('button',{name:'课程目录.json',exact:true}).click();
  await picker.getByRole('button',{name:'用作节点输入'}).click();
  await action(page,'检查修改影响').click();
  await expect(impact(page)).toContainText('保留 2 步 · 重算 2 步 · 待执行 4 步');
  await expect(impact(page)).toContainText('材料就绪后核对');
  await expect(page.getByTestId('task-todo')).toContainText('保留结果');
  await expect(page.getByTestId('task-directory')).toContainText('重新计算');
  await expect(page.getByTestId('task-directory')).toHaveAttribute('data-change','changed');
  await expect(impact(page).getByRole('button',{name:'展开明细'})).toBeVisible();
  await page.screenshot({path:testInfo.outputPath('goal-branch.png'),animations:'disabled'});
  await action(page,'按新计划继续').click();
  await expect(review(page)).toContainText('合计 121',{timeout:22000});
  await expect(readFile(result)).rejects.toMatchObject({code:'ENOENT'});
  await review(page).getByRole('button',{name:'预览建议修改'}).click();
  await action(page,'按新计划继续').click();
  await expect(status(page)).toHaveText('已完成',{timeout:22000});
  const calls=await events();
  for(const step of ['items','todo','match','rows','total','publish'])expect(calls.filter(x=>x===step)).toHaveLength(1);
  for(const step of ['directory','term'])expect(calls.filter(x=>x===step)).toHaveLength(2);
  expect((await report()).run_id).toEqual(run_id);
});

test('setting and removing business requirements preserves the original operation parameters', async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const name='编辑核对要求';
  const filename=name+'.workflow.json';
  const file=join(workspace,filename);
  const example=JSON.parse(await readFile(join(source,'作业用时核对.workflow.json'),'utf8'));
  const workflow:PurposeWorkflowSpec=example.workflow;
  for(const step of workflow.nodes)if(!step.kind)delete step.goal_checks;
  const operation=(doc:PurposeWorkflowSpec,id:string)=>doc.nodes.find(n=>n.id===id&&!n.kind);
  const saved=async(id:string)=>{
    const doc=JSON.parse(await readFile(file,'utf8')).workflow;
    const step=operation(doc,id);
    expect(step?.inputs).toEqual(operation(workflow,id)?.inputs);
    return step&&!step.kind?step.goal_checks??[]:[];
  };
  await writeFile(file,JSON.stringify({...example,filename,workflow:{...workflow,name}}));
  const open=async()=>{
    await page.goto('/');
    await tree(page).getByRole('button',{name:filename,exact:true}).click();
    await page.getByTestId('task-total').locator('.purpose-card-title').click();
  };
  await open();
  const panel=page.getByRole('tabpanel',{name:'节点配置'});
  const options=panel.locator('.goal-settings');
  const select=async(id:string)=>{
    await panel.getByRole('combobox',{name:'选择节点'}).selectOption(id);
    await options.locator('summary').click();
  };
  await options.locator('summary').click();
  await options.getByRole('button',{name:'求和列'}).click();
  await options.getByLabel('要求求和的列').fill('预计分钟');
  await options.getByRole('button',{name:'保存要求'}).click();
  await expect.poll(()=>saved('total')).toEqual([{kind:'sum',column:'预计分钟'}]);
  await select('todo');
  await options.getByRole('button',{name:'筛选条件'}).click();
  await options.getByLabel('要求筛选的列').fill('提交状态');
  await options.getByLabel('应等于的文字').fill('待提交');
  await options.getByRole('button',{name:'保存要求'}).click();
  await expect.poll(()=>saved('todo')).toEqual([{kind:'filter_eq',column:'提交状态',value:'待提交'}]);
  await select('match');
  await options.getByRole('checkbox',{name:'左表每行在右表恰好匹配一行'}).check();
  await expect.poll(()=>saved('match')).toEqual([{kind:'match_once'}]);
  await options.getByRole('button',{name:'核对记录编号（可选）'}).click();
  await options.getByLabel('左表的记录编号列').fill('作业编号');
  await options.getByRole('button',{name:'保存要求'}).click();
  await expect.poll(()=>saved('match')).toEqual([{kind:'match_once',row_id:'作业编号'}]);
  await options.getByRole('button',{name:'移除编号核对'}).click();
  await expect.poll(()=>saved('match')).toEqual([{kind:'match_once'}]);
  await select('term');
  await options.getByRole('button',{name:'提取路径'}).click();
  await options.getByLabel('第 1 层字段名').fill('本学期');
  await options.getByRole('button',{name:'下一层'}).click();
  await options.getByLabel('第 2 层类型').selectOption('index');
  await options.getByLabel('第 2 层序号').fill('1');
  await options.getByRole('button',{name:'保存要求'}).click();
  await expect.poll(()=>saved('term')).toEqual([{kind:'selection',path:['本学期',0]}]);
  await open();
  await expect(options).toContainText('按「预计分钟」求和');
  await options.getByRole('button',{name:'移除求和列要求'}).click();
  await expect.poll(()=>saved('total')).toEqual([]);
});
