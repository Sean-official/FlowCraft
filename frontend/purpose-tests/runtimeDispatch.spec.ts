import {expect,test,type APIRequestContext,type Page} from '@playwright/test';
import {createHash} from 'node:crypto';
import {copyFile,readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expectSaved,tree} from '../tests/fileStudio';

const instruction='筛选待提交的作业';
const exactTable='任务,提交状态\n作业甲,待提交\n作业乙,已提交\n';
const changedTable='任务,交付进度,审核意见\n作业甲,待提交,已提交\n作业乙,已提交,待提交\n';
const filter={kind:'filter_eq',column:'提交状态',value:'待提交'} as const;
const selection={kind:'selection',path:['本学期']} as const;

async function fixture(request:APIRequestContext,options:{
  name:string; data:string; dispatch?:typeof filter|typeof selection; upstream?:boolean; legacy?:boolean;
}) {
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const headers={'X-FlowCraft-Session':session_token,'X-FlowCraft-Local':'1'};
  const name=options.name;
  const json=options.dispatch?.kind==='selection';
  const filename=name+'.workflow.json',source=name+(json?'.json':'.csv');
  const file=join(workspace,filename);
  const ref={path:source,sha256:createHash('sha256').update(options.data).digest('hex')};
  await writeFile(join(workspace,source),options.data);
  const tool=json?'json.select':'data.transform';
  const material={kind:json?'json':'table',label:json?'学期活动':'作业表',...(!options.upstream?{value:ref}:{})};
  const node={id:'process',kind:'content',instruction:options.legacy?'保留待检修的记录，输出列和记录。':
    json?'提取本学期的活动':instruction,inputs:{source:material},output:{kind:'json'},
    agent:{tools:[tool],initial_tools:[tool],max_model_calls:1,max_tool_calls:1,max_tokens:16384,
      ...(options.dispatch?{dispatch:options.dispatch}:{})}};
  const nodes=options.upstream?[{id:'read',name:'读取作业表',tool:'file.inspect',inputs:{path:ref}},node]:[node];
  const workflow={schema_version:5,name,nodes,bindings:options.upstream?
    [{source:{node:'read',output:'path'},target:{node:'process',input:'source'}}]:[],
    order:[],deliverables:[{name:'处理结果',source:{node:'process',output:'path'}}]};
  await writeFile(file,JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  const report=async(runId:string)=>{
    const response=await request.get('/api/runs/'+runId,{headers});
    expect(response.ok()).toBe(true);
    return response.json();
  };
  const artifact=async(runId:string)=>{
    const response=await request.get(`/api/artifacts/${runId}/process`,{headers});
    expect(response.ok()).toBe(true);
    return response.json();
  };
  return {filename,file,source,workspace,report,artifact};
}

async function openWorkflow(page:Page,filename:string) {
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
}

async function openSettings(page:Page) {
  await page.getByTestId('task-process').locator('.purpose-card-title').click();
  const settings=page.getByRole('tabpanel',{name:'节点配置'});
  await expect(settings).toBeVisible();
  return settings;
}

async function startFromDialog(page:Page,authorized:boolean) {
  const dialog=page.getByRole('dialog');
  const permission=dialog.getByRole('checkbox',{name:/允许 AI 在本地规则无法匹配时提出建议/});
  await expect(permission).not.toBeChecked();
  if(authorized)await permission.check();
  const start=dialog.getByRole('button',{name:authorized?'授权并执行':'按计划执行',exact:true});
  await expect(start).toBeEnabled();
  const started=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/runs'));
  await start.click();
  const response=await started;
  expect(response.ok(),await response.text()).toBe(true);
  const body=response.request().postDataJSON();
  expect(body.allow_model_content===true).toBe(authorized);
  const {run_id}=await response.json();
  return run_id as string;
}

async function finished(page:Page) {
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已完成',{timeout:20000});
}

test('从原有材料工具方式编辑本地优先规则，保存并重新打开后无需授权 AI 即可运行',async({page,request},testInfo)=>{
  const setup=await fixture(request,{name:'配置待提交作业',data:exactTable});
  await openWorkflow(page,setup.filename);
  let settings=await openSettings(page);
  const mode=settings.getByRole('combobox',{name:'执行方式',exact:true});
  await expect(mode.locator('option:checked')).toHaveText('根据材料选择工具，交付 JSON');
  await mode.selectOption({label:'本地优先，按需委派'});
  await settings.getByRole('combobox',{name:'处理方式',exact:true}).selectOption({label:'筛选记录'});
  await settings.getByRole('textbox',{name:'目标列名',exact:true}).fill(filter.column);
  await settings.getByRole('textbox',{name:'目标值',exact:true}).fill(filter.value);
  await settings.getByRole('button',{name:'应用委派设置',exact:true}).click();
  await expectSaved(page);
  await expect.poll(async()=>JSON.parse(await readFile(setup.file,'utf8')).workflow.nodes[0].agent.dispatch).toEqual(filter);
  const authored=await readFile(setup.file,'utf8');
  const saved=JSON.parse(authored).workflow.nodes[0];
  expect(saved.agent.tools).toContain('data.transform');
  expect(saved.output.kind).toBe('json');
  expect(saved.inputs.source.value.path).toBe(setup.source);
  await openWorkflow(page,setup.filename);
  settings=await openSettings(page);
  await expect(settings.getByRole('combobox',{name:'执行方式',exact:true}).locator('option:checked')).toHaveText('本地优先，按需委派');
  await expect(settings.getByRole('textbox',{name:'目标列名',exact:true})).toHaveValue(filter.column);
  await expect(settings.getByRole('textbox',{name:'目标值',exact:true})).toHaveValue(filter.value);
  await page.screenshot({path:testInfo.outputPath('dispatch-settings.png')});
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const grant=page.getByRole('dialog');
  await expect(grant.getByRole('checkbox',{name:/允许 AI 在本地规则无法匹配时提出建议/})).toBeVisible();
  const scope=grant.getByRole('list',{name:'内容处理材料和授权范围'});
  await expect(scope.getByText(instruction,{exact:true})).toBeVisible();
  await expect(scope).toContainText(filter.column);
  await expect(grant).not.toContainText('作业甲');
  await page.screenshot({path:testInfo.outputPath('dispatch-optional-authorization.png')});
  const runId=await startFromDialog(page,false);
  await finished(page);
  const report=await setup.report(runId);
  expect(report.status).toBe('SUCCEEDED');
  expect(report.runtime.model_calls).toBe(0);
  expect(report.business_agents.process.steps.process.decision.dispatch).toMatchObject({route:'local',choice:filter.column});
  expect(await setup.artifact(runId)).toEqual({columns:['任务','提交状态'],records:[{任务:'作业甲',提交状态:'待提交'}]});
  expect(await readFile(setup.file,'utf8')).toBe(authored);
  const timeline=page.getByRole('region',{name:'步骤进度'});
  await expect(timeline).toContainText('本地工具');
  await page.screenshot({path:testInfo.outputPath('dispatch-local-completed.png')});
});

for(const authorized of [false,true]){
  test(authorized?'获准 AI 只提出字段建议，操作者可改选并继续同一次运行':'字段变更时无 AI 授权，由人工选择并继续同一次运行',async({page,request},testInfo)=>{
    const setup=await fixture(request,{name:authorized?'核对 AI 委派建议':'核对变化后的作业表',data:changedTable,dispatch:filter,upstream:true});
    const authored=await readFile(setup.file,'utf8');
    await openWorkflow(page,setup.filename);
    await page.getByRole('button',{name:authorized?'查看计划':'执行',exact:true}).click();
    const runId=await startFromDialog(page,authorized);
    const panel=page.getByRole('region',{name:'运行计划需要你的决定'});
    const continueButton=panel.getByRole('button',{name:'确认选择并继续',exact:true});
    await expect(panel).toContainText('提交状态',{timeout:20000});
    await expect(panel.getByRole('radio',{name:/交付进度/})).toBeVisible();
    await expect(panel.getByRole('radio',{name:/审核意见/})).toBeVisible();
    await expect(panel).not.toContainText('作业甲');
    await expect(panel.getByRole('button',{name:'拒绝并停止运行'})).toBeVisible();
    await expect(panel.getByText('匹配 1 行，共 2 行',{exact:true})).toHaveCount(2);
    const paused=await setup.report(runId);
    expect(paused.status).toBe('NEEDS_REVIEW');
    expect(paused.runtime.model_calls).toBe(authorized?1:0);
    expect(paused.plan_decision).toMatchObject({kind:'material_dispatch',option_labels:{'1':'交付进度','2':'审核意见'},decline_option:'decline_dispatch'});
    expect(paused.nodes.read).toBe('SUCCEEDED');
    expect(paused.outputs.process).toBeUndefined();
    if(authorized){
      expect(paused.plan_decision.recommended).toBe('2');
      await expect(panel.getByRole('radio',{name:/审核意见.*AI 建议/})).toBeChecked();
    }else{
      expect(paused.plan_decision.recommended).toBeFalsy();
      await expect(panel.getByRole('radio',{name:/AI 建议/})).toHaveCount(0);
      await expect(continueButton).toBeDisabled();
    }
    await page.screenshot({path:testInfo.outputPath('dispatch-review.png')});
    await page.goto('/?run='+runId);
    await expect(panel.getByRole('radio',{name:/交付进度/})).toBeVisible();
    await panel.getByRole('radio',{name:/交付进度/}).check();
    await expect(continueButton).toBeEnabled();
    await page.screenshot({path:testInfo.outputPath('dispatch-human-choice.png')});
    const resumed=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith(`/api/runs/${runId}/resume`));
    await continueButton.click();
    const response=await resumed;
    expect(response.ok(),await response.text()).toBe(true);
    await finished(page);
    const report=await setup.report(runId);
    expect(report.run_id).toBe(runId);
    expect(report.status).toBe('SUCCEEDED');
    expect(report.runtime.model_calls).toBe(authorized?1:0);
    expect(report.events.filter((e:{kind:string;node?:string})=>e.kind==='node_started'&&e.node==='read')).toHaveLength(1);
    expect(report.business_agents.process.steps.process.decision.dispatch).toMatchObject({route:authorized?'agent':'human',confirmed:true,choice:'交付进度'});
    expect(await setup.artifact(runId)).toEqual({columns:['任务','交付进度','审核意见'],records:[{任务:'作业甲',交付进度:'待提交',审核意见:'已提交'}]});
    expect(await readFile(setup.file,'utf8')).toBe(authored);
    await page.reload();
    await finished(page);
    const timeline=page.getByRole('region',{name:'步骤进度'});
    await expect(timeline).toContainText(authorized?'AI 委派':'人工确认');
    await expect(timeline).toContainText('交付进度');
    await expect(timeline).toContainText('已人工确认');
    await page.screenshot({path:testInfo.outputPath('dispatch-completed.png')});
  });
}

