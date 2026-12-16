import {test,expect} from '@playwright/test';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {action,expectSaved,tree} from '../tests/fileStudio';

test('先描述任务、修改初稿再采用，采用和预览都不执行任务',async({page})=>{
  const requests:string[]=[];
  page.on('request',request=>{
    if(request.method()==='POST')requests.push(new URL(request.url()).pathname);
  });
  await page.goto('/');
  const input=page.getByRole('textbox',{name:'任务描述'});
  await expect(input).toBeVisible();
  await action(page,'使用帮助').click();
  const guide=page.getByRole('dialog',{name:'工作流使用帮助'});
  await guide.getByText('如何修改后继续？').click();
  await expect(guide).toContainText('取消运行后无法继续');
  await guide.press('Escape');
  await expect(action(page,'使用帮助')).toBeFocused();
  const start=page.getByRole('region',{name:'创建工作流'});
  const generate=action(page,'生成初稿');
  await expect(start).toContainText('使用自然语言描述你的目标');
  await expect(start.getByRole('group',{name:'填入示例'})).toHaveCount(0);
  await expect(start).not.toContainText(/整理订单|筛选记录|分析视频|可能产生费用/);
  await expect(input).toHaveAttribute('placeholder','写下要处理的材料和期望的结果…');
  await expect(generate).toBeDisabled();
  await input.fill('写');
  await expect(input).toHaveAccessibleDescription(/再多写一点/);
  await expect(generate).toBeDisabled();
  await input.fill('写一份道具交接说明');
  await expect(start.getByText(/再多写一点/)).toHaveCount(0);
  await expect(generate).toHaveAccessibleDescription(/可能产生费用/);
  expect(requests).not.toContain('/api/authoring/purposes');
  await generate.click();
  const review=page.getByRole('region',{name:'建议预览'});
  await expect(review).toContainText('任务尚未执行');
  await expect(action(page,'执行')).toHaveCount(0);
  await action(page,'修改要求').click();
  await expect(input).toBeFocused();
  await expect(input).toHaveValue('写一份道具交接说明');
  await action(page,'生成初稿').click();
  await action(page,'采用建议').click();
  await expectSaved(page);
  await expect(action(page,'校验')).toHaveCount(0);
  await expect(action(page,'设置交付')).toHaveCount(0);
  await action(page,'结束').click();
  await expect(page.getByRole('heading',{name:/交付结果/})).toBeVisible();
  await action(page,'查看计划').click();
  const summary=page.getByRole('region',{name:'运行前核对'});
  await expect(summary).toContainText('交接说明');
  await expect(summary).toContainText('校验通过，尚未执行');
  expect(requests.filter(path=>path==='/api/validate')).toHaveLength(1);
  await action(page,'取消').click();
  expect(requests).not.toContain('/api/runs');
});

test('未配置模型时可以直接选择文件，打开工作流后能找到交付结果',async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  await page.route('**/api/bootstrap',async route=>{
    const response=await route.fetch();
    await route.fulfill({response,json:{...await response.json(),model_configured:false,planner_configured:false}});
  });
  const calls:string[]=[];
  page.on('request',request=>{if(request.method()==='POST')calls.push(new URL(request.url()).pathname);});
  const filename='周报汇总.workflow',target='周报/本周明细.csv';
  await mkdir(join(workspace,'周报'),{recursive:true});
  const workflow={schema_version:5,name:'周报汇总',nodes:[
    {id:'private_input_key',tool:'file.inspect',name:'读取周报',inputs:{path:'销售材料.csv'}},
    {id:'private_publish_key',tool:'data.export_csv',name:'导出周报',inputs:{target}},
  ],bindings:[{source:{node:'private_input_key',output:'path'},target:{node:'private_publish_key',input:'source'}}],
    order:[],deliverables:[{name:'本周明细',source:{node:'private_publish_key',output:'path'}}]};
  await writeFile(join(workspace,'销售材料.csv'),'地区,金额\n华东,530\n');
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  await page.goto('/');
  await expect(page.getByText(/尚未配置 AI 规划服务/)).toBeVisible();
  await page.getByRole('button',{name:/从文件开始/}).click();
  const picker=page.getByRole('dialog',{name:'选择来源文件'});
  await picker.getByRole('button',{name:'销售材料.csv',exact:true}).click();
  await picker.getByRole('button',{name:'用作节点输入'}).click();
  await expect(picker).toBeHidden();
  await expectSaved(page);
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  const publisher=page.getByTestId('task-private_publish_key');
  await expect(publisher.getByRole('button',{name:'已设为交付物 · 本周明细'})).toBeVisible();
  await expect(page.getByTestId('task-private_input_key').getByRole('button',{name:/已设为交付物/})).toHaveCount(0);
  await action(page,'查看计划').click();
  const overview=page.getByRole('region',{name:'运行前核对'});
  await expect(overview).toContainText(target);
  expect(await overview.innerText()).not.toMatch(/private_|\b[0-9a-f]{12}/);
  await action(page,'按计划执行').click();
  const strip=page.getByRole('region',{name:'画布计划与进度'});
  await expect(strip).toContainText('已完成',{timeout:15000});
  await expect(strip).toContainText('2/2 步',{timeout:15000});
  await expect(strip.locator('progress')).toHaveAttribute('value','2');
  await expect(strip.locator('progress')).toHaveAttribute('max','2');
  await expect(publisher.getByLabel('已设为交付物 · 本周明细')).toBeVisible();
  await expect(publisher.getByLabel('节点要点')).toContainText('已保存本周明细.csv');
  await action(page,'结束').click();
  const end=page.getByRole('region',{name:'结束 · 交付清单'});
  await expect(end.getByRole('button',{name:/下载文件/})).toHaveCount(1);
  await expect(action(page,'结束')).toContainText('已保存 1 项');
  await expect(end.getByText('管理历史文件')).toHaveCount(0);
  await action(page,'流程详情').click();
  await strip.getByRole('button',{name:'查看结果'}).click();
  const results=page.getByRole('region',{name:'本次结果'});
  await expect(results).toBeFocused();
  await expect(results).toContainText(target);
  expect(await results.innerText()).not.toMatch(/private_|\.runtime|[a-f0-9]{12}/);
  expect(await readFile(join(workspace,target),'utf8')).toContain('华东');
  expect(calls).not.toContain('/api/authoring/purposes');
});

