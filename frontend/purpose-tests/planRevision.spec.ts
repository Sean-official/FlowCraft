import {createHash, randomUUID} from 'node:crypto';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect, test} from '@playwright/test';
import {tree} from '../tests/fileStudio';

test('an approved tool change keeps both downstream deliveries and the same run', async ({page,request})=>{
  const {workspace} = await (await request.get('/api/bootstrap')).json();
  const suffix = randomUUID().slice(0,8);
  const source = 'capture-'+suffix+'.json';
  const target = 'normalized-'+suffix+'.json';
  const csv = 'stock-'+suffix+'.csv';
  const filename = '工具替换-'+suffix+'.workflow.json';
  await writeFile(join(workspace,source), JSON.stringify({payload:{
    columns:['item','count'], records:[{item:'meter',count:2}],
  }}));
  const workflow = {schema_version:5,name:'整理库存', nodes:[
    {id:'find',tool:'file.find',inputs:{directory:'',pattern:source}},
    {id:'table',name:'整理表格',tool:'data.transform',inputs:{target}},
    {id:'export',tool:'data.export_csv',inputs:{target:csv}},
  ], bindings:[
    {source:{node:'find',output:'path'},target:{node:'table',input:'source'}},
    {source:{node:'table',output:'path'},target:{node:'export',input:'source'}},
  ], deliverables:[
    {name:'结构化库存',source:{node:'table',output:'path'}},
    {name:'库存清单',source:{node:'export',output:'path'}},
  ]};
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  await page.getByRole('button',{name:'按计划执行',exact:true}).click();
  const review=page.getByRole('region',{name:'运行计划需要你的决定'});
  await expect(review).toContainText('改为「提取信息」');
  await expect(readFile(join(workspace,csv))).rejects.toHaveProperty('code','ENOENT');
  await review.getByRole('button',{name:'确认调整并继续'}).click();
  const timeline=page.getByRole('region',{name:'步骤进度'});
  await expect(timeline.getByLabel('目标与交付核对')).toContainText('已核对 2/2');
  await expect(timeline.getByRole('listitem')).toHaveCount(3);
  await expect(timeline.getByRole('listitem').nth(1)).toContainText('提取信息');
  await expect(page.getByRole('region',{name:'运行中的计划调整'})).toContainText('操作调整');
  expect(await readFile(join(workspace,csv),'utf8')).toContain('meter');
});

