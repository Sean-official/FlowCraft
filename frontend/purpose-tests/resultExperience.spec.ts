import {expect,test,type Page} from '@playwright/test';
import type {DeliverySnapshot,Run} from '../src/runs/types';
import type {PurposeWorkflowSpec} from '../src/workflows/purpose/types';

const workflowId='41000000-0000-4000-8000-000000000001';
const runId='41000000-0000-4000-8000-000000000002';
const laterId='41000000-0000-4000-8000-000000000003';
const stepId='write_shipping_manifest';
const itemName='本周发货清单';
const fileName='发货清单.csv';
const target=`交付文件/${fileName}`;
const source={node:stepId,output:'path'};
const file={size:64,sha256:'a'.repeat(64),format:'csv',preview:{columns:['订单号','状态'],rows:[['A102','待发货']]}};
const deliverable={name:itemName,source};

function report(withDeliverable=true):Run {
  const name='准备发货资料';
  const deliverables=withDeliverable?[deliverable]:[];
  const purpose:PurposeWorkflowSpec={schema_version:5,name,deliverables,order:[],bindings:[],nodes:[
    {id:stepId,name:'导出发货清单',tool:'file.copy',inputs:{source:'发货材料.csv',target}},
  ]};
  return {run_id:runId,workflow_id:workflowId,started_utc:'2026-12-05T18:00:00.000Z',version:'saved-version',status:'SUCCEEDED',
    options:{execution:'background'},nodes:{[stepId]:'SUCCEEDED'},outputs:withDeliverable?{[stepId]:{...file,path:target}}:{},
    workflow:{schema_version:3,name,nodes:[{id:stepId,tool:'file.copy',inputs:{source:'发货材料.csv',target}}],edges:[],deliverables},
    purpose_document:purpose};
}

async function mockResults(page:Page,run:Run,current?:DeliverySnapshot,later?:DeliverySnapshot){
  await page.route(/\/api\/runs(?:[/?]|$)/,async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/runs'){
      const rows=[{run_id:run.run_id,workflow_id:workflowId,workflow_name:run.purpose_document?.name,
        started_utc:run.started_utc,version:run.version,status:run.status}];
      if(later)rows.push({...rows[0],run_id:laterId,started_utc:'2026-12-10T18:00:00.000Z'});
      await route.fulfill({json:rows});
      return;
    }
    if(path===`/api/runs/${run.run_id}`){await route.fulfill({json:run});return;}
    await route.fulfill({status:404});
  });
  await page.route(`**/api/deliveries/workflows/${workflowId}`,route=>route.fulfill({json:{workflow_id:workflowId,latest:later??null,
    history:[...(later?[later]:[]),...(current?[current]:[])]}}));
  if(current)await page.route(`**/api/deliveries/runs/${run.run_id}`,route=>route.fulfill({json:current}));
}

const available:DeliverySnapshot={run_id:runId,workflow_id:workflowId,state:'available',pinned:false,is_latest:false,can_retry:false,
  items:[{...deliverable,kind:'table',file:{...file,name:fileName}}]};
const later:DeliverySnapshot={...available,run_id:laterId,is_latest:true,items:[{...available.items[0],name:'更新后的发货清单'}]};

test('shows the selected run’s named deliverable, its location, and a keyboard-accessible download',async({page})=>{
  await page.setViewportSize({width:620,height:900});
  await mockResults(page,report(),available,later);
  await page.route(`**/api/deliveries/runs/${runId}/outputs/${stepId}/path`,route=>route.fulfill({
    contentType:'application/octet-stream',body:'订单号,状态\nA102,待发货\n',
  }));
  await page.goto(`/?run=${runId}`);

  const delivery=page.getByRole('region',{name:'交付成果'});
  await expect(delivery.getByRole('heading',{name:itemName})).toBeVisible();
  await expect(delivery.getByRole('status')).toContainText('本次运行 · 已保存 1 项成果');
  await expect(delivery.getByText('保存位置',{exact:true})).toBeVisible();
  await expect(delivery.getByText(target,{exact:true})).toBeVisible();
  await expect(delivery.getByText(stepId,{exact:true})).toBeHidden();
  await expect(delivery.getByText(runId,{exact:true})).toBeHidden();
  await expect(delivery.getByRole('heading',{name:'更新后的发货清单'})).toHaveCount(0);

  await delivery.getByText('预览表格（1 行）',{exact:true}).press('Enter');
  await expect(delivery.getByRole('cell',{name:'待发货'})).toBeVisible();
  const download=page.waitForEvent('download');
  await delivery.getByRole('button',{name:`下载文件 ${fileName}`}).press('Enter');
  expect((await download).suggestedFilename()).toBe(fileName);

  await delivery.getByText('交付技术详情',{exact:true}).press('Enter');
  await expect(delivery.getByText(runId,{exact:true})).toBeVisible();
  await expect(delivery.getByText(stepId,{exact:true})).toBeVisible();
  await delivery.getByRole('combobox',{name:'查看哪次交付'}).selectOption(laterId);
  await expect(delivery.getByRole('heading',{name:'更新后的发货清单'})).toBeVisible();
  await expect(delivery.getByText(runId,{exact:true})).toHaveCount(0);
  await expect(delivery.getByText(laterId,{exact:true})).toBeHidden();
  await expect(delivery.getByText(target,{exact:true})).toHaveCount(0);
});

