import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect,test} from '@playwright/test';
import type {Response} from '@playwright/test';
import {action,tree} from '../tests/fileStudio';
import type {PausedPlanPreview,Run} from '../src/runs/types';
import type {PurposeNode,PurposeTrace,PurposeWorkflowSpec} from '../src/workflows/purpose/types';
import {pausedPlanScope} from '../src/runs/plan/pausedPlanScope';

const postPath=(path:string)=>(response:Response)=>
  response.url().endsWith('/api/'+path)&&response.request().method()==='POST';

test('a changed card input marks its receiving operation directly and its downstream operation as affected',()=>{
  const card:PurposeNode={id:'bundle',kind:'purpose',name:'核对正文',purpose:'核对正文',
    inputs:{document:{kind:'text',value:'source.txt'}},outputs:{report:{kind:'text'}},completion:{ready:'已核对'},
    subflow:{nodes:[{id:'read',tool:'text.read',inputs:{}},{id:'check',tool:'text.read',inputs:{path:'source.txt'}}],
      bindings:[],order:[{source:'read',target:'check'}],input_map:[{port:'document',node:'read',input:'path'}],
      output_map:{report:{node:'check',output:'path'}},evidence:{ready:{node:'check',output:'path'}}}};
  const previous:PurposeWorkflowSpec={schema_version:5,name:'核对正文',nodes:[card],bindings:[],order:[],deliverables:[]};
  const edited:PurposeNode={...card,inputs:{document:{kind:'text',value:'replacement.txt'}}};
  const next:PurposeWorkflowSpec={...previous,nodes:[edited]};
  const trace:PurposeTrace={steps:{bundle_read:{node:'bundle',step:'read'},bundle_check:{node:'bundle',step:'check'}},purposes:{}};
  const run:Run={run_id:'run',version:'version',status:'PAUSED',nodes:{bundle_read:'SUCCEEDED',bundle_check:'PENDING'},
    outputs:{},purpose_document:previous,purpose_trace:trace,schedule:['bundle_read','bundle_check']};
  const preview:PausedPlanPreview={preview_digest:'digest',purpose_trace:trace,invalidated_steps:['bundle_read'],retained_steps:[],
    pending_steps:['bundle_read','bundle_check'],affected_steps:['bundle_read','bundle_check'],
    changes:[{node_id:'bundle',kind:'modified',field:'参数',before:'source.txt',after:'replacement.txt'}]};
  const scope=pausedPlanScope(run,next,preview);
  const marks=scope.canvas.subflows.get('bundle');
  expect(marks?.get('read')).toEqual(new Set(['changed','recalculate']));
  expect(marks?.get('check')).toEqual(new Set(['pending','affected']));
  expect(scope.stepOrder).toEqual(['bundle_read','bundle_check']);
  expect(scope.targets.changed).toEqual([{nodeId:'bundle'},{nodeId:'bundle',stepId:'read'}]);
  expect(scope.targets.added).toEqual([]);
  expect(scope.targets.removed).toEqual([]);

  const subflow=card.subflow!;
  const replacement:PurposeNode={...card,subflow:{...subflow,
    nodes:[{...subflow.nodes[0],id:'replacement'},subflow.nodes[1]],
    order:[{source:'replacement',target:'check'}],input_map:[{port:'document',node:'replacement',input:'path'}]}};
  const replaced=pausedPlanScope(run,{...previous,nodes:[replacement]},{
    ...preview, pending_steps:['new_read','bundle_check'],affected_steps:['new_read','bundle_check'],
    purpose_trace:{steps:{new_read:{node:'bundle',step:'replacement'},bundle_check:{node:'bundle',step:'check'}},purposes:{}},
  });
  expect(replaced.targets.added).toEqual([{nodeId:'bundle',stepId:'replacement'}]);
  expect(replaced.targets.removed).toEqual([{nodeId:'bundle',stepId:'read'}]);
  expect(replaced.removed).toEqual(['bundle_read']);
  expect(replaced.repeated).toEqual([]);
});

