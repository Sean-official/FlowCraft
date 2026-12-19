import {randomUUID} from 'node:crypto';
import {readFile, stat, writeFile} from 'node:fs/promises';
import {dirname, join, resolve} from 'node:path';
import {expect, test} from '@playwright/test';
import type {APIRequestContext, Page, Response} from '@playwright/test';
import type {PausedPlanPreview, Run, RunCheckpoint} from '../src/runs/types';
import type {PurposeWorkflowSpec} from '../src/workflows/purpose/types';
import {action, tree} from '../tests/fileStudio';

const ordersExample=resolve('..','examples','orders');
const filter={column:'发货状态',op:'eq',value:'已发货'};
const instruction='只统计已发货的订单';
const landingTitle='各地区销售额（元）';
const runStatus=(page:Page)=>page.locator('.studio-run-strip .run-status');
const editor=(page:Page)=>page.getByRole('region',{name:'编辑暂停的计划'});
const impact=(page:Page)=>page.getByRole('region',{name:'修改影响'});
const nodeSettings=(page:Page)=>page.getByRole('tabpanel',{name:'节点配置'});
const postPath=(path:string)=>(response:Response)=>
  response.url().endsWith('/api/'+path)&&response.request().method()==='POST';

async function pauseBeforeChart(page:Page,request:APIRequestContext,name:string,extraOrders=''){
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const suffix=randomUUID().slice(0,8);
  const fixture=JSON.parse(await readFile(join(ordersExample,'订单分析.workflow.json'),'utf8'));
  const workflow:PurposeWorkflowSpec={...fixture.workflow,name:name+' '+suffix};
  const filename=workflow.name+'.workflow.json';
  const filePath=join(workspace,filename);
  const paths:Record<string,string>={
    orders:`订单-${suffix}.csv`,shipments:`发货清单-${suffix}.xlsx`,chart:`地区销售额-${suffix}.png`,summary:`商品销量-${suffix}.csv`,
  };
  for(const node of workflow.nodes){
    if(!node.kind&&paths[node.id])node.inputs[node.id==='orders'?'path':'target']=paths[node.id];
  }
  const sourcePath=join(workspace,paths.orders);
  const shipmentsPath=join(workspace,paths.shipments);
  const chartPath=join(workspace,paths.chart);
  const summaryPath=join(workspace,paths.summary);
  const sales=await readFile(join(ordersExample,'销售订单.csv'));
  const source=extraOrders?Buffer.from(sales.toString('utf8').trimEnd()+'\n'+extraOrders):sales;
  const authored=JSON.stringify({filename,workflow,layout:fixture.layout});
  await writeFile(sourcePath,source);
  await writeFile(filePath,authored);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  await action(page,'查看计划').click();
  const review=page.getByRole('dialog',{name:'确认执行计划'});
  await review.getByRole('checkbox',{name:'执行此步前暂停 · 绘制销售额对比图',exact:true}).check();
  const admitted=page.waitForResponse(postPath('runs'));
  await review.getByRole('button',{name:'按计划执行'}).click();
  const admission=await admitted;
  expect(admission.status(),await admission.text()).toBe(202);
  expect(admission.request().postDataJSON()).toMatchObject({pause_before:['chart']});
  const {run_id}=await admission.json();
  const report=async():Promise<Run>=>{
    const result=await request.get('/api/runs/'+run_id,{headers:{'X-FlowCraft-Session':session_token}});
    expect(result.ok(),await result.text()).toBe(true);
    return result.json();
  };
  const nodeStarts=async()=>{
    const eventFile=join(dirname(workspace),'.runtime','workflows',run_id,'events.jsonl');
    const events=(await readFile(eventFile,'utf8')).trim().split('\n').map(line=>JSON.parse(line));
    return events.filter(event=>event.kind==='node_started').map(event=>event.node);
  };
  await expect(runStatus(page)).toHaveText('已暂停');
  const checkpoint=await report();
  expect(checkpoint).toMatchObject({run_id,status:'PAUSED',paused_before:'chart',nodes:{
    orders:'SUCCEEDED',pending:'SUCCEEDED',regions:'SUCCEEDED',products:'SUCCEEDED',shipments:'SUCCEEDED',chart:'PENDING',
  }});
  expect(checkpoint.checkpoint_id).toBeTruthy();
  expect(await nodeStarts()).toEqual(['orders','pending','regions','products','shipments']);
  expect(await readFile(shipmentsPath)).not.toHaveLength(0);
  await expect(readFile(chartPath)).rejects.toMatchObject({code:'ENOENT'});
  await action(page,'编辑计划').click();
  await expect(editor(page)).toBeVisible();
  return {workflow,authored,filePath,checkpoint,report,nodeStarts,workspace,sourcePath,source,shipmentsPath,chartPath,summaryPath};
}