test('多份交付成果共用一个技术详情入口，保留每份成果的来源',async({page})=>{
  const second={...available.items[0],name:'待核对名单',source:{node:'review_list',output:'path'}};
  await mockResults(page,report(),{...available,items:[...available.items,second]});
  await page.goto(`/?run=${runId}`);
  const delivery=page.getByRole('region',{name:'交付成果'});
  await expect(delivery.getByRole('heading',{name:second.name})).toBeVisible();
  await expect(delivery.getByRole('button',{name:/下载文件/})).toHaveCount(2);
  const details=delivery.locator('summary').filter({hasText:'技术详情'});
  await expect(details).toHaveCount(1);
  await expect(delivery.getByText(second.source.node,{exact:true})).toBeHidden();
  await details.click();
  for(const id of [runId,stepId,second.source.node])await expect(delivery.getByText(id,{exact:true})).toBeVisible();
});

test('keeps a failed save visible even when an older delivery has files',async({page})=>{
  const failed:DeliverySnapshot={...available,state:'failed',can_retry:true,items:[{...deliverable,kind:'table'}]};
  await mockResults(page,report(),failed,later);
  await page.goto(`/?run=${runId}`);

  const delivery=page.getByRole('region',{name:'交付成果'});
  await expect(delivery.getByRole('status')).toContainText('本次运行 · 保存失败');
  await expect(delivery.getByText(itemName,{exact:true})).toBeVisible();
  await expect(delivery.getByRole('button',{name:'重新保存交付成果'})).toBeVisible();
  await expect(delivery.getByRole('button',{name:/下载文件/})).toHaveCount(0);
  const end=page.getByRole('button',{name:'结束',exact:true});
  await expect(end).toContainText('交付保存失败');
  await end.click();
  const panel=page.getByRole('region',{name:'结束 · 交付清单'});
  await expect(panel.getByRole('button',{name:'重新保存交付成果'})).toBeVisible();
  await expect(panel.getByRole('button',{name:/下载文件/})).toHaveCount(0);
  await expect(panel).not.toContainText('更新后的发货清单');
  await expect(panel.getByRole('button',{name:'编辑交付清单'})).toHaveCount(0);
  await page.route(`**/api/deliveries/runs/${runId}/retry`,route=>route.fulfill({json:available}));
  await page.route(`**/api/deliveries/runs/${runId}`,route=>route.fulfill({json:available}));
  await panel.getByRole('button',{name:'重新保存交付成果'}).click();
  await expect(end).toContainText('已保存 1 项');
  await expect(panel.getByRole('button',{name:/下载文件/})).toHaveCount(1);
});

test('其他目录的同名文件不能证明计划中的文件已保存',async({page})=>{
  const run=report();
  run.outputs[stepId]={...file,path:'另一份资料/'+fileName};
  await mockResults(page,run,available);
  await page.goto(`/?run=${runId}`);
  const facts=page.getByTestId('task-'+stepId).getByLabel('节点要点');
  await expect(facts).toContainText(fileName);
  await expect(facts).not.toContainText('已保存');
});

test('shows an honest empty state when a completed run has no available outputs',async({page})=>{
  await mockResults(page,report(false));
  await page.goto(`/?run=${runId}`);
  await expect(page.getByRole('region',{name:'本次运行的成果'})).toContainText('这次运行没有可查看的成果。');
  await expect(page.getByRole('button',{name:/下载文件/})).toHaveCount(0);
});

test('leads with verified web collection counts and keeps navigation evidence collapsed',async({page})=>{
  const verifiedUrl='https://example.org/shipping/results';
  const entryUrl='https://example.org/shipping/start';
  const run={...report(false),browser_collection_progress:{[stepId]:{collected:2,limit:5,missing:1,end:'exhausted' as const,
    landed_url:entryUrl,records:[{url:verifiedUrl,collected_at:'2026-12-05T18:00:00.000Z',values:{地区:'南京',数量:null}}]}}};
  await mockResults(page,run);
  await page.goto(`/?run=${runId}`);

  const collection=page.getByRole('region',{name:/的采集结果$/});
  const fact=page.getByTestId('task-'+stepId).getByLabel('节点要点');
  await expect(fact).toContainText('2 条记录 · 1 处未公开');
  expect(await fact.innerText()).not.toContain(entryUrl);
  await expect(collection.getByRole('status')).toContainText('已核实 2 条记录 · 已到列表末尾 · 1 处信息未公开');
  await expect(collection.getByText(entryUrl,{exact:true})).toBeHidden();
  await collection.getByText('预览前 1 条记录',{exact:true}).press('Enter');
  await expect(collection.getByText('未公开',{exact:true})).toBeVisible();
  await expect(collection.getByRole('link',{name:'查看来源网页'})).toHaveAttribute('href',verifiedUrl);
});
