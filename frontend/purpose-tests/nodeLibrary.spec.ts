import {expect,test,type Page} from '@playwright/test';
import {action} from '../tests/fileStudio';

async function open(page:Page) {
  await action(page,'添加节点').click();
  const dialog=page.getByRole('dialog',{name:'节点库'});
  await expect(dialog.getByRole('searchbox')).toBeFocused();
  return dialog;
}

test('按分类浏览和跨分类搜索不会改变节点库的位置',async({page})=>{
  await page.goto('/');
  const dialog=await open(page);
  const search=dialog.getByRole('searchbox');
  const bounds=await search.boundingBox();
  await expect(dialog.getByRole('button',{name:'添加导出结果',exact:true})).toBeVisible();
  await dialog.getByRole('button',{name:'表格与数据',exact:true}).click();
  await expect(dialog.getByRole('button',{name:'添加绘制图表'})).toBeVisible();
  await search.fill('导出');
  await expect(dialog.getByRole('button',{name:'添加导出 Excel 工作簿'})).toBeVisible();
  await expect(dialog.getByRole('button',{name:'添加导出 Word 文档'})).toBeVisible();
  expect(await search.boundingBox()).toEqual(bounds);
  await search.fill('无匹配操作xyz');
  await expect(dialog.getByText('没有找到相关操作')).toBeVisible();
  await dialog.getByRole('button',{name:'清空搜索'}).click();
  await expect(dialog.getByRole('heading',{name:'表格与数据'})).toBeVisible();
  await dialog.getByRole('button',{name:'关闭节点库'}).click();
  await open(page);
  await expect(dialog.getByRole('heading',{name:'常用节点'})).toBeVisible();
  await search.fill('导出 PDF');
  await search.press('ArrowDown');
  await expect(dialog.getByRole('button',{name:'添加导出 PDF 文档'})).toBeFocused();
  await page.keyboard.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.locator('.purpose-card-title')).toHaveText('导出结果');
});

test('窄屏仍可分类和按格式搜索，唯一结果可用回车添加',async({page})=>{
  await page.setViewportSize({width:390,height:780});
  await page.goto('/');
  const dialog=await open(page);
  await dialog.getByRole('button',{name:'网页操作',exact:true}).click();
  await expect(dialog.getByRole('button',{name:'添加浏览网页'})).toBeVisible();
  const search=dialog.getByRole('searchbox');
  await search.fill('导出 Excel 工作簿');
  expect(await dialog.evaluate(d=>d.scrollWidth-d.clientWidth)).toBe(0);
  await search.press('Enter');
  await expect(dialog).toBeHidden();
  await expect(page.locator('.purpose-card-title')).toHaveText('导出结果');
});
