import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect,test} from '@playwright/test';
import {action,expectSaved} from '../tests/fileStudio';

for (const save of [false,true]) {
  test(save?'明确要求另存的中间表可以继续供导出使用，也保留在交付清单中':'先核对数据再导出，停点可预览中间记录，完成后只交付 CSV',async({page,request},testInfo)=>{
    const {workspace,session_token}=await (await request.get('/api/bootstrap')).json();
    const headers={'X-FlowCraft-Session':session_token,'X-FlowCraft-Local':'1'};
    const table={columns:['课程','学分'],records:[{课程:'数据结构',学分:3},{课程:'操作系统',学分:4}]};
    await writeFile(join(workspace,'学期目录.json'),JSON.stringify({本期:table,上期:{records:[]}}));
    const suffix=save?'单独保存为本期记录.json，再导出保留明细课表.csv':'先让我核对提取结果，再导出核对后课表.csv';
    const expected=save?['本期记录.json','保留明细课表.csv']:['核对后课表.csv'];
    await page.goto('/');
    await page.getByRole('textbox',{name:'任务描述'}).fill('提取学期目录.json 的本期记录，'+suffix);
    await action(page,'生成初稿').click();
    await action(page,'采用建议').click();
    await expectSaved(page);
    await expect(page.locator('.purpose-card-title')).toHaveText(['查找文件','提取信息','导出结果']);
    await action(page,'查看计划').click();
    const dialog=page.getByRole('dialog',{name:'确认执行计划'});
    const stop=dialog.getByRole('checkbox',{name:'执行此步前暂停 · 导出结果'});
    await expect(stop).toBeChecked({checked:!save});
    await expect(dialog).not.toContainText('本期记录（供核对）');
    const admitted=page.waitForResponse(r=>r.request().method()==='POST'&&r.url().endsWith('/api/runs'));
    await dialog.getByRole('button',{name:'按计划执行'}).click();
    const {run_id}=await (await admitted).json();
    const status=page.locator('.studio-run-strip .run-status');
    if(!save){
      await expect(status).toHaveText('已暂停',{timeout:20000});
      await expect(readFile(join(workspace,expected[0]))).rejects.toHaveProperty('code','ENOENT');
      const partial=page.getByRole('region',{name:'本次已有结果'});
      const extracted=partial.locator('.run-output-item').filter({hasText:'提取信息'});
      await expect(extracted.getByText('预览数据',{exact:true})).toBeVisible();
      await extracted.getByText('预览数据',{exact:true}).click();
      await expect(extracted.getByRole('cell',{name:'数据结构'})).toBeVisible();
      await expect(extracted.getByRole('cell',{name:'4',exact:true})).toBeVisible();
      await expect(extracted.getByText('共 2 行')).toBeVisible();
      await page.screenshot({path:testInfo.outputPath('review.png')});
      await extracted.getByText('查看原始数据',{exact:true}).click();
      await expect(extracted.locator('pre')).toContainText('数据结构');
      await action(page,'继续运行').click();
    }
    await expect(status).toHaveText('已完成',{timeout:20000});
    const delivery=page.getByRole('region',{name:'交付成果'});
    await expect(delivery.getByRole('status')).toContainText('已保存 '+expected.length+' 项成果');
    const snapshot=await (await request.get('/api/deliveries/runs/'+run_id,{headers})).json();
    expect(snapshot.items.map((x:{name:string})=>x.name)).toEqual(expected);
    for(const name of expected)await expect(delivery.getByRole('heading',{name,exact:true})).toBeVisible();
    const details=page.getByRole('region',{name:'本次运行的成果'});
    await details.getByText('查看步骤结果',{exact:true}).click();
    await expect(details.getByText('已列入交付的文件')).toBeVisible();
    await expect(details.getByText('过程文件（'+(save?1:2)+'）')).toBeVisible();
    if(save){
      await expect(details.getByRole('heading',{name:'本期记录.json'})).toBeVisible();
      expect(JSON.parse(await readFile(join(workspace,'本期记录.json'),'utf8'))).toEqual(table);
    }else{
      await details.getByText('过程文件（2）').click();
      await expect(details.getByRole('heading',{name:'提取信息'})).toBeVisible();
    }
    await page.screenshot({path:testInfo.outputPath('delivery.png')});
  });
}