async function selectNode(page:Page,id:string){
  await nodeSettings(page).getByRole('combobox',{name:'选择节点'}).selectOption(id);
}

function originalRules(workflow:PurposeWorkflowSpec,id:string){
  const node=workflow.nodes.find(node=>node.id===id);
  if(!node||node.kind||typeof node.inputs.rules!=='string')throw new Error('缺少示例数据规则');
  return JSON.parse(node.inputs.rules);
}

async function showRules(page:Page,id:string){
  await selectNode(page,id);
  const rules=nodeSettings(page).getByRole('textbox',{name:'数据规则（JSON）',exact:true});
  if(!await rules.isVisible())await nodeSettings(page).getByText('高级 JSON 设置',{exact:true}).click();
  return rules;
}

async function manualPreview(page:Page,runId:string){
  const waiting=page.waitForResponse(postPath('runs/'+runId+'/paused-edit/preview'));
  await action(page,'检查修改影响').click();
  return waiting;
}

async function requestSuggestion(page:Page,runId:string,node:string,text:string,local=false){
  await selectNode(page,node);
  await editor(page).getByRole('textbox',{name:/修改要求/}).fill(text);
  const waiting=page.waitForResponse(postPath('runs/'+runId+'/paused-edit/suggest'));
  await action(page,local?'预览本地修改':'让 AI 建议修改').click();
  const response=await waiting;
  expect(response.ok(),await response.text()).toBe(true);
  expect(response.request().postDataJSON()).toMatchObject({node_id:node,instruction:text});
  if(local)expect(response.request().postDataJSON().local_only).toBe(true);
  return response.json() as Promise<{workflow:PurposeWorkflowSpec;preview:PausedPlanPreview}>;
}

async function applyPreview(page:Page,runId:string,preview:PausedPlanPreview){
  const waiting=page.waitForResponse(postPath('runs/'+runId+'/paused-edit'));
  const resuming=page.waitForResponse(postPath('runs/'+runId+'/resume'));
  await action(page,'按新计划继续').click();
  const response=await waiting;
  expect(response.ok(),await response.text()).toBe(true);
  expect(response.request().postDataJSON().preview_digest).toBe(preview.preview_digest);
  const checkpoint:RunCheckpoint=await response.json();
  const resume=await resuming;
  expect(resume.ok(),await resume.text()).toBe(true);
  expect(resume.request().postDataJSON()).toMatchObject({
    checkpoint_id:checkpoint.checkpoint_id,version:checkpoint.version,
  });
  await expect(runStatus(page)).toHaveText('已完成');
}