test('preview does not dispatch and a single verified change waits for review', async ({page,request})=>{
  const {workspace} = await (await request.get('/api/bootstrap')).json();
  const suffix = randomUUID().slice(0,8);
  const source = 'input-' + suffix + '.json';
  const target = 'output-' + suffix + '.csv';
  const filename = '执行计划-' + suffix + '.workflow.json';
  await writeFile(join(workspace,source),JSON.stringify({items:{columns:['item'],records:[{item:'meter'}]}}));
  const workflow = {schema_version:5,name:'汇总库存',nodes:[
    {id:'find',name:'定位库存文件',tool:'file.find',inputs:{directory:'',pattern:source}},
    {id:'export',name:'导出库存表',tool:'data.export_csv',inputs:{target}},
  ],bindings:[{source:{node:'find',output:'path'},target:{node:'export',input:'source'}}],
    deliverables:[{name:'当月库存',source:{node:'export',output:'path'}}]};
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const submitted:string[] = [];
  page.on('request', req=>{
    if (req.method()==='POST' && req.url().endsWith('/api/runs')) submitted.push(req.postDataJSON().request_id);
  });
  const preview = page.getByRole('button',{name:'查看计划',exact:true});
  await preview.click();
  const dialog = page.getByRole('dialog',{name:'确认执行计划'});
  await expect(dialog.getByRole('listitem')).toHaveText([/定位库存文件/,/导出库存表/]);
  await expect(dialog).toContainText('当月库存');
  await expect(dialog).toContainText(target);
  const planImage = await dialog.screenshot();
  await dialog.getByRole('button',{name:'取消',exact:true}).click();
  expect(submitted).toHaveLength(0);
  await preview.click();
  const start = page.waitForResponse(res=>res.url().endsWith('/api/runs')&&res.request().method()==='POST');
  await dialog.getByRole('button',{name:'按计划执行'}).click();
  const {run_id} = await (await start).json();
  const evidenceDir = join('..','.runtime','adaptive-plan-browser',run_id);
  await mkdir(evidenceDir,{recursive:true});
  await writeFile(join(evidenceDir,'plan-preview.png'),planImage);
  const timeline = page.getByRole('region',{name:'步骤进度'});
  const review = page.getByRole('region',{name:'运行计划需要你的决定'});
  await expect(review).toContainText('已核实一处可用的表格');
  await expect(timeline.getByRole('listitem')).toHaveText([/定位库存文件.*已完成/,/导出库存表.*需人工核对/]);
  await expect(timeline.getByLabel('目标与交付核对')).toContainText('已核对 0/1');
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
  await page.screenshot({path:join(evidenceDir,'review-plan.png')});
  await expect(review).toContainText('从「items」取出表格');
  await review.getByRole('button',{name:'确认调整并继续'}).click();
  await expect(timeline).toContainText('3/3 步');
  await expect(timeline.getByRole('listitem')).toHaveText([/定位库存文件/,/提取信息/,/导出库存表/]);
  await expect(timeline.locator('[data-state="SUCCEEDED"]')).toHaveCount(3);
  await expect(timeline.getByLabel('目标与交付核对')).toContainText('已核对 1/1');
  await expect(timeline.getByLabel('目标与交付核对')).toContainText('当月库存');
  expect(submitted).toHaveLength(1);
  expect(await readFile(join(workspace,target),'utf8')).toContain('meter');
  await page.goto('/?run='+run_id);
  await expect(timeline).toContainText('3/3 步');
  await timeline.getByRole('button',{name:'提取信息'}).click();
  const extraction = page.locator('[data-testid^="task-runtime:"]');
  await expect(extraction).toBeInViewport();
  await expect(extraction).toHaveClass(/selected/);
  await expect(extraction.getByRole('img',{name:'此节点有待修正的问题'})).toHaveCount(0);
  await page.screenshot({path:join(evidenceDir,'finished-plan.png')});
});

