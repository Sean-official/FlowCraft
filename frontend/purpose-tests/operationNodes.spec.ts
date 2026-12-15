import {randomUUID} from 'node:crypto';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect,test} from '@playwright/test';
import {expectSaved,tree} from '../tests/fileStudio';

test('read, select fields and export preserve connections across formats, reload and execution',async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const filename='制作订单明细表.workflow.json';
  const source='本月订单.csv';
  const path=join(workspace,filename);
  const evidence=join('..','.runtime','operation-nodes',randomUUID());
  await mkdir(evidence,{recursive:true});
  await writeFile(join(workspace,source),'客户,日期,金额\n青禾书店,12-01,380\n北岸咖啡,12-02,480\n');
  const binding=(node:string,next:string,input='source')=>({source:{node,output:'path'},target:{node:next,input}});
  const workflow={schema_version:5,name:'制作订单明细表',nodes:[
    {id:'material_reader',tool:'file.inspect',inputs:{}},
    {id:'pick_fields',tool:'data.transform',inputs:{rules:'{}'}},
    {id:'deliver_sheet',tool:'data.export_xlsx',inputs:{target:'订单明细.xlsx'}},
  ],bindings:[binding('material_reader','pick_fields'),binding('pick_fields','deliver_sheet')],
    order:[],deliverables:[{name:'订单明细',source:{node:'deliver_sheet',output:'path'}}]};
  await writeFile(path,JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  const open=async()=>{
    await page.goto('/');
    await tree(page).getByRole('button',{name:filename,exact:true}).click();
    await expect(page.locator('.purpose-card-title')).toHaveText(['读取文件','提取信息','导出结果']);
  };
  await open();
  const read=page.getByTestId('task-material_reader'), extract=page.getByTestId('task-pick_fields');
  const writer=page.getByTestId('task-deliver_sheet');
  const format=writer.getByRole('combobox',{name:'画布导出格式'});
  const saved=async()=>JSON.parse(await readFile(path,'utf8')).workflow;
  await read.getByRole('button',{name:/来源文件/}).click();
  const picker=page.getByRole('dialog',{name:'选择来源文件'});
  await picker.getByRole('button',{name:source,exact:true}).click();
  await picker.getByRole('button',{name:'用作节点输入'}).click();
  await expect(read).toContainText(source);
  await extract.getByRole('button',{name:'读取字段',exact:true}).click();
  await extract.getByRole('button',{name:'日期',pressed:true}).click();
  await expect(extract.getByRole('button',{name:'日期',pressed:false})).toBeVisible();
  await format.selectOption({label:'Word 文档'});
  await expectSaved(page);
  const word=await saved();
  expect(word.nodes[2]).toMatchObject({tool:'word.compose',inputs:{target:'订单明细.docx',title:'数据明细'}});
  expect(word.bindings).toEqual([workflow.bindings[0],binding('pick_fields','deliver_sheet','table')]);
  expect(word.nodes[0].inputs.path.path).toBe(source);
  expect(word.nodes[0].inputs.path.sha256).toMatch(/^[0-9a-f]{64}$/);
  expect(JSON.parse(word.nodes[1].inputs.rules)).toEqual({select:['客户','金额']});
  await expect(writer).toBeInViewport({ratio:.95});
  const validation=page.waitForResponse(res=>res.url().endsWith('/api/validate'));
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const result=await validation;
  expect(result.ok(),await result.text()).toBe(true);
  const checked=page.getByRole('dialog',{name:'确认执行计划'});
  await expect(checked).toContainText('校验通过');
  await checked.getByRole('button',{name:'取消',exact:true}).click();
  await page.screenshot({path:join(evidence,'word-plan.png')});
  await writer.locator('.purpose-card-title').click();
  await expect(page.getByRole('tabpanel',{name:'节点配置'})).toBeVisible();
  await expect(writer).toBeInViewport({ratio:.95});
  await format.selectOption({label:'CSV 表格'});
  await expectSaved(page);
  const csv=await saved();
  expect(csv.nodes[2]).toEqual({id:'deliver_sheet',tool:'data.export_csv',inputs:{target:'订单明细.csv'}});
  expect(csv.bindings).toEqual(workflow.bindings);
  expect(csv.deliverables).toEqual(workflow.deliverables);
  await open();
  await expect(format).toHaveValue('data.export_csv');
  await expect(extract).toContainText('客户');
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const plan=page.getByRole('dialog',{name:'确认执行计划'});
  await expect(plan).toBeVisible();
  const text=await plan.innerText();
  expect(text).toContain('客户');
  expect(text).toContain('金额');
  expect(text).not.toMatch(/material_reader|pick_fields|deliver_sheet|[a-f0-9]{12}/);
  await plan.screenshot({path:join(evidence,'plan.png')});
  await plan.getByRole('button',{name:'按计划执行'}).click();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已完成',{timeout:15000});
  const contents=(await readFile(join(workspace,'订单明细.csv'),'utf8')).replace(/^\uFEFF/,'').trim();
  expect(contents.split(/\r?\n/)).toEqual(['客户,金额','青禾书店,380','北岸咖啡,480']);
  await expect(page.getByRole('region',{name:'步骤进度'})).toContainText('3/3 步');
  await expect(writer).toBeInViewport({ratio:.95});
  expect(await page.locator('#workbench-panel-run').innerText()).not.toMatch(/material_reader|pick_fields|deliver_sheet|[a-f0-9]{12}/);
  await page.screenshot({path:join(evidence,'completed.png')});
});