for(const mode of ['手动编辑','AI 建议']){
  test(`${mode}仅重算地区分支并继续同一次订单运行`,async({page,request})=>{
    const {workflow,authored,filePath,checkpoint,report,nodeStarts,workspace,shipmentsPath,chartPath,summaryPath}
      =await pauseBeforeChart(page,request,mode);
    const shipment=await readFile(shipmentsPath);
    const shipmentTime=(await stat(shipmentsPath)).mtimeMs;
    const rules=originalRules(workflow,'regions');
    let preview:PausedPlanPreview;
    if(mode==='AI 建议'){
      await selectNode(page,'chart');
      const title=nodeSettings(page).getByRole('textbox',{name:'图表标题',exact:true});
      await title.fill('销售额草稿标题');
      const candidate=await requestSuggestion(page,checkpoint.run_id,'regions',instruction);
      expect(candidate.preview.changes).toEqual(expect.arrayContaining([
        {node_id:'regions',kind:'modified',field:'筛选条件',before:'不限',after:'发货状态等于已发货'},
        expect.objectContaining({node_id:'chart',after:'销售额草稿标题'}),
      ]));
      await expect(impact(page).getByRole('heading')).toHaveText('AI 建议 · 按地区汇总销售额');
      await action(page,'展开明细').click();
      await expect(impact(page).getByRole('row',{name:/图表标题/}).getByRole('rowheader')).toContainText('手动编辑');
      await expect(impact(page).getByRole('row',{name:/筛选条件/}).getByRole('rowheader')).toContainText('AI 建议');
      await action(page,'收起明细').click();
      await expect(impact(page).getByRole('table')).toBeHidden();
      await action(page,'展开明细').click();
      await expect(impact(page).getByRole('table')).toBeVisible();
      await action(page,'放弃建议').click();
      await expect(impact(page)).toHaveCount(0);
      await expect(await showRules(page,'regions')).toHaveValue(JSON.stringify(rules));
      await selectNode(page,'chart');
      await expect(title).toHaveValue('销售额草稿标题');
      await action(page,'撤销').click();
      await expect(title).toHaveValue(landingTitle);
      preview=(await requestSuggestion(page,checkpoint.run_id,'regions',instruction)).preview;
    }else{
      await (await showRules(page,'regions')).fill(JSON.stringify({...rules,where:[filter]}));
      const response=await manualPreview(page,checkpoint.run_id);
      expect(response.ok(),await response.text()).toBe(true);
      await expect(impact(page).getByRole('heading')).toHaveText('手动编辑预览');
      await action(page,'关闭预览').click();
      await expect(impact(page)).toHaveCount(0);
      await expect(await showRules(page,'regions')).toHaveValue(JSON.stringify({...rules,where:[filter]}));
      const recheck=await manualPreview(page,checkpoint.run_id);
      expect(recheck.ok(),await recheck.text()).toBe(true);
      preview=await recheck.json();
    }
    expect(preview).toMatchObject({invalidated_steps:['regions'],retained_steps:['orders','pending','products','shipments'],
      pending_steps:['regions','chart','summary'],affected_steps:['regions','chart'],invalidated_breakpoints:[]});
    await expect(page.getByTestId('task-regions')).toHaveAttribute('data-change','changed');
    await action(page,'展开明细').click();
    const filterRow=impact(page).getByRole('row',{name:/筛选条件/});
    await expect(filterRow.getByRole('cell')).toHaveText(['不限','发货状态等于已发货']);
    await expect(impact(page).getByRole('region',{name:'重新计算'})).toContainText('按地区汇总销售额');
    await expect(impact(page).getByRole('region',{name:'保留结果'})).toContainText('导出发货清单');
    await expect(impact(page).getByRole('region',{name:'待执行'})).toContainText('绘制销售额对比图');
    await expect(page.getByTestId('task-regions')).toHaveAttribute('data-paused-plan','changed recalculate');
    await expect(page.getByTestId('task-chart')).toHaveAttribute('data-paused-plan','pending affected');
    await expect(page.getByTestId('task-shipments')).toHaveAttribute('data-paused-plan','retained');
    await expect(page.getByTestId('task-summary')).toHaveAttribute('data-paused-plan','pending');
    if(mode==='手动编辑'){
      await page.setViewportSize({width:1100,height:700});
      await expect(page.getByRole('button',{name:'项目侧栏'})).toHaveAttribute('aria-expanded','false');
      const link=impact(page).getByRole('button',{name:'在画布中定位 · 导出发货清单'});
      await link.press('Enter');
      await expect(nodeSettings(page).getByRole('combobox',{name:'选择节点'})).toHaveValue('shipments');
      const card=page.getByTestId('task-shipments');
      await expect(card).toBeInViewport();
      await expect.poll(()=>card.evaluate(node=>node.closest('.react-flow__node')===document.activeElement)).toBe(true);
      await expect.poll(()=>card.evaluate(node=>node.getBoundingClientRect().width/node.offsetWidth)).toBeGreaterThan(.75);
      await expect(impact(page).getByRole('table')).toBeVisible();
      expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    }
    expect(await report()).toMatchObject({status:'PAUSED',checkpoint_id:checkpoint.checkpoint_id,purpose_document:checkpoint.purpose_document});
    expect(await readFile(filePath,'utf8')).toBe(authored);
    await expect(readFile(chartPath)).rejects.toMatchObject({code:'ENOENT'});

    await applyPreview(page,checkpoint.run_id,preview);
    await expect(page.getByRole('button',{name:'项目侧栏'})).toHaveAttribute('aria-expanded','true');
    const final=await report();
    expect(final).toMatchObject({run_id:checkpoint.run_id,status:'SUCCEEDED',runtime:{model_calls:0}});
    expect(final.checkpoint_id).not.toBe(checkpoint.checkpoint_id);
    expect(final.outputs.products).toEqual(checkpoint.outputs.products);
    expect(await nodeStarts()).toEqual(['orders','pending','regions','products','shipments','regions','chart','summary']);
    const regional=JSON.parse(await readFile(resolve(workspace,final.outputs.regions.path as string),'utf8'));
    expect(regional.records).toEqual([
      {地区:'华南',销售额:370},{地区:'华东',销售额:250},{地区:'华北',销售额:240},{地区:'华中',销售额:190},
    ]);
    expect(await readFile(shipmentsPath)).toEqual(shipment);
    expect((await stat(shipmentsPath)).mtimeMs).toBe(shipmentTime);
    expect((await readFile(chartPath)).subarray(0,8)).toEqual(Buffer.from('89504e470d0a1a0a','hex'));
    const sales=(await readFile(summaryPath,'utf8')).trim().split(/\r?\n/).slice(1);
    expect(sales.reduce((total,line)=>total+Number(line.split(',').at(-1)),0)).toBe(62);
    expect(await readFile(filePath,'utf8')).toBe(authored);
  });
}

