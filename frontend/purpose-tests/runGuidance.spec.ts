import {expect,test,type Page} from '@playwright/test';
import type {Run,RunReviewKind} from '../src/runs/types';
import type {PurposeWorkflowSpec} from '../src/workflows/purpose/types';

const recentId='10000000-0000-4000-8000-000000000001';
const unknownId='10000000-0000-4000-8000-000000000002';
const interruptedId='10000000-0000-4000-8000-000000000003';
const approvalId='10000000-0000-4000-8000-000000000004';
const source='读取已核验材料';
const target='deliveries/shipping-list.txt';
const readId='read_material';
const writeId='shipment__write_manifest';

function report(runId:string,name:string,status:string,stepStatus:string):Run{
  const purpose:PurposeWorkflowSpec={schema_version:5,name,nodes:[
    {id:readId,name:source,tool:'text.read',inputs:{path:'source.txt'}},
    {id:'shipment',kind:'purpose',name:'准备发货交付',purpose:'交付已核验的发货清单',inputs:{},outputs:{},completion:{},
      subflow:{nodes:[{id:'write_manifest',name:'导出发货清单',tool:'file.copy',inputs:{target}}],
        order:[],bindings:[],input_map:[],output_map:{},evidence:{}}},
  ],order:[{source:readId,target:'shipment'}],bindings:[],deliverables:[]};
  return {run_id:runId,started_utc:'2026-12-12T18:00:00.000Z',status,version:'record-version',checkpoint_id:'saved-checkpoint',
    nodes:{[readId]:'SUCCEEDED',[writeId]:stepStatus},outputs:{[readId]:{content:'发货材料'}},
    options:{execution:'background'},schedule:[readId,writeId],next_nodes:[writeId],
    workflow:{schema_version:3,name,nodes:[{id:readId,tool:'text.read',inputs:{path:'source.txt'}},
      {id:writeId,tool:'file.copy',inputs:{target}}],edges:[{source:readId,target:writeId}]},
    purpose_document:purpose,purpose_trace:{steps:{[readId]:{node:readId},[writeId]:{node:'shipment',step:'write_manifest'}},
      purposes:{shipment:{steps:[writeId],outputs:{},evidence:{}}}},
    purpose_progress:{shipment:{status:stepStatus,steps:{write_manifest:stepStatus}}}};
}

async function useRunReports(page:Page,runs:{run:Run;review_kind?:RunReviewKind}[]){
  const writes:{path:string;body:Record<string,unknown>}[]=[];
  await page.route(/\/api\/runs(?:[/?]|$)/,async route=>{
    const request=route.request();
    const path=new URL(request.url()).pathname;
    if(path==='/api/runs'&&request.method()==='GET'){
      await route.fulfill({json:runs.map(({run,review_kind})=>({run_id:run.run_id,workflow_name:run.purpose_document?.name,
        started_utc:run.started_utc,version:run.version,status:run.status,review_kind}))});
      return;
    }
    const [,id='',action='']=path.split('/').slice(2);
    const item=runs.find(({run})=>run.run_id===id);
    if(item&&request.method()==='GET'&&!action){
      await route.fulfill({json:item.run});
      return;
    }
    if(request.method()==='POST'){
      writes.push({path,body:request.postDataJSON()});
      if(item&&id===interruptedId&&action==='resume'){
        item.run=report(id,'中断的发货交付','SUCCEEDED','SUCCEEDED');
        await route.fulfill({status:202,json:{run_id:id}});
        return;
      }
    }
    await route.fulfill({status:409,json:{detail:'此合成场景只提供运行记录。'}});
  });
  return writes;
}

const pending=(page:Page)=>page.getByRole('region',{name:'待处理的运行'});
const status=(page:Page)=>page.locator('.studio-run-strip .run-status');
const guidance=(page:Page)=>page.getByRole('region',{name:'运行状态说明'});

