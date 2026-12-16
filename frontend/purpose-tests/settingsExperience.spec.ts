import {randomUUID} from 'node:crypto';
import {readFile,writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect,test} from '@playwright/test';
import {expectSaved,tree} from '../tests/fileStudio';

test('table settings save visual filters, sorting and row limits alongside existing advanced rules', async ({page,request}) => {
  const {workspace}=await (await request.get('/api/bootstrap')).json();
  const suffix=randomUUID().slice(0,8);
  const filename=`按金额筛选订单-${suffix}.workflow.json`;
  const source=`订单-${suffix}.csv`;
  const path=join(workspace,filename);
  await writeFile(join(workspace,source),'客户,状态,金额\n青禾书店,已付款,380\n北岸咖啡,待付款,480\n');
  const keepRule='"distinct_by" : [ "客户" ]';
  const keepCondition='{"column":"状态","op":"eq","value":"已付款"}';
  const workflow={schema_version:5,name:'筛选本月订单',nodes:[
    {id:'internal_reader',tool:'file.inspect',inputs:{path:source}},
    {id:'internal_transform',tool:'data.transform',inputs:{rules:`{ ${keepRule}, "where": [ ${keepCondition} ], "select": ["客户","金额"] }`}},
  ],bindings:[{source:{node:'internal_reader',output:'path'},target:{node:'internal_transform',input:'source'}}],order:[],deliverables:[]};
  await writeFile(path,JSON.stringify({filename,workflow,layout:{positions:{},viewport:null}}));
  const panel=page.getByRole('tabpanel',{name:'节点配置'});
  const card=page.getByTestId('task-internal_transform');
  const open=async()=>{
    await page.goto('/');
    await tree(page).getByRole('button',{name:filename,exact:true}).click();
    await card.getByRole('button',{name:'配置表格'}).click();
    await expect(panel).toBeVisible();
  };
  await open();
  await expect(panel.getByText('状态 等于 「已付款」',{exact:true})).toBeVisible();
  await expect(panel.getByRole('combobox',{name:'输入表格来自哪里'})).toHaveValue('internal_reader.path');
  await expect(panel.getByRole('combobox',{name:'输入表格来自哪里'}).locator('option:checked')).toHaveText('读取文件 · 文件内容');
  await expect(panel.getByRole('textbox',{name:'数据规则（JSON）'})).toBeHidden();

  await panel.getByRole('button',{name:'添加筛选条件'}).click();
  const filter=panel.getByRole('group',{name:'编辑筛选条件'});
  await filter.getByRole('combobox',{name:'筛选列'}).fill('金额');
  await filter.getByRole('combobox',{name:'比较方式'}).selectOption({label:'大于'});
  await filter.getByRole('combobox',{name:'比较值的类型'}).selectOption({label:'数字'});
  await filter.getByRole('textbox',{name:'比较值',exact:true}).fill('100');
  await filter.getByRole('checkbox',{name:'将整列转为数字'}).check();
  await filter.getByRole('button',{name:'应用筛选条件'}).click();
  await expect(panel.getByText('金额 大于 100',{exact:true})).toBeVisible();

  await panel.getByText('排序列',{exact:true}).click();
  await panel.getByRole('button',{name:'添加排序列'}).click();
  const sort=panel.getByRole('group',{name:'编辑排序列'});
  await sort.getByRole('combobox',{name:'排序列'}).fill('金额');
  await sort.getByRole('combobox',{name:'排序方向'}).selectOption({label:'降序'});
  await sort.getByRole('button',{name:'应用排序列'}).click();
  await panel.getByText('行数上限',{exact:true}).click();
  await panel.getByRole('textbox',{name:'最多保留多少行'}).fill('1');
  await panel.getByRole('button',{name:'应用行数上限'}).click();
  await expectSaved(page);
  const saved=JSON.parse(await readFile(path,'utf8')).workflow;
  const raw=saved.nodes[1].inputs.rules;
  expect(raw).toContain(keepRule);
  expect(raw).toContain(keepCondition);
  expect(JSON.parse(raw)).toEqual({
    distinct_by:['客户'], where:[{column:'状态',op:'eq',value:'已付款'},{column:'金额',op:'gt',value:100}],
    select:['客户','金额'], types:{金额:'number'}, sort:[{column:'金额',direction:'desc'}], limit:1,
  });
  expect(saved.bindings).toEqual(workflow.bindings);
  const facts=card.getByLabel('节点要点');
  await expect(facts).toContainText('按客户保留首条');
  await expect(facts).toContainText('状态 等于 「已付款」，金额 > 100');
  await expect(facts).toHaveAttribute('title',/金额 大于 100/);
  await expect(facts).toHaveAttribute('title',/金额 降序 · 取前 1 行/);

  await open();
  await expect(panel.getByText('金额 大于 100',{exact:true})).toBeVisible();
  await expect(panel.getByText('金额 · 降序',{exact:true})).toBeVisible();
  await expect(panel.getByRole('textbox',{name:'最多保留多少行'})).toHaveValue('1');
  await expect(panel).not.toContainText(/internal_reader|internal_transform/);
  await panel.getByText('高级 JSON 设置',{exact:true}).click();
  await expect(panel.getByRole('textbox',{name:'数据规则（JSON）'})).toHaveValue(raw);
});