test('精确 JSON 路径在本地提取，AI 可选授权不触发建议',async({page,request},testInfo)=>{
  const data={本学期:[{活动:'读书会'}],上学期:[{活动:'社团交流'}]};
  const setup=await fixture(request,{name:'提取本学期活动',data:JSON.stringify(data),dispatch:selection});
  await openWorkflow(page,setup.filename);
  const settings=await openSettings(page);
  await expect(settings.getByRole('combobox',{name:'执行方式',exact:true}).locator('option:checked')).toHaveText('本地优先，按需委派');
  await expect(settings.getByRole('combobox',{name:'处理方式',exact:true}).locator('option:checked')).toHaveText('提取 JSON 路径');
  await expect(settings.getByRole('textbox',{name:'第 1 层字段名'})).toHaveValue('本学期');
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const runId=await startFromDialog(page,true);
  await finished(page);
  const report=await setup.report(runId);
  expect(report.runtime.model_calls).toBe(0);
  expect(report.business_agents.process.steps.process.decision.dispatch.route).toBe('local');
  expect(await setup.artifact(runId)).toEqual(data.本学期);
  await page.screenshot({path:testInfo.outputPath('dispatch-json-completed.png')});
});

test('原有根据材料选择工具的流程继续要求内容模型授权',async({page,request})=>{
  const setup=await fixture(request,{name:'原有材料工具处理',legacy:true,data:'item,status\npump,open\nfan,closed\n'});
  await openWorkflow(page,setup.filename);
  const settings=await openSettings(page);
  await expect(settings.getByRole('combobox',{name:'执行方式',exact:true}).locator('option:checked')).toHaveText('根据材料选择工具，交付 JSON');
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const dialog=page.getByRole('dialog');
  const permission=dialog.getByRole('checkbox',{name:/允许模型读取本次内容处理的材料/});
  const start=dialog.getByRole('button',{name:'授权并执行'});
  await expect(dialog.getByRole('checkbox',{name:/允许 AI 在本地规则无法匹配时提出建议/})).toHaveCount(0);
  await expect(start).toBeDisabled();
  await permission.check();
  const started=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/runs'));
  await start.click();
  const response=await started;
  expect(response.ok(),await response.text()).toBe(true);
  expect(response.request().postDataJSON().allow_model_content).toBe(true);
  const {run_id}=await response.json();
  await finished(page);
  const report=await setup.report(run_id);
  expect(report.runtime.model_calls).toBe(1);
  expect(report.business_agents.process.steps.process.decision.dispatch).toBeUndefined();
  expect(await setup.artifact(run_id)).toEqual({columns:['item','status'],records:[{item:'pump',status:'open'}]});
});