test('finds an unknown write from another run and moves keyboard focus to the affected step',async({page})=>{
  await page.setViewportSize({width:580,height:850});
  const unknown={...report(unknownId,'待核对的发货交付','FAILED','FAILED'),error_type:'ReplayBlocked'};
  const writes=await useRunReports(page,[{run:report(recentId,'已归档的发货交付','SUCCEEDED','SUCCEEDED')},
    {run:unknown,review_kind:'result_review'}]);
  await page.goto('/?run='+recentId);
  await expect(status(page)).toHaveText('已完成');

  const open=pending(page).getByRole('button',{name:/待核对的发货交付.*结果未知/});
  await open.press('Enter');
  const review=page.getByRole('region',{name:'核对操作结果'});
  await expect(review.getByRole('heading')).toBeFocused();
  await expect(status(page)).toHaveText('结果未知');
  await expect(page.getByRole('combobox',{name:'选择运行'}).locator('option:checked')).toHaveText(/待核对的发货交付.*结果未知/);
  await expect(review).toContainText('导出发货清单');
  await expect(review).toContainText(target);
  await expect(review).toContainText('请先打开目标文件');
  await expect(review).toContainText('确认前不要重试或另开运行');
  await expect(page.getByRole('button',{name:/^(继续运行|从检查点恢复|编辑计划|重新规划|取消运行)$/})).toHaveCount(0);

  await review.getByRole('button',{name:'在画布中定位步骤'}).press('Enter');
  const step=page.getByRole('group',{name:'导出发货清单 · 结果未知'});
  await expect(step).toBeFocused();
  await expect(step.getByTestId('task-write_manifest')).toHaveAttribute('data-execution-state','UNKNOWN');
  expect(writes).toEqual([]);
});

test('reopens an interrupted run with the verified step and its saved checkpoint',async({page})=>{
  const run=report(interruptedId,'中断的发货交付','INTERRUPTED','INTERRUPTED');
  const writes=await useRunReports(page,[{run}]);
  await page.goto('/');
  await pending(page).getByRole('button',{name:/中断的发货交付.*已中断/}).press('Enter');
  await expect(page.getByRole('region',{name:'本次运行状态'})).toBeFocused();
  await expect(status(page)).toHaveText('已中断');
  await expect(guidance(page)).toContainText(`上次已确认完成「${source}」`);
  await expect(guidance(page)).toContainText('输入和已完成结果通过核验后，将从检查点继续');
  await expect(guidance(page)).toContainText(/待恢复步骤.*导出发货清单/);
  await expect(page.getByRole('button',{name:'编辑计划',exact:true})).toHaveCount(0);

  await page.getByRole('button',{name:'从检查点恢复',exact:true}).press('Enter');
  await expect(status(page)).toHaveText('已完成');
  expect(writes).toMatchObject([{path:`/api/runs/${interruptedId}/resume`,body:{version:run.version,checkpoint_id:run.checkpoint_id}}]);
});

test('dismisses an overwrite approval with the keyboard and returns focus to its entry point',async({page})=>{
  const run={...report(approvalId,'待审批的发货交付','WAITING_APPROVAL','WAITING_APPROVAL'),pending_approval:{
    action_id:writeId,digest:'approval-digest',source:'source.txt',target,source_hash:'next-sha',target_hash:'original-sha',
  }};
  const writes=await useRunReports(page,[{run}]);
  await page.goto('/?run='+approvalId);
  const dialog=page.getByRole('dialog',{name:'确认覆盖已有文件'});
  await expect(dialog.getByRole('heading')).toBeFocused();
  await expect(dialog).toContainText('导出发货清单');
  await expect(dialog).toContainText(target);
  await dialog.getByRole('heading').press('Escape');
  await expect(dialog).toBeHidden();

  const approval=page.getByRole('button',{name:'审阅覆盖操作'});
  await expect(approval).toBeFocused();
  await expect(status(page)).toHaveText('等待审批');
  await expect(guidance(page)).toContainText(/待审批步骤.*导出发货清单/);
  await expect(page.getByRole('button',{name:'继续运行',exact:true})).toHaveCount(0);
  await approval.press('Enter');
  await expect(dialog.getByRole('heading')).toBeFocused();
  expect(writes).toEqual([]);
});
