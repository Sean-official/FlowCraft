import {expect,test} from '@playwright/test';

test('连线跟随当前步骤，分支、减少动态效果和暂停各自保留正确的状态',async({page})=>{
  const runId='42000000-0000-4000-8000-000000000001';
  const nodes=[
    {id:'orders',tool:'file.inspect',name:'读取订单',inputs:{path:'销售订单.csv'}},
    {id:'ship',tool:'data.export_csv',name:'导出发货清单',inputs:{target:'发货清单.csv'}},
    {id:'archive',tool:'data.export_csv',name:'归档订单',inputs:{target:'订单归档.csv'}},
  ];
  const source={node:'orders',output:'path'};
  const bindings=['ship','archive'].map(node=>({source,target:{node,input:'source'}}));
  const workflow={name:'整理订单',schema_version:5,nodes,bindings,order:[],
    deliverables:[{name:'发货清单',source:{node:'ship',output:'path'}}]};
  const run={run_id:runId,started_utc:'2026-12-05T18:00:00.000Z',version:'saved',status:'RUNNING',
    purpose_document:workflow,options:{execution:'background'},outputs:{},
    nodes:{orders:'RUNNING',ship:'PENDING',archive:'PENDING'}};
  await page.route(/\/api\/runs(?:[/?]|$)/,async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/runs')return route.fulfill({json:[{...run,workflow_name:workflow.name}]});
    if(path==='/api/runs/'+runId)return route.fulfill({json:run});
    await route.fulfill({status:404});
  });
  await page.emulateMedia({reducedMotion:'no-preference'});
  await page.goto('/?run='+runId);
  const active=page.locator('.wire-active');
  await expect(page.locator('.purpose-boundary-edge.wire-active')).toHaveCount(1);
  await expect(active).toHaveCount(1);
  run.nodes.orders='SUCCEEDED';
  run.nodes.archive='RUNNING';
  await expect(active).toHaveCount(2);
  await expect(page.locator('.purpose-boundary-edge.wire-active')).toHaveCount(0);
  for(const kind of ['order','data']){
    const wire=page.locator('.purpose-'+kind+'-edge.wire-active');
    await expect(wire).toHaveAttribute('aria-label',/归档订单/);
    const glyph=wire.locator('.wire-glyph').first();
    await expect(glyph).toBeVisible();
    const position=()=>glyph.evaluate(el=>getComputedStyle(el).offsetDistance);
    const initial=await position();
    await expect.poll(position).not.toBe(initial);
    const error=await glyph.evaluate(el=>{
      const track=el.closest('.wire-motion')!.querySelector('path')!;
      const fraction=parseFloat(getComputedStyle(el).offsetDistance)/100;
      const expected=track.getPointAtLength(fraction*track.getTotalLength());
      const origin=new DOMPoint().matrixTransform((el as SVGGElement).getScreenCTM()!)
        .matrixTransform(track.getScreenCTM()!.inverse());
      return Math.hypot(origin.x-expected.x,origin.y-expected.y);
    });
    expect(error).toBeLessThan(2);
  }
  await page.emulateMedia({reducedMotion:'reduce'});
  await expect(active.locator('.wire-motion').first()).toBeHidden();
  await expect(active.locator('[data-wire=data]')).toBeVisible();
  await expect(active.locator('[data-wire=order]')).toBeVisible();
  await page.emulateMedia({reducedMotion:'no-preference'});
  await expect(active.locator('.wire-motion').first()).toBeVisible();
  run.nodes.archive='SUCCEEDED';
  run.nodes.ship='RUNNING';
  await expect(page.locator('.purpose-data-edge.wire-active')).toHaveAttribute('aria-label',/导出发货清单/);
  // A pause request can arrive while the last node still reports RUNNING.
  run.status='PAUSING';
  await expect(active).toHaveCount(0);
  await expect(page.locator('.wire-glyph')).toHaveCount(0);
});