test('换一份订单后，通过本地指令修改地区汇总，已导出的清单不重复写入',async({page,request})=>{
  const more='OD013,华北,钢笔,4,200,已发货\nOD014,华南,帆布袋,1,30,待发货\n';
  const {checkpoint,report,nodeStarts,workspace,shipmentsPath,summaryPath}
    =await pauseBeforeChart(page,request,'第二份订单',more);
  const original=await readFile(shipmentsPath);
  await selectNode(page,'regions');
  await editor(page).getByRole('checkbox',{name:'使用本地指令'}).check();
  const {preview}=await requestSuggestion(page,checkpoint.run_id,'regions','只保留发货状态等于已发货的记录',true);
  expect(preview.retained_steps).toContain('shipments');
  await applyPreview(page,checkpoint.run_id,preview);
  const final=await report();
  expect(final).toMatchObject({status:'SUCCEEDED',runtime:{model_calls:0}});
  const results=JSON.parse(await readFile(resolve(workspace,final.outputs.regions.path as string),'utf8'));
  expect(results.records).toEqual([
    {地区:'华北',销售额:440},{地区:'华南',销售额:370},{地区:'华东',销售额:250},{地区:'华中',销售额:190},
  ]);
  expect(await nodeStarts()).toEqual(['orders','pending','regions','products','shipments','regions','chart','summary']);
  expect(await readFile(shipmentsPath)).toEqual(original);
  const rows=(await readFile(summaryPath,'utf8')).trim().split(/\r?\n/).slice(1);
  expect(rows.reduce((total,line)=>total+Number(line.split(',').at(-1)),0)).toBe(67);
});