test('a failed card can request a revised draft without retrying or sending input contents', async ({page,request})=>{
  const {workspace,session_token} = await (await request.get('/api/bootstrap')).json();
  const filename = '重新规划-' + randomUUID().slice(0,8) + '.workflow.json';
  const purpose = '核对本次交接资料';
  const completion = {complete:'文件可读'};
  const output = {node:'missing',output:'path'};
  const workflow = {schema_version:5,name:purpose,nodes:[{
    id:'card',kind:'purpose',name:'交接核对',purpose,completion,
    inputs:{document:{kind:'text',value:'source.txt'}},outputs:{report:{kind:'text'}},
    review:{purpose,inputs:{document:'text'},outputs:{report:'text'},completion},
    subflow:{nodes:[{id:'read',tool:'text.read',inputs:{}},{id:'missing',tool:'text.read',inputs:{path:'absent.txt'}}],
      order:[{source:'read',target:'missing'}],input_map:[{port:'document',node:'read',input:'path'}],
      output_map:{report:output},evidence:{complete:output}},
  }]};
  const path = join(workspace,filename);
  const original = JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}});
  await writeFile(path,original);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  let starts = 0;
  page.on('request', req=>{
    if(req.method()==='POST' && /\/api\/runs(\/[^/]+\/resume)?$/.test(req.url()))starts++;
  });
  await page.getByRole('button',{name:'查看计划',exact:true}).click();
  const dialog = page.getByRole('dialog',{name:'确认执行计划'});
  await expect(dialog).toContainText('核验 · 文件可读');
  const start = () => page.waitForResponse(res=>res.url().endsWith('/api/runs')&&res.request().method()==='POST');
  const first = start();
  await dialog.getByRole('button',{name:'按计划执行'}).click();
  const {run_id: originalRun} = await (await first).json();
  await page.getByText('重新规划 · 交接核对',{exact:true}).click();
  await page.getByRole('textbox',{name:'补充要求（可选）'}).fill('只用已绑定的资料');
  const proposal = page.waitForRequest(req=>req.url().endsWith('/api/authoring/purposes'));
  await page.getByRole('button',{name:'让 AI 重新规划'}).click();
  const body = (await proposal).postDataJSON();
  expect(body.node_id).toBe('card');
  expect(body.instruction).toContain('只用已绑定的资料');
  expect(body.instruction).toContain('missing');
  expect(body.instruction).toContain('已完成 read');
  expect(body.instruction).not.toMatch(/absent.txt|source.txt|初始资料/);
  await expect(page.getByTestId('task-candidate_read')).toBeVisible();
  await expect(page.getByTestId('task-candidate_read')).toHaveAttribute('data-change','added');
  await expect(page.getByTestId('task-missing')).toHaveAttribute('data-change','removed');
  await expect(page.getByTestId('task-missing')).toHaveCSS('border-style','dashed');
  await expect(page.getByTestId('task-missing').locator('button:enabled')).toHaveCount(0);
  await page.getByRole('button',{name:'放弃建议',exact:true}).click();
  await expect(page.getByTestId('task-candidate_read')).toHaveCount(0);
  await expect(page.locator('.purpose-graph [data-change]')).toHaveCount(0);
  expect(await readFile(path,'utf8')).toBe(original);
  expect(starts).toBe(1);

  await page.getByRole('tab',{name:'运行',exact:true}).click();
  await page.getByText('重新规划 · 交接核对',{exact:true}).click();
  await page.getByRole('button',{name:'让 AI 重新规划'}).click();
  await page.getByRole('button',{name:'采用步骤',exact:true}).click();
  await page.getByRole('button',{name:'再次执行',exact:true}).click();
  await expect(dialog).toBeVisible();
  expect(starts).toBe(1);
  const next = start();
  await dialog.getByRole('button',{name:'按计划执行'}).click();
  const {run_id: replannedRun} = await (await next).json();
  expect(replannedRun).not.toBe(originalRun);
  await expect(page.getByRole('region',{name:'步骤进度'})).toContainText('2/2 步');
  expect(starts).toBe(2);
  const stopped = await (await request.get('/api/runs/'+originalRun,{headers:{'X-FlowCraft-Session':session_token}})).json();
  expect(stopped.status).toBe('FAILED');
  expect(stopped.purpose_document.nodes[0].subflow.nodes[1].id).toBe('missing');
});

