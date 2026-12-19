import {expect,test,type Page} from '@playwright/test';

const id='6e500000-0000-4000-8000-000000000004';
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=','base64');

async function setup(page:Page){
  const nodes=['inspect','select'].map((node,i)=>({id:node,kind:'computer',capability:'fixture',
    task:i?'选中压缩包中的月报':'核对归档信息',inputs:{},output:{kind:'json',format:'json'}}));
  const name='查看压缩包中的月报';
  const run={run_id:id,version:'saved-version',status:'RUNNING',started_utc:'2026-12-16T17:00:00Z',
    nodes:{inspect:'SUCCEEDED',select:'RUNNING'},options:{execution:'background'},outputs:{},
    purpose_document:{schema_version:5,name,nodes,bindings:[],order:[],deliverables:[]},
    workflow:{schema_version:3,name,nodes:nodes.map(n=>({id:n.id,tool:'app.background_artifact',inputs:{}})),edges:[],deliverables:[]}};
  const action={id:'opaque-action',action:'click',state:'VERIFIED',backend:'native_uia_selection',
    verification:'target_selected',before_frame_id:'before',after_frame_id:'after'};
  const data={run_id:id,version:run.version,state:'RUNNING',child_run_id:'opaque-child',application_name:'WinRAR',
    activity:'verify',readback_only:true,observation_count:4,recovery_count:1,ledger_state:'CLEAR',decision_source:'local',
    route:{state:'IN_FLIGHT',backend:'background_cu'},cleanup:null as Record<string,boolean>|null,
    latest_frame_id:'after',actions:[action],interface_check:{label:'月报.txt',role:'listitem',state:'selected'},
    publication:{state:'NOT_REQUESTED',target:null,artifact:null as null|{size:number;sha256:string}}};
  const frames:string[]=[];
  await page.route(/\/api\/runs(?:[/?]|$)/,async route=>{
    const path=new URL(route.request().url()).pathname;
    if(path==='/api/runs')return route.fulfill({json:[{...run,workflow_name:name}]});
    if(path==='/api/runs/'+id)return route.fulfill({json:run});
    const match=path.match(/background-evidence\/(inspect|select)(?:\/frames\/(\w+))?$/);
    if(!match)return route.fulfill({status:404});
    const [,node,frame]=match;
    if(frame){
      frames.push(frame);
      return route.fulfill({contentType:'image/png',body:png});
    }
    return route.fulfill({json:{...data,node_id:node,...(node==='inspect'?{
      application_name:'归档查看器',activity:'complete',state:'SUCCEEDED',route:{state:'VERIFIED',backend:'background_cu'},
      actions:[],observation_count:2,latest_frame_id:null,cleanup:{confirmed:true,worker_released:true,desktop_released:true},
      publication:{state:'NOT_REQUESTED',target:null,artifact:{size:55,sha256:'e'.repeat(64)}},
      interface_check:{label:'信息',role:'button',state:'present'},
    }:{})}});
  });
  await page.goto('/?run='+id);
  const panel=page.getByTestId('background-evidence');
  if(!await panel.isVisible() && await page.locator('#workbench-tab-run').isVisible())
    await page.locator('#workbench-tab-run').click();
  await expect(panel).toBeVisible();
  return {panel,frames,data,run};
}

test('当前后台步骤可回看前后截图，选中的历史画面不会被进度刷新覆盖',async({page})=>{
  const {panel,frames,data}=await setup(page);
  await expect(panel.getByText('WinRAR',{exact:true})).toBeVisible();
  await expect(panel.getByText('正在核对结果',{exact:true})).toBeVisible();
  await expect(panel.getByText('本机判断',{exact:true})).toBeVisible();
  const card=page.getByTestId('task-select');
  await expect(card).toContainText('WinRAR');
  await expect(card).toContainText('正在核对结果');
  await expect(card).toContainText('核验结果');
  await expect(card).not.toContainText('待选择应用');
  await expect(panel.getByText('已观察 4 次')).toBeVisible();
  await expect(panel.getByText('已核实 1 次操作')).toBeVisible();
  await expect(panel.getByText('已选中条目',{exact:true})).toBeVisible();
  const before=panel.getByRole('button',{name:'操作前',exact:true});
  await before.click();
  await expect.poll(()=>frames.at(-1)).toBe('before');
  data.latest_frame_id='newest';
  data.activity='cleanup';
  await expect(panel.getByText('正在关闭应用')).toBeVisible();
  await expect(before).toHaveAttribute('aria-pressed','true');
  await expect(panel.getByText('操作前截图 · 历史画面')).toBeVisible();
  expect(frames.at(-1)).toBe('before');
  await panel.getByRole('button',{name:'操作后',exact:true}).click();
  await expect.poll(()=>frames.at(-1)).toBe('after');
  await panel.getByRole('button',{name:'返回最新画面'}).click();
  await expect.poll(()=>frames.at(-1)).toBe('newest');
  expect(await panel.innerText()).not.toMatch(/opaque|native_uia|target_selected|saved-version/);
  const select=page.getByRole('combobox',{name:'后台步骤'});
  await select.selectOption('inspect');
  await expect(panel.getByText('归档查看器')).toBeVisible();
  await expect(panel.getByText('核验完成')).toBeVisible();
  await expect(panel.getByRole('button',{name:'操作前'})).toHaveCount(0);
  await select.selectOption('');
  await expect(panel.getByText('WinRAR')).toBeVisible();
});

test('未确认的操作、回收失败和旧版本回执不能显示成功',async({page})=>{
  const {panel,data}=await setup(page);
  data.cleanup={confirmed:false,worker_released:true,desktop_released:false};
  data.state='SUCCEEDED';
  data.activity='complete';
  await expect(panel.getByText('需要核对',{exact:true})).toBeVisible();
  await expect(panel.getByText('核验完成')).toHaveCount(0);
  data.cleanup=null;
  data.actions[0].state='UNKNOWN';
  data.ledger_state='UNKNOWN';
  await expect(panel.getByRole('region',{name:'操作回看'}).getByText('结果待核对',{exact:true})).toBeVisible();
  await expect(panel.getByText('已核实 0 次操作')).toBeVisible();
  data.version='older';
  await expect(panel).toContainText('暂时无法核对后台记录');
  await expect(page.getByTestId('task-select')).not.toContainText('WinRAR');
  await expect(panel.getByTestId('background-evidence-image')).toHaveCount(0);
  await expect(panel.getByText('WinRAR')).toHaveCount(0);
});
