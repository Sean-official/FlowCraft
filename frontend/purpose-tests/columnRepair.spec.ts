import {expect, test} from '@playwright/test';
import {randomUUID} from 'node:crypto';
import {mkdir, readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {tree} from '../tests/fileStudio';

test('核对列名后只调整汇总规则，保留原文件和已完成步骤', async ({page,request}) => {
  const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
  const headers={'X-FlowCraft-Session':session_token, 'X-FlowCraft-Local':'1'};
  const key=randomUUID().slice(0,8);
  const filename='门店收入-'+key+'.workflow.json';
  const source='门店流水-'+key+'.csv';
  const target='收入汇总-'+key+'.csv';
  await writeFile(join(workspace,source),'门店,实收金额,退款金额,说明\n东区,17,2,第一笔\n西区,19,6,第二笔\n东区,23,3,第三笔\n');
  const rules=JSON.stringify({types:{金额:'number'},group:{by:['门店'],measures:[{operation:'sum',column:'金额',name:'总收入'}]}});
  const workflow={schema_version:5,name:'汇总各门店收入',nodes:[
    {id:'find',tool:'file.find',name:'查找门店流水',inputs:{directory:'',pattern:source}},
    {id:'sum',tool:'data.transform',name:'按门店汇总收入',inputs:{rules}},
    {id:'write',tool:'data.export_csv',name:'导出收入汇总',inputs:{target}},
  ],bindings:[
    {source:{node:'find',output:'path'},target:{node:'sum',input:'source'}},
    {source:{node:'sum',output:'path'},target:{node:'write',input:'source'}},
  ],deliverables:[{name:'门店收入汇总',source:{node:'write',output:'path'}}]};
  const original=JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}});
  await writeFile(join(workspace,filename),original);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const started=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/runs'));
  await page.getByRole('button',{name:'执行',exact:true}).click();
  const {run_id}=await (await started).json();
  const folder=join('..','.runtime','column-repair-browser',run_id);
  await mkdir(folder,{recursive:true});
  const panel=page.getByRole('region',{name:'运行计划需要你的决定'});
  await expect(panel).toContainText('金额',{timeout:20000});
  await expect(panel).toContainText('保留已完成的 1 步');
  await expect(panel).toContainText('导出收入汇总');
  await expect(panel.getByRole('radio')).toHaveCount(2);
  await expect(panel).not.toContainText('第一笔');
  await expect(panel.getByRole('button',{name:'确认列名并继续'})).toBeDisabled();
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
  await page.goto('/?run='+run_id);
  await panel.getByRole('radio',{name:'实收金额',exact:true}).check();
  await expect(panel).toContainText('金额 → 实收金额');
  await expect(panel).toContainText('已在本机试算，并核对后续 1 步的数据要求');
  await expect(page.getByRole('button',{name:'需人工核对 · 确认列名'})).toBeVisible();
  await page.screenshot({path:join(folder,'review.png')});
  await panel.screenshot({path:join(folder,'decision.png')});
  await panel.getByRole('button',{name:'确认列名并继续'}).click();
  const timeline=page.getByRole('region',{name:'步骤进度'});
  await expect(timeline).toContainText('已核对 1/1',{timeout:20000});
  const done=await (await request.get('/api/runs/'+run_id,{headers})).json();
  expect(done.status).toBe('SUCCEEDED');
  expect(done.runtime.model_calls).toBe(0);
  expect(done.events.filter((e:{kind:string;node?:string})=>e.kind==='node_started'&&e.node==='find')).toHaveLength(1);
  expect(JSON.parse(done.plan_revisions[0].parameter_patch.rules).group.measures[0].column).toBe('实收金额');
  expect(await readFile(join(workspace,filename),'utf8')).toBe(original);
  const result=await readFile(join(workspace,target),'utf8');
  expect(result).toContain('东区,40');
  expect(result).toContain('西区,19');
  await page.reload();
  await expect(timeline).toContainText('使用「实收金额」代替「金额」');
  await expect(page.getByTestId('task-sum')).toContainText('实收金额');
  const legend=page.getByRole('region',{name:'画布计划与进度'});
  await legend.getByRole('button',{name:'修订 1 · 查看原计划'}).click();
  await expect(page.getByTestId('task-sum')).not.toContainText('实收金额');
  await legend.getByRole('button',{name:'查看执行计划'}).click();
  await expect(page.getByTestId('task-sum')).toContainText('实收金额');
  await page.screenshot({path:join(folder,'repaired.png')});
});