test('selects a table at the checkpoint and retains the revision in the same run', async ({page,request})=>{
  const {workspace,session_token} = await (await request.get('/api/bootstrap')).json();
  const headers = {'X-FlowCraft-Session':session_token,'X-FlowCraft-Local':'1'};
  const suffix = randomUUID().slice(0,8);
  const source = `reports-${suffix}.json`;
  const target = `selected-${suffix}.csv`;
  const filename = `选取业务台账-${suffix}.workflow.json`;
  const table = (id:string)=>({columns:['item'],records:[{item:id}]});
  const material = Buffer.from(JSON.stringify({left:[{item:'pump-A'}],right:table('valve-B')}));
  await writeFile(join(workspace,source),material);
  const workflow = {schema_version:5,name:'交接台账导出',nodes:[
    {id:'find',name:'查找原始台账',tool:'file.find',inputs:{directory:'',pattern:source}},
    {id:'publish',name:'导出交接台账',tool:'data.export_csv',inputs:{target}},
    {id:'verify',name:'核对导出文件',tool:'file.inspect',inputs:{}},
  ],bindings:[
    {source:{node:'find',output:'path'},target:{node:'publish',input:'source'}},
    {source:{node:'publish',output:'path'},target:{node:'verify',input:'path'}},
  ],deliverables:[{name:'交接台账',source:{node:'publish',output:'path'}}]};
  const authored = JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}});
  await writeFile(join(workspace,filename),authored);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const canvas = page.locator('.purpose-graph');
  const legend = page.getByRole('region',{name:'画布计划与进度'});
  await expect(legend).toHaveCount(0);
  await expect(canvas.getByTestId(/^task-/)).toHaveCount(3);
  await expect(page.getByRole('button',{name:'查看计划',exact:true})).toHaveAttribute('title',/设置停点/);
  await expect(canvas.getByTestId('task-publish')).toContainText('导出交接台账');
  await expect(page.locator('[aria-label^="数据 查找原始台账 · 匹配文件 到 导出交接台账"] .react-flow__edge-path')).toHaveAttribute('d',/^M/);
  await expect(canvas.getByTestId('task-verify')).toBeInViewport({ratio:.9});
  const originalScreenshot = await page.screenshot();
  const started = page.waitForResponse(res=>res.url().endsWith('/api/runs')&&res.request().method()==='POST');
  await page.getByRole('button',{name:'执行',exact:true}).click();
  const admission = await started;
  expect(admission.status()).toBe(202);
  const {run_id} = await admission.json();
  const evidenceDir = join('..','.runtime','adaptive-plan-browser',run_id);
  await mkdir(evidenceDir,{recursive:true});
  await writeFile(join(evidenceDir,'original-canvas.png'),originalScreenshot);
  const runPath = '/api/runs/'+run_id;
  const describe = async()=>(await request.get(runPath,{headers})).json();
  const review = page.getByRole('region',{name:'运行计划需要你的决定'});
  await expect(review).toContainText('导出交接台账',{timeout:35000});
  await expect(legend.locator('progress')).toHaveAttribute('value','1');
  await expect(legend.locator('progress')).toHaveAttribute('max','3');
  await legend.getByRole('button',{name:'需人工核对 · 选择数据'}).click();
  await expect(review.getByRole('heading')).toBeFocused();
  await expect(canvas.getByTestId('task-find')).toHaveAttribute('data-execution-state','SUCCEEDED');
  await expect(canvas.getByTestId('task-find')).toHaveCSS('background-color','rgb(204, 235, 216)');
  await expect(canvas.getByTestId('task-publish')).toHaveAttribute('data-execution-state','NEEDS_REVIEW');
  const decisionNode=canvas.getByTestId('task-publish');
  await expect(decisionNode).toContainText('请选择要处理的数据');
  await decisionNode.getByRole('button',{name:/需人工核对，查看运行详情/}).click();
  await expect(review.getByRole('heading')).toBeFocused();
  await expect(canvas.getByTestId('task-verify')).toHaveAttribute('data-execution-state','PENDING');
  await expect(canvas.getByTestId('task-verify')).toHaveCSS('background-color','rgb(233, 237, 242)');
  await expect(canvas.getByTestId('task-find')).toBeInViewport({ratio:.9});
  await expect(canvas.getByTestId('task-publish')).toBeInViewport({ratio:.9});
  await expect(canvas.getByTestId('task-verify')).toBeInViewport({ratio:.9});
  await expect(canvas.getByText('提取信息',{exact:true})).toHaveCount(0);
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
  await page.screenshot({path:join(evidenceDir,'paused-canvas.png')});
  const decide = review.getByRole('combobox',{name:'继续方式'});
  const submit = review.getByRole('button',{name:'按此选择继续'});
  await expect(submit).toBeDisabled();
  await expect(decide.locator('option')).toHaveText(['请选择','「left」','「right」']);
  const waiting = await describe();
  const plan_revision = waiting.plan_revisions?.at(-1)?.revision??0;
  const binding = {version:waiting.version,checkpoint_id:waiting.checkpoint_id,plan_revision,plan_choice:'/right'};
  for (const change of [{plan_revision:plan_revision+1},{checkpoint_id:'obsolete'},{plan_choice:'/missing'}]){
    const invalid = await request.post(runPath+'/resume',{headers,data:{...binding,...change,request_id:randomUUID()}});
    expect(invalid.status()).toBe(409);
  }
  await expect(decide).toHaveValue('');
  await decide.selectOption('/left');
  await expect(review).toContainText('读取「left」中的记录');
  await decide.selectOption('/right');
  await expect(review).toContainText('添加「提取信息」，从「right」取出表格，然后继续「导出交接台账」。');
  await review.screenshot({path:join(evidenceDir,'decision.png')});
  const resumed = page.waitForResponse(res=>res.url().endsWith(runPath+'/resume')&&res.request().method()==='POST');
  await submit.click();
  const ack = await resumed;
  expect(ack.status()).toBe(202);
  expect(await ack.json()).toEqual({run_id});
  const submitted = ack.request().postDataJSON();
  expect(submitted).toMatchObject(binding);
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已完成',{timeout:35000});
  const replay = await request.post(runPath+'/resume',{headers,data:submitted});
  expect(replay.status()).toBe(202);
  expect((await request.post(runPath+'/resume',{headers,data:{...submitted,plan_choice:'/left'}})).status()).toBe(409);
  const finished = await describe();
  expect(finished.plan_decision).toBeFalsy();
  expect(finished.plan_revisions).toHaveLength(1);
  expect(finished.runtime.model_calls).toBe(0);
  const [newStep] = finished.plan_revisions[0].added_steps;
  const extraction = canvas.getByTestId('task-runtime:'+newStep);
  await expect(legend).toContainText('4/4 步');
  await expect(legend.getByRole('progressbar',{name:'步骤进度'})).toHaveAttribute('value','4');
  await expect(page.locator('.studio-run-strip .studio-progress')).toHaveCount(0);
  await expect(extraction).toContainText('提取信息');
  await expect(extraction).toHaveAttribute('data-change','added');
  await expect(extraction).toHaveCSS('border-style','dashed');
  await expect(extraction).toHaveAttribute('data-execution-state','SUCCEEDED');
  await expect(canvas.getByTestId('task-verify')).toHaveAttribute('data-execution-state','SUCCEEDED');
  await expect(page.locator('[aria-label^="新增 数据 查找原始台账 · 匹配文件 到 提取信息"] .react-flow__edge-path')).toHaveAttribute('d',/^M/);
  await expect(page.locator('[aria-label^="新增 数据 提取信息 · 提取结果 到 导出交接台账"] .react-flow__edge-path')).toHaveAttribute('d',/^M/);
  await expect(canvas.locator('.purpose-data-edge.preview-removed')).toHaveCount(1);
  await expect(extraction).toBeInViewport({ratio:.9});
  expect(finished.events.filter((event:{kind:string;node?:string})=>event.kind==='node_started'&&event.node==='find')).toHaveLength(1);
  expect(await readFile(join(workspace,filename),'utf8')).toBe(authored);
  await page.screenshot({path:join(evidenceDir,'revised-canvas.png')});
  const published = await readFile(join(workspace,target));
  expect(published.toString('utf8')).toContain('valve-B');
  expect(published.toString('utf8')).not.toContain('pump-A');
  expect(createHash('sha256').update(published).digest('hex')).toBe(finished.outputs.publish.sha256);
  await page.goto('/?run='+run_id);
  await expect(extraction).toHaveAttribute('data-execution-state','SUCCEEDED');
  await legend.getByRole('button',{name:'修订 1 · 查看原计划'}).click();
  await expect(extraction).toHaveCount(0);
  await expect(canvas.locator('.preview-removed, [data-change]')).toHaveCount(0);
  await expect(page.locator('[aria-label^="数据 查找原始台账 · 匹配文件 到 导出交接台账"] .react-flow__edge-path')).toHaveAttribute('d',/^M/);
  await legend.getByRole('button',{name:'查看执行计划'}).click();
  await expect(extraction).toHaveAttribute('data-execution-state','SUCCEEDED');
  const history = page.getByRole('region',{name:'运行中的计划调整'});
  await history.getByText('第 1 次调整 · 导出交接台账',{exact:true}).click();
  await expect(history).toContainText(finished.plan_revisions[0].reason);
  await expect(history).toContainText('本次选择 · right');
  await expect(history).toContainText(source);
  await history.screenshot({path:join(evidenceDir,'revision.png')});
  await expect(page.getByRole('region',{name:'运行计划需要你的决定'})).toHaveCount(0);
  const transfer = page.waitForEvent('download');
  const response=page.waitForResponse(res=>res.url().endsWith(`/deliveries/runs/${run_id}/outputs/publish/path`));
  await page.getByRole('region',{name:'交付成果'}).getByRole('button',{name:'下载文件 '+target,exact:true}).click();
  expect((await response).ok()).toBe(true);
  const downloaded = await transfer;
  expect(downloaded.suggestedFilename()).toBe(target);
  await downloaded.saveAs(join(evidenceDir,'result.csv'));
  expect(await readFile(join(evidenceDir,'result.csv'))).toEqual(published);
  await writeFile(join(evidenceDir,'evidence.json'),JSON.stringify({
    run_id, status:finished.status, options:waiting.plan_decision.options, selected:submitted.plan_choice,
    plan_revisions:finished.plan_revisions,model_calls:finished.runtime.model_calls,
    downloaded_bytes:published.length,sha256:finished.outputs.publish.sha256,
  },null,2));
});