test('尚未展开的目标先询问规划方式，返回配置不会调用模型',async({page})=>{
  const requests:string[]=[];
  page.on('request',req=>{
    const url=new URL(req.url());
    if(req.method()==='POST'&&(/\/api\/(authoring\/purposes|runs)$/.test(url.pathname)))requests.push(url.pathname);
  });
  await page.goto('/');
  await tree(page).getByRole('button',{name:'首次运行展开.workflow.json',exact:true}).click();
  await action(page,'执行').click();
  const prompt=page.getByRole('dialog',{name:'这个目标还没有执行步骤'});
  await expect(prompt).toContainText('可能产生费用');
  await expect(prompt).toContainText('准备交接材料');
  await prompt.getByRole('button',{name:'返回节点配置'}).click();
  await expect(page.getByRole('tabpanel',{name:'节点配置'})).toBeVisible();
  expect(requests).toEqual([]);
});

test('权限提示定位到未勾选项，查看权限不会批准运行',async({page,request})=>{
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const filename='浏览许可核对.workflow';
  const workflow={schema_version:5,name:'浏览许可核对',nodes:[{
    id:'internal_browse_key',name:'查阅资料',tool:'browser.browse',inputs:{url:'https://example.org/records'},
  }],bindings:[],order:[],deliverables:[]};
  await writeFile(join(workspace,filename),JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  const submissions:string[]=[];
  await page.route('**/api/runs',async route=>{
    const request=route.request();
    if(request.method()==='POST'){
      submissions.push(request.method());
      await route.abort();
    }else await route.continue();
  });
  await page.goto('/');
  await tree(page).getByRole('button',{name:filename,exact:true}).click();
  await action(page,'查看计划').click();
  const permission=page.getByRole('checkbox',{name:/允许本次运行从以下 HTTPS/});
  await expect(action(page,'查看所需权限')).toHaveCount(0);
  await expect(action(page,'授权并执行')).toBeDisabled();
  await action(page,'查看待确认权限').click();
  await expect(permission).toBeFocused();
  await expect(permission).not.toBeChecked();
  await expect(page.getByRole('dialog')).toContainText('https://example.org/records');
  await permission.check();
  await expect(action(page,'授权并执行')).toBeEnabled();
  await action(page,'取消').click();
  expect(submissions).toEqual([]);
});

test('首页只提供一次创建入口，目标分组和选择应用都可从节点库找到',async({page})=>{
  await page.goto('/');
  await expect(page.getByRole('textbox',{name:'任务描述'})).toBeVisible();
  await expect(action(page,'新任务')).toHaveCount(0);
  await expect(action(page,'返回首页')).toHaveCount(0);
  await expect(action(page,'流程详情')).toHaveCount(0);
  await expect(action(page,'按目标组织多个步骤')).toHaveCount(0);
  await action(page,'更多操作').click();
  const actions=page.getByRole('dialog',{name:'更多操作'});
  await expect(actions.getByRole('button',{name:'导入工作流'})).toBeVisible();
  await expect(actions.getByRole('button',{name:'另存为'})).toHaveCount(0);
  await actions.press('Escape');
  await action(page,'添加节点').click();
  const library=page.getByRole('dialog',{name:'节点库'});
  const search=library.getByRole('searchbox',{name:'搜索节点'});
  await expect(search).toBeFocused();
  await expect(library.getByRole('textbox',{name:'工作目标'})).toBeHidden();
  await search.fill('电脑操作');
  await expect(library.getByRole('button',{name:'Simulated roster console'})).toBeVisible();
  await expect(library.getByRole('button',{name:'先添加节点，稍后选择应用'})).toHaveCount(0);
  await library.getByRole('button',{name:'选择应用',exact:true}).click();
  const picker=page.getByRole('dialog',{name:'选择桌面应用'});
  await expect(picker.getByRole('searchbox',{name:'查找本机应用'})).toBeVisible();
  await picker.press('Escape');
  await search.fill('');
  await library.getByText('按目标组织多个步骤',{exact:true}).click();
  await library.getByRole('textbox',{name:'工作目标'}).fill('汇总发货记录');
  await action(page,'添加目标').click();
  await expectSaved(page);
  await expect(page.getByText('有 1 个目标还需要添加执行步骤。')).toBeVisible();
  await action(page,'返回首页').click();
  await expect(page.getByRole('textbox',{name:'任务描述'})).toBeFocused();
});

test('没有已配置应用时，节点库区分立即选择和稍后配置',async({page})=>{
  await page.route('**/api/bootstrap',async route=>{
    const response=await route.fetch();
    const data=await response.json();
    await route.fulfill({response,json:{...data,purpose_operations:{...data.purpose_operations,computer:[]}}});
  });
  await page.goto('/');
  await action(page,'添加节点').click();
  const library=page.getByRole('dialog',{name:'节点库'});
  await library.getByRole('searchbox',{name:'搜索节点'}).fill('电脑操作');
  await expect(library.getByRole('button',{name:'选择应用',exact:true})).toBeVisible();
  await expect(library.getByRole('button',{name:'先添加节点，稍后选择应用'})).toBeVisible();
});
