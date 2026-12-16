import {expect,test} from '@playwright/test';
import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {action,tree} from '../tests/fileStudio';

test('配色跟随系统，手动选择后只保存在本机',async({page})=>{
  await page.emulateMedia({colorScheme:'dark'});
  await page.goto('/');
  const picker=page.getByRole('combobox',{name:'界面配色'});
  const root=page.locator('html');
  await expect(picker).toHaveValue('system');
  await expect(root).toHaveAttribute('data-theme','dark');
  await page.emulateMedia({colorScheme:'light'});
  await expect(root).toHaveAttribute('data-theme','light');
  await picker.selectOption('dark');
  await page.reload();
  await expect(picker).toHaveValue('dark');
  await expect(root).toHaveAttribute('data-theme','dark');
  await expect(page.locator('.studio-shell .topbar')).toHaveCSS('background-color','rgb(25, 26, 28)');
  await picker.selectOption('system');
  await expect(root).toHaveAttribute('data-theme','light');
});

test('聚焦画布只显示所选节点的来源和去向，退出后恢复保存的缩放及两侧面板',async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const filename='发货分析.workflow';
  const file=join(workspace,filename);
  const workflow={schema_version:5,name:'发货分析',nodes:[
    {id:'read_orders',tool:'file.inspect',name:'读取订单',inputs:{path:'销售材料.csv'}},
    {id:'pick_orders',tool:'data.transform',name:'筛选待发货订单',inputs:{rules:'{}'}},
    {id:'export_orders',tool:'data.export_csv',name:'导出发货清单',inputs:{target:'发货清单.csv'}},
  ],bindings:[
    {source:{node:'read_orders',output:'path'},target:{node:'pick_orders',input:'source'}},
    {source:{node:'pick_orders',output:'path'},target:{node:'export_orders',input:'source'}},
  ],order:[],deliverables:[{name:'发货清单',source:{node:'export_orders',output:'path'}}]};
  const layout={positions:{},viewport:{x:12,y:64,zoom:.87}};
  const original=JSON.stringify({filename,workflow,layout});
  await writeFile(file,original);
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const reader=page.getByTestId('task-read_orders');
  const pick=page.getByTestId('task-pick_orders');
  const viewport=page.locator('.purpose-graph .react-flow__viewport');
  await expect(viewport).toHaveCSS('transform',/matrix\(0\.87,/);
  await reader.locator('.purpose-card-title').click();
  const settings=page.getByRole('tabpanel',{name:'节点配置'});
  await expect(settings).toBeVisible();
  await action(page,'聚焦画布').click();
  await expect(tree(page)).toBeHidden();
  await expect(settings).toBeHidden();
  await pick.locator('.purpose-card-title').click();
  const bottom=page.getByRole('region',{name:'所选节点概览'});
  await expect(bottom).toContainText('读取订单');
  await expect(bottom).toContainText('导出发货清单');
  expect(await bottom.innerText()).not.toMatch(/read_orders|pick_orders|export_orders/);
  await action(page,'缩小画布').click();
  await expect(page.locator('.purpose-graph')).toHaveAttribute('data-density','compact');
  await expect(reader.locator('.operation-controls')).toBeHidden();
  await expect(pick.locator('.operation-controls')).toBeVisible();
  for(let i=0;i<2;i++)await action(page,'缩小画布').click();
  await expect(page.locator('.purpose-graph')).toHaveAttribute('data-density','overview');
  await expect(reader.locator('.purpose-card-title')).toBeVisible();
  await expect(page.locator('.purpose-data-edge .react-flow__edge-path')).toHaveCount(2);
  await action(page,'配置节点').click();
  await expect(settings).toBeVisible();
  await expect(bottom).toBeHidden();
  await page.keyboard.press('Escape');
  await expect(action(page,'聚焦画布')).toBeVisible();
  await expect(tree(page)).toBeVisible();
  await expect(settings).toBeVisible();
  await expect(viewport).toHaveCSS('transform',/matrix\(0\.87, 0, 0, 0\.87, 12, 64\)/);
  await expect(reader.locator('.operation-controls')).toBeVisible();
  expect(await readFile(file,'utf8')).toBe(original);
});