test('原画布保留已删节点，把新增节点错开放置，并可检查实际的执行依赖',async({page,request},testInfo)=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const name='整理交接资料';
  const filename=name+'.workflow.json';
  const target='交接副本.txt';
  for(const file of ['交接记录.txt','更新后的交接记录.txt','核对清单.txt','补充说明.txt']){
    await writeFile(join(workspace,file),'测试材料\n');
  }
  const workflow={schema_version:5,name,nodes:[
    {id:'material',name:'读取交接资料',tool:'text.read',inputs:{path:'交接记录.txt'}},
    {id:'reference',name:'读取独立核对材料',tool:'text.read',inputs:{path:'核对清单.txt'}},
    {id:'publish',name:'发布交接副本',tool:'file.copy',inputs:{target}},
    {id:'read_1',name:'附加检查',tool:'text.read',inputs:{path:'source.txt'}},
  ],bindings:[{source:{node:'material',output:'path'},target:{node:'publish',input:'source'}}],
  order:[{source:'reference',target:'publish'},{source:'publish',target:'read_1'}],
  deliverables:[{name:'交接副本',source:{node:'publish',output:'path'}}]};
  const layout={positions:{read_1:{x:735,y:98}},viewport:null};
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  await action(page,'查看计划').click();
  const plan=page.getByRole('dialog',{name:'确认执行计划'});
  await plan.getByRole('checkbox',{name:'执行此步前暂停 · 发布交接副本'}).check();
  const admitted=page.waitForResponse(postPath('runs'));
  await plan.getByRole('button',{name:'按计划执行'}).click();
  const admission=await admitted;
  expect(admission.ok(),await admission.text()).toBe(true);
  const {run_id}=await admission.json();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已暂停');
  await action(page,'编辑计划').click();
  const canvas=page.getByTestId('workflow-canvas');
  const previous=canvas.getByTestId('task-read_1');
  const added=canvas.getByTestId('task-read_2');
  const position=()=>previous.evaluate(el=>(el.closest('.react-flow__node') as HTMLElement).style.transform);
  await expect(previous).toBeVisible();
  const before=await position();
  expect(before).toContain('735px');

  await page.getByTestId('task-material').getByRole('button',{name:/来源文件/}).click();
  const picker=page.getByRole('dialog',{name:'选择来源文件'});
  await picker.getByRole('button',{name:'更新后的交接记录.txt',exact:true}).click();
  await picker.getByRole('button',{name:'用作节点输入'}).click();
  await previous.locator('.purpose-card-title').click();
  await action(page,'移除节点').click();
  await expect(previous).toHaveCount(0);
  await action(page,'在「发布交接副本」后添加节点').click();
  const library=page.getByRole('dialog',{name:'节点库'});
  await library.getByRole('combobox',{name:'读取文件方式'}).selectOption('text.read');
  await library.getByRole('button',{name:'添加读取文件'}).click();
  await added.getByRole('button',{name:/来源文件/}).click();
  await picker.getByRole('button',{name:'补充说明.txt',exact:true}).click();
  await picker.getByRole('button',{name:'用作节点输入'}).click();
  const settings=page.getByRole('tabpanel',{name:'节点配置'});
  await settings.getByText('步骤名称和预期结果',{exact:true}).click();
  await settings.getByRole('textbox',{name:'步骤名称',exact:true}).fill('读取补充说明');
  await settings.getByText('步骤名称和预期结果',{exact:true}).click();

  const checked=page.waitForResponse(postPath(`runs/${run_id}/paused-edit/preview`));
  await action(page,'检查修改影响').click();
  const response=await checked;
  expect(response.ok(),await response.text()).toBe(true);
  const preview:PausedPlanPreview=await response.json();
  expect(preview.execution_edges).toHaveLength(3);
  expect(preview.execution_edges).toEqual(expect.arrayContaining([
    {source:'material',target:'publish',kind:'data'},
    {source:'reference',target:'publish',kind:'order'},
    {source:'publish',target:'read_2',kind:'order'},
  ]));
  expect(preview).toMatchObject({invalidated_steps:['material'],retained_steps:['reference'],pending_steps:['material','publish','read_2']});

  const impact=page.getByRole('region',{name:'修改影响'});
  const graph=impact.getByRole('region',{name:'新计划依赖图'});
  await expect(graph).toHaveCount(0);
  await expect(impact.getByRole('button',{name:'展开明细'})).toHaveAttribute('aria-expanded','false');
  await expect(previous).toHaveAttribute('data-change','removed');
  await expect(previous).toHaveCSS('border-style','dashed');
  await expect(previous).toHaveCSS('border-color','rgb(109, 119, 136)');
  await expect(previous).toContainText('移除');
  await expect(previous.locator('button:enabled')).toHaveCount(0);
  expect(await position()).toBe(before);
  await expect(added).toHaveAttribute('data-change','added');
  await expect(added).toHaveCSS('border-style','dashed');
  await expect(added).toHaveCSS('border-color','rgb(36, 99, 220)');
  await expect(added).toContainText('新增');
  await expect(added).not.toContainText('有修改');
  await expect(canvas.getByTestId('task-material')).toHaveAttribute('data-change','changed');
  await expect(canvas.getByTestId('task-reference')).toContainText('保留结果');
  await expect(canvas.getByTestId('task-publish')).toContainText('受修改影响');
  await expect(canvas.locator('.purpose-order-edge.preview-removed')).toHaveCount(1);
  await expect(canvas.locator('.purpose-order-edge.preview-added')).toHaveCount(1);
  await expect(canvas.locator('.purpose-boundary-edge[aria-label="附加检查 运行结束"]')).toHaveCount(0);
  await expect(canvas.locator('.purpose-boundary-edge[aria-label="读取补充说明 运行结束"]')).toHaveCount(1);
  await expect(previous).toBeInViewport();
  await expect(added).toBeInViewport();
  const oldBox=(await previous.boundingBox())!,newBox=(await added.boundingBox())!;
  expect(oldBox.y+oldBox.height).toBeLessThan(newBox.y);
  await page.screenshot({path:testInfo.outputPath('inline-changes.png'),animations:'disabled'});
  await page.emulateMedia({colorScheme:'dark'});
  await expect(previous).toHaveCSS('border-color','rgb(155, 165, 181)');
  await expect(added).toHaveCSS('border-color','rgb(121, 176, 255)');
  await page.screenshot({path:testInfo.outputPath('inline-changes-dark.png'),animations:'disabled'});
  await page.emulateMedia({colorScheme:'light'});
  await page.setViewportSize({width:1080,height:700});
  await impact.getByRole('button',{name:/定位移除的节点/}).press('Enter');
  await expect.poll(()=>previous.evaluate(el=>el.closest('.react-flow__node')===document.activeElement)).toBe(true);
  await expect(previous).toBeInViewport({ratio:.9});
  await expect(settings.getByRole('combobox',{name:'选择节点'})).toHaveValue('');
  await impact.getByRole('button',{name:/定位新增的节点/}).click();
  await expect.poll(()=>added.evaluate(el=>el.closest('.react-flow__node')===document.activeElement)).toBe(true);
  await expect(added).toBeInViewport({ratio:.9});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await impact.getByRole('button',{name:'展开明细'}).click();
  await impact.getByRole('button',{name:'查看依赖图'}).click();
  await expect(graph.getByRole('region',{name:'重新计算'})).toContainText('读取交接资料');
  await expect(graph.getByRole('region',{name:'保留结果'})).toContainText('读取独立核对材料');
  await expect(graph.getByRole('region',{name:'待执行'})).toContainText('发布交接副本');
  await expect(graph.locator('[data-step=material]')).toContainText('直接修改');
  await expect(graph.locator('[data-step=publish]')).toContainText('受修改影响');
  await expect(graph.locator('[data-step=publish]')).not.toContainText('直接修改');
  await expect(graph.locator('[data-source=material][data-target=publish][data-kind=data]')).toHaveAttribute('d',/^M /);
  await expect(graph.locator('[data-source=reference][data-target=publish][data-kind=order]')).toHaveAttribute('d',/^M /);
  await expect(graph.locator('[data-target=read_1]')).toHaveCount(0);
  await expect(impact.getByRole('region',{name:'已移除 · 尚未执行'})).toContainText('附加检查');

  await impact.getByRole('button',{name:'按状态查看'}).click();
  await expect(graph).toHaveCount(0);
  await expect(impact.getByRole('region',{name:'重新计算'})).toContainText('读取交接资料');
  await impact.getByRole('button',{name:'查看依赖图'}).click();
  await expect(graph).toBeVisible();
  await graph.getByRole('button',{name:'在画布中定位 · 读取独立核对材料'}).click();
  await expect(page.getByRole('tabpanel',{name:'节点配置'}).getByRole('combobox',{name:'选择节点'})).toHaveValue('reference');
  await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
  await action(page,'关闭预览').click();
  await expect(previous).toHaveCount(0);
  await expect(added).not.toHaveAttribute('data-change','added');
  await expect(canvas.locator('.preview-removed')).toHaveCount(0);

  await action(page,'取消编辑').click();
  await page.getByRole('dialog',{name:'放弃这次计划修改？'}).getByRole('button',{name:'放弃修改'}).click();
  await action(page,'取消运行').click();
  await page.getByRole('dialog',{name:'确定取消这次运行？'}).getByRole('button',{name:'确认取消运行'}).click();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已取消');
});