test('places the verified extraction inside the purpose card that owns its input', async ({page,request})=>{
  const {workspace,session_token} = await (await request.get('/api/bootstrap')).json();
  const suffix = randomUUID().slice(0,8);
  const source = `inventory-${suffix}.json`;
  const target = `inventory-${suffix}.csv`;
  const filename = `内部提取-${suffix}.workflow.json`;
  const material = JSON.stringify({payload:{columns:['item'],records:[{item:'stock-A'}]}});
  await writeFile(join(workspace,source),material);
  const purpose = '导出库存台账';
  const completion = {ready:'库存 CSV 可读'};
  const exported = {node:'publish',output:'path'};
  const workflow = {schema_version:5,name:purpose,nodes:[
    {id:'inventory',kind:'purpose',name:purpose,purpose,completion,
      inputs:{material:{kind:'json',value:{path:source,sha256:createHash('sha256').update(material).digest('hex')}}},
      outputs:{table:{kind:'table'}},review:{purpose,inputs:{material:'json'},outputs:{table:'table'},completion},
      subflow:{nodes:[{id:'publish',tool:'data.export_csv',inputs:{target}}],input_map:[{port:'material',node:'publish',input:'source'}],
        output_map:{table:exported},evidence:{ready:exported}}},
  ],deliverables:[{name:'台账',source:{node:'inventory',output:'table'}}]};
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const started = page.waitForResponse(res=>res.url().endsWith('/api/runs')&&res.request().method()==='POST');
  await page.getByRole('button',{name:'执行',exact:true}).click();
  const admission = await started;
  expect(admission.status()).toBe(202);
  const {run_id} = await admission.json();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已完成',{timeout:35000});
  const result = await (await request.get('/api/runs/'+run_id,{headers:{'X-FlowCraft-Session':session_token}})).json();
  const [extraction] = result.plan_revisions[0].added_steps;
  const task = page.getByTestId('task-runtime:'+extraction);
  await expect(page.locator('.studio-run-strip .studio-progress').first()).toContainText('1/1 节点');
  await expect(page.locator('.studio-run-strip .studio-progress').first()).toContainText('2/2 步');
  await expect(page.getByTestId('task-inventory')).toContainText('2/2 步');
  await expect(task).toHaveAttribute('data-purpose-parent','inventory');
  await expect(task).toHaveAttribute('data-change','added');
  await expect(task).toHaveCSS('border-style','dashed');
  await expect(task).toHaveAttribute('data-execution-state','SUCCEEDED');
  await expect(page.getByTestId('task-publish')).toHaveAttribute('data-execution-state','SUCCEEDED');
  expect(await readFile(join(workspace,target),'utf8')).toContain('stock-A');
});
