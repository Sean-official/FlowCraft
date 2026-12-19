import {expect,test} from '@playwright/test';
import {randomUUID} from 'node:crypto';
import {mkdir,readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {tree} from '../tests/fileStudio';

for(const scenario of ['chart','page'] as const){
  const chart=scenario==='chart';
  test(chart?'饼图无法展示负数，确认后只改变图形':'翻页失败后从原网页的直接页码续采',async({page,request})=>{
    test.setTimeout(90_000);
    const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
    const headers={'X-FlowCraft-Session':session_token,'X-FlowCraft-Local':'1'};
    const key=randomUUID().slice(0,8);
    const name=chart?'各门店净收益':'本学期活动';
    const filename=name+'-'+key+'.workflow.json';
    const source='门店明细-'+key+'.csv',target=name+'-'+key+(chart?'.png':'.csv');
    if(chart)await writeFile(join(workspace,source),'门店,净收益\n西区,-16\n北区,58\n南区,35\n');
    const workflow={schema_version:5,name,nodes:chart?[
      {id:'find',tool:'file.find',name:'读取门店明细',inputs:{directory:'',pattern:source}},
      {id:'result',tool:'data.chart',name:'对比各门店净收益',inputs:{
        title:'各门店净收益',chart_type:'pie',label_column:'门店',value_column:'净收益',target}},
    ]:[
      {id:'result',tool:'browser.collect',name:'采集活动名称',inputs:{target,url:'https://example.org/activities?term=fall',
        task:'采集本学期所有活动名称',coverage:'exhausted',max_records:'10',columns:'name',key_column:'name'}},
    ],bindings:chart?[{source:{node:'find',output:'path'},target:{node:'result',input:'source'}}]:[],
      deliverables:[{name,source:{node:'result',output:'path'}}]};
    const original=JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}});
    await writeFile(join(workspace,filename),original);
    await page.goto('/');
    await tree(page).getByRole('button',{name:filename,exact:true}).click();
    const started=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/runs'));
    await page.getByRole('button',{name:'执行',exact:true}).click();
    if(!chart){
      const dialog=page.getByRole('dialog');
      await dialog.getByRole('checkbox',{name:/允许本次运行从以下隔离测试地址/}).check();
      const collect=dialog.getByRole('checkbox',{name:/允许采集隔离测试网页/});
      if(await collect.count())await collect.check();
      await dialog.getByRole('button',{name:'授权并执行'}).click();
    }
    const {run_id}=await (await started).json();
    const folder=join('..','.runtime','alternative-repair-browser',run_id);
    await mkdir(folder,{recursive:true});
    const panel=page.getByRole('region',{name:'运行计划需要你的决定'});
    await expect(panel).toContainText(chart?'饼图 → 条形图':'1 / 2',{timeout:35000});
    await expect(panel).not.toContainText('use_observed_page');
    await expect(panel.getByRole('button',{name:chart?'保留原计划并停止':'停止采集'})).toBeVisible();
    await expect(readFile(join(workspace,target))).rejects.toHaveProperty('code','ENOENT');
    await page.goto('/?run='+run_id);
    await expect(page.getByRole('button',{name:chart?'需人工核对 · 确认图表类型':'需人工核对 · 确认翻页方式'})).toBeVisible();
    await page.screenshot({path:join(folder,'review.png')});
    await panel.getByRole('button',{name:chart?'改用条形图并继续':'从第 2 页继续'}).click();
    const timeline=page.getByRole('region',{name:'步骤进度'});
    await expect(timeline).toContainText('已核对 1/1',{timeout:35000});
    const done=await (await request.get('/api/runs/'+run_id,{headers})).json();
    expect(done.status).toBe('SUCCEEDED');
    expect(done.plan_revisions[0].method).toBe(chart?'chart.bar':'browser.pagination');
    expect(await readFile(join(workspace,filename),'utf8')).toBe(original);
    await page.reload();
    await expect(timeline).toContainText(chart?'改绘条形图':'从第 2 页继续');
    if(chart){
      expect(done.runtime.model_calls).toBe(0);
      await expect(page.getByTestId('task-result')).toContainText('条形图');
      await page.getByRole('button',{name:'修订 1 · 查看原计划'}).click();
      await expect(page.getByTestId('task-result')).toContainText('饼图');
      await page.getByRole('button',{name:'查看执行计划'}).click();
      await expect(page.getByTestId('task-result')).toContainText('条形图');
    }else{
      const rows=(await readFile(join(workspace,target),'utf8')).trim().split(/\r?\n/);
      expect(rows).toEqual(['name','Library Day','Club Day']);
    }
    await page.screenshot({path:join(folder,'completed.png')});
  });
}
