import {expect,test} from '@playwright/test';
import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {action,expectSaved,tree} from '../tests/fileStudio';

test('起止节点只用于导航，拖入中间文件只修改交付清单',async({page,request})=>{
  await page.setViewportSize({width:1540,height:900});
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const filename='起止节点测试.workflow', path=join(workspace,filename);
  const source={node:'read_private',output:'path'};
  const workflow={schema_version:5,name:'整理出货明细',nodes:[
    {id:'read_private',tool:'file.inspect',name:'读取出货记录',inputs:{path:'出货记录.csv'}},
    {id:'write_private',tool:'data.export_csv',name:'导出清单',inputs:{target:'出货清单.csv'}},
    {id:'other_private',tool:'file.inspect',name:'读取说明',inputs:{path:'说明.txt'}},
  ],bindings:[{source,target:{node:'write_private',input:'source'}}],order:[],
    deliverables:[{name:'清单',source:{node:'write_private',output:'path'}}]};
  const original=JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}});
  await writeFile(path,original);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const start=action(page,'开始'),end=action(page,'结束');
  await expect(start).toBeInViewport();
  await expect(end).toBeInViewport();
  await expect(end).toContainText('计划交付 1 项');
  await expect(page.locator('.purpose-boundary-edge')).toHaveCount(4);
  await expect(page.locator('.purpose-data-edge [data-wire=data]')).toHaveText('10101');
  await expect(page.locator('.purpose-order-edge [data-wire=order] path')).toHaveCount(1);
  await start.click();
  const inputs=page.getByRole('region',{name:'开始 · 任务和材料'});
  await expect(inputs).toContainText('出货记录.csv');
  await expect(inputs).toContainText('说明.txt');
  await expect(inputs).not.toContainText('出货清单.csv');
  await end.click();
  const panel=page.getByRole('region',{name:'结束 · 交付清单'});
  await expect(panel).toBeVisible();
  await expect(page.locator('.purpose-delivery-edge')).toHaveCount(1);
  await expect(page.locator('.delivery-source')).toHaveCount(1);
  await expect(panel).not.toContainText('_private');
  await page.keyboard.press('Escape');
  await expect(panel).toBeHidden();
  await expect(page.locator('.purpose-delivery-edge')).toHaveCount(0);
  expect(await readFile(path,'utf8')).toBe(original);

  await action(page,'聚焦画布').click();
  const reader=page.getByTestId('task-read_private');
  const handle=reader.locator('[data-handleid="out:path"]');
  await handle.dragTo(end);
  await expect(panel).toHaveAttribute('data-docked','true');
  await expect(end).toContainText('计划交付 2 项');
  await expect(page.locator('.purpose-delivery-edge [data-wire=data]')).toHaveCount(2);
  await reader.locator('.purpose-port-out button.purpose-port-button').first().click();
  await end.click();
  await expect(panel.getByRole('textbox')).toHaveCount(2);
  const field=panel.getByRole('textbox').last();
  await field.fill('原始记录');
  await field.press('Enter');
  await expectSaved(page);
  const saved=async()=>JSON.parse(await readFile(path,'utf8'));
  await expect.poll(async()=>(await saved()).workflow.deliverables).toEqual([...workflow.deliverables,{name:'原始记录',source}]);
  await action(page,'移除交付物 原始记录').click();
  await expectSaved(page);
  await expect.poll(async()=>(await saved()).workflow.deliverables).toEqual(workflow.deliverables);
  const doc=await saved();
  expect(doc.workflow.bindings).toEqual(workflow.bindings);
  expect(doc.workflow.order).toEqual([]);
  expect(doc.workflow.nodes).toHaveLength(3);
  expect(JSON.stringify(doc)).not.toContain('boundary:');
  await page.keyboard.press('Escape');
  await expect(action(page,'退出聚焦')).toBeVisible();
  await expect(panel).toBeHidden();
});