test('按需整理待交作业，只委派课程分支，核对后汇总两路材料',async({page,request},testInfo)=>{
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const filename='按需整理待交作业.workflow.json';
  for(const name of [filename,'作业清单.csv','课程目录.json']){
    await copyFile(join('..','examples','runtime-dispatch',name),join(workspace,name));
  }
  await openWorkflow(page,filename);
  await page.getByRole('button',{name:'项目侧栏'}).click();
  await expect(page.getByTestId('task-rows')).toContainText('匹配成功的记录');
  await expect(page.getByTestId('task-match')).toContainText('左表每行恰好匹配一条记录');
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  await expect(page.getByRole('dialog')).toContainText('提取 · 匹配成功的记录');
  const id=await startFromDialog(page,true);
  const panel=page.getByRole('region',{name:'运行计划需要你的决定'});
  await expect(panel.getByRole('radio',{name:/在读课程.*AI 建议/})).toBeChecked({timeout:20000});
  await expect(panel).toContainText('3 条记录，2 列');
  await expect(panel).toContainText('2 条记录，2 列');
  await expect(page.getByTestId('task-todo').locator('[data-dispatch="local"]')).toBeVisible();
  await expect(page.getByTestId('task-term').locator('[data-dispatch="agent"]')).toHaveText('AI 建议');
  await expect(page.getByTestId('task-term').locator('.purpose-card-title')).toHaveText('提取信息');
  await expect(page.getByTestId('task-term')).toContainText('需人工核对');
  const result=join(workspace,'待交作业用时.csv');
  await expect(readFile(result)).rejects.toHaveProperty('code','ENOENT');
  await page.screenshot({path:testInfo.outputPath('dispatch-branches.png'),animations:'disabled'});
  await panel.getByRole('button',{name:'确认选择并继续'}).click();
  await finished(page);
  const report=await (await request.get('/api/runs/'+id,{headers:{'X-FlowCraft-Session':session_token}})).json();
  expect(report.runtime.model_calls).toBe(1);
  expect(report.business_agents.todo.steps.todo.decision.dispatch.route).toBe('local');
  expect(report.business_agents.term.steps.term.decision.dispatch).toMatchObject({route:'agent',choice:'在读课程',confirmed:true});
  const csv=await readFile(result,'utf8');
  for(const record of ['操作系统,50','数据库,25','计算机网络,10'])expect(csv).toContain(record);
  await page.screenshot({path:testInfo.outputPath('dispatch-branches-done.png'),animations:'disabled'});
});

test('拒绝处理依据即停止，未确认的结果不能进入交付',async({page,request})=>{
  const setup=await fixture(request,{name:'拒绝推断未知列',data:changedTable,dispatch:filter});
  await openWorkflow(page,setup.filename);
  await page.getByRole('button',{name:'执行',exact:true}).click();
  const id=await startFromDialog(page,false);
  const panel=page.getByRole('region',{name:'运行计划需要你的决定'});
  await panel.getByRole('button',{name:'拒绝并停止运行'}).click();
  await expect.poll(async()=>(await setup.report(id)).status).toBe('REJECTED');
  const report=await setup.report(id);
  expect(report.runtime.model_calls).toBe(0);
  expect(report.outputs.process).toBeUndefined();
  await expect(page.getByRole('button',{name:'继续运行',exact:true})).toHaveCount(0);
});
