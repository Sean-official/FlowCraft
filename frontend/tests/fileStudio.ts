import {expect} from '@playwright/test';
import type {APIRequestContext, Page} from '@playwright/test';
import {readFile} from 'node:fs/promises';
import {join} from 'node:path';

export const action=(page:Page,name:string)=>page.getByRole('button',{name,exact:true});
export const canvas=(page:Page)=>page.getByTestId('workflow-canvas');
export const title=(page:Page)=>page.locator('.workflow-title h1');
export const tree=(page:Page)=>page.getByRole('region',{name:'工作流文件',exact:true});
export const materials=(page:Page)=>page.getByRole('region',{name:'工作目录文件',exact:true});

export async function showTab(page:Page,name:'工作流配置'|'节点配置'|'运行') {
  const details=action(page,'流程详情');
  await expect(details).toBeVisible();
  if(await details.getAttribute('aria-expanded')==='false')await details.click();
  await page.getByRole('tab',{name,exact:true}).click();
}

export async function showFiles(page:Page) {
  const sidebar=action(page,'项目侧栏');
  if(await sidebar.getAttribute('aria-expanded')==='false')await sidebar.click();
  const all=action(page,'全部文件');
  await expect(all.or(materials(page))).toBeVisible();
  if(await all.isVisible())await all.click();
  await expect(materials(page)).toBeVisible();
}

export async function addFixed(page:Page,name:string,scope?:string) {
  await action(page,scope||'添加节点').click();
  const library=page.getByRole('dialog',{name:'节点库'});
  await library.getByRole('searchbox',{name:'搜索节点'}).fill(name);
  await library.getByRole('button',{name:`添加${name}`,exact:true}).click();
}

export async function expectSaved(page:Page) {
  await expect(page.getByTestId('file-sync')).toHaveAttribute('data-state','saved',{timeout:12000});
}

export async function savedFile(page:Page,request:APIRequestContext) {
  await expectSaved(page);
  const base=new URL(page.url()).pathname;
  const bootstrap=await (await request.get(`${base}api/bootstrap`)).json();
  const path=await title(page).getAttribute('title');
  expect(path).toMatch(/\.workflow\.json$/);
  return {path:path!, bootstrap, document:JSON.parse(await readFile(join(bootstrap.workspace,path!),'utf8'))};
}

export async function selectRun(page:Page,id:string,project=false) {
  await showTab(page,'运行');
  if(project)await page.getByLabel('运行范围').selectOption('project');
  await page.getByLabel('选择运行').selectOption(id);
}
