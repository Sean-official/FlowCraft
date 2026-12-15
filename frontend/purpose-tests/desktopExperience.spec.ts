import {expect,test} from '@playwright/test';

const application={id:'a'.repeat(64),name:'示例文本编辑器',executable:'C:\\Sample\\TextEditor.exe',
  sha256:'b'.repeat(64),digest:'c'.repeat(64),arguments:['{document}']};
const nodeId='save_private_record';
const runId='10000000-0000-4000-8000-000000000021';
const plan={name:'保存会议记录',nodes:[{id:nodeId,title:'保存文本',goal:'保存当前文档。',inputs:['已写好的会议记录'],
  outputs:['一份会议记录'],depends_on:[],checks:[],files:[{path:'document.txt',utf8_text:'下周安排进度评审。'}]}]};

test('uses a plain-text completion condition and requires approval for the displayed launch file',async({page})=>{
  let version='d'.repeat(64);
  let document=plan;
  const launchRequests:unknown[]=[];
  await page.route('**/api/system-apps',route=>route.fulfill({json:{apps:[{id:application.id,name:application.name}]}}));
  await page.route(/\/api\/desktop-workflows(?:\/|$)/,async route=>{
    const request=route.request();
    const endpoint=new URL(request.url()).pathname.split('/').at(-1);
    if(endpoint==='resolve-application'){
      await route.fulfill({json:application});
      return;
    }
    if(endpoint==='edit'){
      document=request.postDataJSON().plan;
      version='e'.repeat(64);
    }
    if(endpoint==='run')launchRequests.push(request.postDataJSON());
    await route.fulfill({json:{run_id:runId,version,plan:document,application,presented:endpoint==='present'||endpoint==='run',
      runtime:{model_calls:1,actions:0,tokens_charged:20},state:endpoint==='run'?'SUCCEEDED':'PLAN_READY',
      ...(endpoint==='run'?{report:{passed:true,cleanup:{confirmed:true}}}:{})}});
  });
  await page.goto('/');
  await expect(page.getByRole('button',{name:'系统应用',exact:true})).toHaveCount(0);
  await expect(page.getByRole('button',{name:'桌面工作流',exact:true})).toHaveCount(0);
  const more=page.getByRole('button',{name:'更多操作',exact:true});
  await more.click();
  const experimental=page.getByRole('region',{name:'实验功能'});
  await experimental.getByRole('button',{name:'桌面工作流',exact:true}).click();
  await expect(page.getByText('实验功能', {exact:true})).toBeVisible();
  await expect(page.getByRole('button',{name:'生成计划',exact:true})).toBeDisabled();
  await page.getByRole('textbox',{name:'桌面任务目标'}).fill('在新文档中保存一份示例会议记录。');
  await page.getByRole('button',{name:'选择应用',exact:true}).click();
  const picker=page.getByRole('dialog',{name:'选择桌面应用'});
  await picker.getByRole('searchbox',{name:'搜索应用名称'}).fill('没有匹配的示例');
  await expect(picker.getByText('没有匹配的应用。试试输入应用名称的一部分。')).toBeVisible();
  await picker.getByRole('searchbox',{name:'搜索应用名称'}).fill('文本');
  await picker.getByRole('button',{name:application.name}).press('Enter');
  await page.getByRole('button',{name:'生成计划',exact:true}).click();

  const section=page.getByRole('region',{name:'步骤详情'});
  const expectedText=section.getByRole('textbox',{name:'保存后的预期文字'});
  await expect(expectedText).toHaveValue('下周安排进度评审。');
  await expect(section.getByText(nodeId,{exact:true})).toBeHidden();
  await expectedText.fill('下周一安排进度评审。');
  await section.getByRole('button',{name:'保存修改'}).click();
  await expect.poll(()=>document.nodes[0].files[0].utf8_text).toBe('下周一安排进度评审。');
  await expect(page.getByText('点击画布中的步骤核对计划，再确认应用启动授权。')).toBeVisible();
  const start=page.getByRole('button',{name:'开始运行'});
  await expect(start).toBeDisabled();
  await expect(page.getByText(application.executable,{exact:true}).filter({visible:true})).toBeVisible();
  await page.getByRole('checkbox',{name:/允许后台启动 示例文本编辑器/}).check();
  await start.click();
  await expect(page.getByRole('button',{name:'下载结果'})).toBeVisible();
  expect(launchRequests).toEqual([{version,launch_approved:true,application_digest:application.digest}]);
  await page.getByRole('button',{name:'返回工作台'}).click();
  await expect(more).toBeFocused();
});