test('node library separates reusable actions from their implementation choices',async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const filename='配置导出方式.workflow.json';
  const path=join(workspace,filename);
  await writeFile(path,JSON.stringify({filename,workflow:{schema_version:5,name:'配置导出方式',nodes:[
    {id:'first',tool:'file.inspect',inputs:{path:'source.txt'}},
  ],bindings:[],order:[],deliverables:[]},layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const library=page.getByRole('dialog',{name:'节点库'});
  await page.getByRole('button',{name:'添加节点',exact:true}).click();
  await library.getByRole('combobox',{name:'提取信息方式'}).selectOption('json.select');
  await library.getByRole('button',{name:'添加提取信息'}).click();
  await expect(page.locator('.purpose-card-title')).toHaveText(['读取文件','提取信息']);
  await expectSaved(page);
  expect(JSON.parse(await readFile(path,'utf8')).workflow.nodes[1].tool).toBe('json.select');
});

test('new group inputs, outputs and checks accept business names without exposing binding keys',async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const filename='按业务名称配置.workflow.json',path=join(workspace,filename);
  const workflow={schema_version:5,name:'核对订单',nodes:[
    {id:'private_owner_key',name:'收集订单资料',kind:'purpose',purpose:'汇集本月订单',inputs:{},outputs:{},completion:{}},
  ],bindings:[],order:[],deliverables:[]};
  await writeFile(path,JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const card=page.getByTestId('task-private_owner_key');
  await card.locator('.purpose-card-title').click();
  const panel=page.getByRole('tabpanel',{name:'节点配置'});
  for(const [section,field,label] of [['输入材料','输入端口名称','月度订单'],['输出要求','输出端口名称','客户明细'],['额外业务要求','新增完成条件','逐项核对金额']]){
    await panel.locator('summary').filter({hasText:section}).click();
    const input=panel.getByRole('textbox',{name:field,exact:true});
    await input.fill(label);
    await input.press('Enter');
  }
  await expectSaved(page);
  const group=JSON.parse(await readFile(path,'utf8')).workflow.nodes[0];
  expect(Object.values(group.inputs)).toEqual([{label:'月度订单',kind:'file'}]);
  expect(Object.values(group.outputs)).toEqual([{label:'客户明细',kind:'file'}]);
  expect(Object.values(group.completion)).toEqual(['逐项核对金额']);
  const visible=[await card.innerText(),await panel.innerText()].join(' ');
  expect(visible).toContain('月度订单');
  expect(visible).toContain('客户明细');
  expect(visible).not.toMatch(/private_owner_key|input_1|output_1|check_1/);
});

test('multiple record groups pause the workflow and merge only on confirmation',async({page,request})=>{
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const filename='制作付款明细表.workflow.json',source='十二月订单.json',target='付款明细.csv';
  const rows=[['青禾书店',380],['纸风车',640],['北岸咖啡',480],['海棠花房',215],['云朵工坊',720]]
    .map(([客户,金额],index)=>({客户,金额,日期:'12-'+(index+10)}));
  await writeFile(join(workspace,source),JSON.stringify({已付款:rows.slice(0,3),待付款:rows.slice(3)}));
  const workflow={schema_version:5,name:'制作付款明细表',nodes:[
    {id:'read',tool:'file.inspect',inputs:{path:source}},
    {id:'extract',tool:'data.transform',inputs:{rules:JSON.stringify({select:['客户','金额']})}},
    {id:'save',tool:'data.export_csv',inputs:{target}},
  ],bindings:[
    {source:{node:'read',output:'path'},target:{node:'extract',input:'source'}},
    {source:{node:'extract',output:'path'},target:{node:'save',input:'source'}},
  ],deliverables:[{name:'付款明细',source:{node:'save',output:'path'}}]};
  const authored=JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}});
  await writeFile(join(workspace,filename),authored);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const fields=page.getByTestId('task-extract');
  await fields.getByRole('button',{name:'读取字段',exact:true}).click();
  await expect(fields.getByRole('button',{name:'日期',pressed:false})).toBeVisible();
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const start=page.waitForResponse(res=>res.url().endsWith('/api/runs')&&res.request().method()==='POST');
  await page.getByRole('button',{name:'按计划执行'}).click();
  const {run_id}=await (await start).json();
  const review=page.getByRole('region',{name:'运行计划需要你的决定'});
  await expect(review.getByRole('radio')).toHaveCount(3,{timeout:15000});
  await expect(review.getByRole('radio',{name:/已付款.*3 条/})).toBeVisible();
  const resume=review.getByRole('button',{name:'按此选择继续'});
  await expect(resume).toBeDisabled();
  await review.getByRole('radio',{name:/待付款.*2 条/}).check();
  await expect(review).toContainText('读取「待付款」中的 2 条记录');
  await review.getByRole('radio',{name:/合并全部.*5 条/}).check();
  await expect(review).toContainText('保留重复记录');
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
  const evidence=join('..','.runtime','operation-nodes',run_id);
  await mkdir(evidence,{recursive:true});
  await page.screenshot({path:join(evidence,'decision.png')});
  await resume.click();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已完成',{timeout:15000});
  const report=await (await request.get('/api/runs/'+run_id,{headers:{'X-FlowCraft-Session':session_token}})).json();
  expect(report.status).toBe('SUCCEEDED');
  expect(report.events.filter((event:{kind:string;node:string})=>event.kind==='node_started'&&event.node==='read')).toHaveLength(1);
  expect(report.plan_revisions[0].selected).toBe('合并全部');
  expect(report.runtime.model_calls).toBe(0);
  expect(await readFile(join(workspace,filename),'utf8')).toBe(authored);
  expect((await readFile(join(workspace,target),'utf8')).replace(/^\uFEFF/,'').trim().split(/\r?\n/))
    .toEqual(['客户,金额',...rows.map(({客户,金额})=>客户+','+金额)]);
  await page.screenshot({path:join(evidence,'merged.png')});
});