test('跳过中间节点时，保留两端的原坐标，新连线绕开已移除的节点',async({page,request},testInfo)=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const name='直接交付原始资料',filename=name+'.workflow.json';
  const workflow={schema_version:5,name,nodes:[
    {id:'input',name:'读取原件',tool:'text.read',inputs:{path:'source.txt'}},
    {id:'middle',name:'复核文件',tool:'file.inspect',inputs:{}},
    {id:'output',name:'交付资料',tool:'file.copy',inputs:{target:'原件副本.txt'}},
  ],bindings:[
    {source:{node:'input',output:'path'},target:{node:'middle',input:'path'}},
    {source:{node:'middle',output:'path'},target:{node:'output',input:'source'}},
  ],order:[],deliverables:[{name:'资料副本',source:{node:'output',output:'path'}}]};
  const layout={positions:{},viewport:{x:110,y:163,zoom:.72}};
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout}));
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  await action(page,'查看计划').click();
  const plan=page.getByRole('dialog',{name:'确认执行计划'});
  await plan.getByRole('checkbox',{name:'执行此步前暂停 · 复核文件'}).check();
  await plan.getByRole('button',{name:'按计划执行'}).click();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已暂停');
  await action(page,'编辑计划').click();
  const canvas=page.getByTestId('workflow-canvas');
  const positions=()=>canvas.locator('.react-flow__node-purposeGraphNode').evaluateAll(cards=>
    Object.fromEntries(cards.map(card=>[card.getAttribute('data-id'),(card as HTMLElement).style.transform])));
  const middle=canvas.getByTestId('task-middle');
  await expect(middle).toBeVisible();
  const viewport=canvas.locator('.react-flow__viewport');
  await expect(viewport).toHaveCSS('transform',/matrix\(0\.72,/);
  const savedView=await viewport.evaluate(element=>getComputedStyle(element).transform);
  const before=await positions();
  expect(Object.keys(before).sort()).toEqual(['input','middle','output']);
  await middle.locator('.purpose-card-title').click();
  await action(page,'移除节点').click();
  await canvas.getByTestId('task-input').getByRole('button',{name:/读取原件 输出/}).click();
  await canvas.getByTestId('task-output').getByRole('button',{name:/交付资料 输入/}).click();
  await action(page,'检查修改影响').click();
  await expect(middle).toHaveAttribute('data-change','removed');
  await expect(page.locator('.impact-field-summary')).toContainText('交付资料');
  await expect(page.getByRole('region',{name:'将移除的停点'})).toContainText('复核文件');
  await expect.poll(positions).toEqual(before);
  const newWires=canvas.locator('.react-flow__edge.preview-added .react-flow__edge-path');
  await expect(newWires).toHaveCount(2);
  await expect(canvas.locator('.purpose-data-edge.preview-removed')).toHaveCount(2);
  await expect.poll(()=>newWires.evaluateAll(paths=>paths.every(path=>{
    const curve=path as SVGPathElement;
    const box=document.querySelector('[data-purpose-graph-node="middle"]')!.getBoundingClientRect();
    const midpoint=curve.getPointAtLength(curve.getTotalLength()/2).matrixTransform(curve.getScreenCTM()!);
    return midpoint.x>box.left&&midpoint.x<box.right&&midpoint.y>box.bottom;
  }))).toBe(true);
  await page.screenshot({path:testInfo.outputPath('inline-detour.png'),animations:'disabled'});
  await page.getByRole('button',{name:/定位移除的节点/}).click();
  await expect(viewport).not.toHaveCSS('transform',savedView);
  await action(page,'关闭预览').click();
  await expect(viewport).toHaveCSS('transform',savedView);
  await expect(middle).toHaveCount(0);
  await action(page,'取消编辑').click();
  await page.getByRole('dialog',{name:'放弃这次计划修改？'}).getByRole('button',{name:'放弃修改'}).click();
  await expect(canvas.locator('.preview-removed,.preview-added')).toHaveCount(0);
  await action(page,'取消运行').click();
  await page.getByRole('dialog',{name:'确定取消这次运行？'}).getByRole('button',{name:'确认取消运行'}).click();
  await expect(page.locator('.studio-run-strip .run-status')).toHaveText('已取消');
});