for(const configured of [false,true]){
  test(`${configured?'有模型时选择':'无模型时使用'}本地指令，只修改图表标题`,async({page,request})=>{
    if(!configured)await page.route('**/api/bootstrap',async route=>{
      const response=await route.fetch();
      await route.fulfill({response,json:{...await response.json(),model_configured:false,planner_configured:false}});
    });
    const {checkpoint,report,nodeStarts}=await pauseBeforeChart(page,request,'本地修改标题');
    if(configured){
      await selectNode(page,'chart');
      await expect(action(page,'让 AI 建议修改')).toBeVisible();
      await editor(page).getByRole('checkbox',{name:'使用本地指令'}).check();
    }
    const {preview}=await requestSuggestion(page,checkpoint.run_id,'chart','标题改为地区销售额',true);
    await expect(impact(page).getByRole('heading')).toHaveText('本地修改 · 绘制销售额对比图');
    await expect(impact(page).locator('.impact-field-summary')).toContainText('地区销售额');
    await action(page,'展开明细').click();
    await expect(impact(page).getByRole('row',{name:/图表标题/}).getByRole('cell')).toHaveText([landingTitle,'地区销售额']);
    expect(preview).toMatchObject({invalidated_steps:[],affected_steps:['chart']});
    await applyPreview(page,checkpoint.run_id,preview);
    const final=await report();
    expect(final.outputs.regions).toEqual(checkpoint.outputs.regions);
    expect(await nodeStarts()).toEqual(['orders','pending','regions','products','shipments','chart','summary']);
  });
}

test('手动修改两条分析分支并拒绝改写已导出的清单',async({page,request})=>{
  const {workflow,checkpoint,report,shipmentsPath}=await pauseBeforeChart(page,request,'两条分析分支');
  const shipment=await readFile(shipmentsPath);
  await (await showRules(page,'regions')).fill(JSON.stringify({...originalRules(workflow,'regions'),where:[filter]}));
  await (await showRules(page,'products')).fill(JSON.stringify({...originalRules(workflow,'products'),limit:1}));
  const checked=await manualPreview(page,checkpoint.run_id);
  expect(checked.ok(),await checked.text()).toBe(true);
  expect(await checked.json()).toMatchObject({invalidated_steps:['regions','products'],
    affected_steps:['regions','products','chart','summary']});
  await action(page,'展开明细').click();
  await expect(impact(page).getByRole('region',{name:'重新计算'})).toContainText('按商品统计销量');
  await selectNode(page,'shipments');
  await nodeSettings(page).getByRole('textbox',{name:'工作簿路径',exact:true}).fill('再次导出发货清单.xlsx');
  const denied=await manualPreview(page,checkpoint.run_id);
  expect(denied.status()).toBe(409);
  await expect(editor(page).getByRole('alert')).toContainText('写入');
  await expect(action(page,'按新计划继续')).toHaveCount(0);
  expect(await report()).toMatchObject({status:'PAUSED',checkpoint_id:checkpoint.checkpoint_id});
  expect(await readFile(shipmentsPath)).toEqual(shipment);
});

test('预览后源订单变化时，草稿不能应用或继续运行',async({page,request})=>{
  const {workflow,checkpoint,report,source,sourcePath,chartPath}=await pauseBeforeChart(page,request,'核对源表版本');
  await (await showRules(page,'regions')).fill(JSON.stringify({...originalRules(workflow,'regions'),where:[filter]}));
  const checked=await manualPreview(page,checkpoint.run_id);
  expect(checked.ok(),await checked.text()).toBe(true);
  await expect(action(page,'按新计划继续')).toBeVisible();
  await writeFile(sourcePath,Buffer.concat([source,Buffer.from('OD013,华东,钢笔,1,10,已发货\n')]));
  try{
    const applying=page.waitForResponse(postPath('runs/'+checkpoint.run_id+'/paused-edit'));
    await action(page,'按新计划继续').click();
    expect((await applying).status()).toBe(409);
    await expect(editor(page).getByRole('alert')).toBeVisible();
    await expect(action(page,'按新计划继续')).toHaveCount(0);
    expect(await report()).toMatchObject({status:'PAUSED',checkpoint_id:checkpoint.checkpoint_id});
    await expect(readFile(chartPath)).rejects.toMatchObject({code:'ENOENT'});
  }finally{
    await writeFile(sourcePath,source);
  }
});
