import {readFile, writeFile} from 'node:fs/promises';
import {join} from 'node:path';
import {expect, test, type Locator, type Page} from '@playwright/test';
import {expectSaved, tree} from '../tests/fileStudio';

const editor = {id: 'a'.repeat(64), name: '示例编辑器'};
const viewer = {id: 'b'.repeat(64), name: '示例查看器'};
const original = {path: '测试/记录.txt', sha256: 'c'.repeat(64)};
const missing = '测试/旧记录.txt';
const digest = 'd'.repeat(64);
const capability = {id: 'app_' + 'a'.repeat(32), name: editor.name, format: 'txt', input_format: 'txt',
  output_kind: 'text', terminal_only: false, visual: true};
const authorization = {id: capability.id, name: editor.name, inputs: [missing, original.path], format: 'txt', status: 'verified'};
const emptySnapshot = {computer: [], managed: []};
const ready = {state: 'ready', name: editor.name, executable: 'C:\\Example\\Editor.exe', application_digest: digest,
  model_configured: false, sources: []};

async function openFromLibrary(page: Page) {
  await page.goto('/');
  await page.getByRole('button', {name: '添加节点', exact: true}).click();
  const library = page.getByRole('dialog', {name: '节点库'});
  await library.getByRole('searchbox', {name: '搜索节点'}).fill('电脑操作');
  await library.getByRole('button', {name: '选择应用', exact: true}).click();
  return page.getByRole('dialog', {name: '选择桌面应用'});
}

async function chooseMaterial(picker: Locator, index: number, path: string) {
  const field = picker.getByRole('textbox', {name: `任务材料 ${index}`, exact: true});
  await field.fill(path);
  await field.press('Enter');
}

test('核对界面状态只需选择条目和预期状态，修改时需重新确认', async ({page}) => {
  const requests: unknown[] = [];
  const condition = {label: '月报.txt', state: 'selected',role:'listitem',select_if_needed:true};
  const terminal = {...capability, output_kind: 'json', format: 'json', terminal_only: true};
  await page.route('**/api/system-apps', route => route.fulfill({json: {apps: [editor]}}));
  await page.route('**/api/desktop/environments/check', route => route.fulfill({json: ready}));
  await page.route('**/api/workspace/file-reference?*', route => route.fulfill({json: original}));
  await page.route('**/api/desktop/environments', async route => {
    if (route.request().method() === 'POST') requests.push(route.request().postDataJSON());
    await route.fulfill({json: requests.length ? {computer: [terminal], selected: terminal.id, sources: [original],
      managed: [{...authorization, format:'json', interface_check: condition, inputs:[original.path]}]} : emptySnapshot});
  });
  const picker = await openFromLibrary(page);
  await picker.getByRole('combobox', {name:'本机应用',exact:true}).selectOption(editor.id);
  await chooseMaterial(picker, 1, original.path);
  await picker.getByRole('combobox',{name:'完成条件',exact:true}).selectOption('interface');
  await expect(picker.getByRole('combobox',{name:'结果文件格式'})).toHaveCount(0);
  const consent = picker.getByRole('checkbox',{name:/允许将/});
  const field = picker.getByLabel('控件或条目名称');
  await expect(consent).toBeDisabled();
  await field.fill('草稿');
  await consent.check();
  await field.fill(' 月报.txt ');
  await expect(consent).not.toBeChecked();
  await consent.check();
  await picker.getByRole('combobox',{name:'控件类型'}).selectOption('listitem');
  const allow = picker.getByRole('checkbox',{name:/允许自动选中/});
  await expect(allow).not.toBeChecked();
  await allow.check();
  await field.fill('月报.txt');
  await expect(allow).not.toBeChecked();
  await consent.check();
  await allow.check();
  await expect(consent).not.toBeChecked();
  await consent.check();
  await picker.getByRole('button', {name:'保存应用授权'}).click();
  await expect(picker).toBeHidden();
  expect(requests).toEqual([{application: {id:editor.id},application_digest:digest,sources:[original],
    allow_synthetic_frames:true,output_format:'json',interface_check:condition}]);
  await expect(page.getByText(/按授权时指定的界面状态核验/)).toBeVisible();
  await expect(page.getByRole('combobox',{name:'要操作的应用'})).toContainText('列表项「月报.txt」已选中 · 允许自动选中');
});

test('only the selected application can supply the local check result', async ({page}) => {
  const probes: unknown[] = [];
  let releaseEditor = () => {};
  let finishEditor = () => {};
  const delayed = new Promise<void>(resolve => {releaseEditor = resolve;});
  const editorSettled = new Promise<void>(resolve => {finishEditor = resolve;});
  await page.route('**/api/system-apps', route => route.fulfill({json: {apps: [editor, viewer]}}));
  await page.route('**/api/desktop/environments', route => route.fulfill({json: emptySnapshot}));
  await page.route('**/api/desktop/environments/check', async route => {
    const body = route.request().postDataJSON();
    probes.push(body);
    if (body.application.id === editor.id) {
      await delayed;
      // The browser can cancel the intercepted request before it receives this response.
      await route.fulfill({json: ready}).catch(() => {});
      finishEditor();
    } else {
      await route.fulfill({json: {state: 'in_use', name: viewer.name, executable: 'C:\\Example\\Viewer.exe',
        model_configured: true, sources: []}});
    }
  });
  const picker = await openFromLibrary(page);
  const apps = picker.getByRole('combobox', {name: '本机应用', exact: true});
  await apps.selectOption(editor.id);
  await expect.poll(() => probes.length).toBe(1);
  await expect(picker.getByText('正在检查应用…')).toBeVisible();
  await apps.selectOption(viewer.id);
  await expect(picker.getByText(/应用正在运行/)).toBeVisible();
  releaseEditor();
  await editorSettled;
  await expect(picker.getByText('C:\\Example\\Viewer.exe', {exact: true})).toBeVisible();
  await expect(picker.getByText(ready.executable, {exact: true})).toBeHidden();
  await expect(picker.getByRole('checkbox')).toHaveCount(0);
  await expect(picker.getByRole('button', {name: '保存应用授权'})).toBeDisabled();
  expect(probes).toEqual([{application: {id: editor.id}}, {application: {id: viewer.id}}]);
});

test('registration submits the checked identity and requires fresh consent after a conflict', async ({page}) => {
  const requests: unknown[] = [];
  const refreshedDigest = 'e'.repeat(64);
  let timesChecked = 0;
  await page.route('**/api/system-apps', route => route.fulfill({json: {apps: [editor]}}));
  await page.route('**/api/desktop/environments', async route => {
    if (route.request().method() === 'GET') {
      await route.fulfill({json: emptySnapshot});
      return;
    }
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) {
      await route.fulfill({status: 409, json: {failure: {
        code: 'Conflict', title: '应用启动文件已变化', message: '应用启动文件已变化，请重新检查并确认授权。',
        next_step: '点击重新检查应用。',
      }}});
      return;
    }
    await route.fulfill({status: 201, json: {computer: [capability], managed: [authorization],
      selected: capability.id, sources: [original]}});
  });
  await page.route('**/api/desktop/environments/check', route => route.fulfill({
    json: {...ready, application_digest: ++timesChecked === 1 ? digest : refreshedDigest},
  }));
  await page.route('**/api/workspace/file-reference?*', route => route.fulfill({json: {
    path: new URL(route.request().url()).searchParams.get('path'), sha256: original.sha256,
  }}));

  const picker = await openFromLibrary(page);
  await picker.getByRole('combobox', {name: '本机应用', exact: true}).selectOption(editor.id);
  await expect(picker.getByText(/执行模型尚未配置.*DeepSeek/)).toBeVisible();
  await expect(picker.getByText(ready.executable, {exact: true})).toBeVisible();
  await expect(picker).not.toContainText(digest);
  const consent = picker.getByRole('checkbox', {name: /允许将 示例编辑器 的控件信息和必要的任务截图发送给执行模型/});
  const save = picker.getByRole('button', {name: '保存应用授权'});
  await expect(consent).toBeDisabled();
  await chooseMaterial(picker, 1, original.path);
  await picker.getByRole('combobox', {name: '结果文件格式'}).selectOption('txt');
  await expect(consent).toBeEnabled();
  await consent.check();

  await picker.getByRole('button', {name: '添加同格式材料'}).click();
  await chooseMaterial(picker, 2, '测试/记录.TXT');
  await expect(picker.getByText(/这份文件已选择/)).toBeVisible();
  await expect(save).toBeDisabled();
  await chooseMaterial(picker, 2, '测试/表格.csv');
  await expect(picker.getByText(/文件格式不一致/)).toBeVisible();
  await expect(save).toBeDisabled();
  await picker.getByRole('button', {name: '移除任务材料 2'}).click();
  await expect(consent).not.toBeChecked();

  await consent.check();
  await save.click();
  await expect(picker.getByRole('alert')).toContainText('应用启动文件已变化');
  await expect(save).toBeDisabled();
  await picker.getByRole('button', {name: '重新检查应用'}).click();
  await expect(consent).toBeEnabled();
  await expect(consent).not.toBeChecked();
  await expect(save).toBeDisabled();
  await consent.check();
  await save.click();
  await expect(picker).toBeHidden();
  await expect(page.getByRole('dialog',{name:'节点库'})).toBeHidden();
  await expect(page.getByRole('combobox',{name:'要操作的应用'})).toHaveValue(capability.id);
  await expect(page.getByRole('tabpanel',{name:'节点配置'}).getByRole('textbox',{name:'输入文件'})).toHaveValue(original.path);
  const payload = {application: {id: editor.id}, sources: [original], output_format: 'txt', allow_synthetic_frames: true};
  expect(requests).toEqual([
    {...payload, application_digest: digest},
    {...payload, application_digest: refreshedDigest},
  ]);
});

test('a saved authorization checks each file and binds a verified selection when the app list fails', async ({page, request}) => {
  const {workspace} = await (await request.get('/api/bootstrap')).json();
  const filename = '复用已授权本机应用.workflow.json';
  const path = join(workspace, filename);
  const node = {id: 'edit_record', kind: 'computer', capability: '', task: '', inputs: {}, output: {kind: 'file'}};
  const workflow = {schema_version: 5, name: '复用已授权本机应用', nodes: [node], bindings: [], order: [], deliverables: []};
  await writeFile(path, JSON.stringify({filename, workflow, layout: {positions: {}, viewport: null}}));

  const checks: unknown[] = [];
  const writes: unknown[] = [];
  await page.route('**/api/system-apps', route => route.fulfill({status: 503, json: {
    failure: {code: 'LOCAL_DISCOVERY_FAILED', title: '无法读取本机应用', message: '无法读取开始菜单。',
      next_step: '请稍后重新读取应用。'},
  }}));
  await page.route('**/api/desktop/environments', async route => {
    if (route.request().method() !== 'GET') writes.push(route.request().postDataJSON());
    await route.fulfill({json: {computer: [capability], managed: [authorization]}});
  });
  await page.route('**/api/desktop/environments/check', async route => {
    checks.push(route.request().postDataJSON());
    const lost = checks.length === 2;
    await route.fulfill({json: {...ready, sources: [
      {path: missing, state: 'unavailable'},
      lost ? {path: original.path, state: 'unavailable'} : {path: original.path, state: 'ready', source: original},
    ]}});
  });

  await page.goto('/');
  await tree(page).getByRole('button', {name: filename, exact: true}).click();
  await page.getByTestId('task-edit_record').locator('.purpose-card-title').click();
  const panel = page.getByRole('tabpanel', {name: '节点配置'});
  await panel.getByRole('button', {name: '选择应用', exact: true}).click();
  const picker = page.getByRole('dialog', {name: '选择桌面应用'});
  await expect(picker.getByText('无法读取本机应用')).toBeVisible();
  await picker.getByText('管理已授权的应用', {exact: true}).click();
  const check = picker.getByRole('button', {name: '检查授权文件'});
  const use = picker.getByRole('button', {name: `使用已授权文件 ${original.path}`});
  await check.click();
  await expect(picker.getByText('文件已核对', {exact: true})).toBeVisible();
  await expect(picker.getByText(/文件已变化或无法读取/)).toHaveCount(1);
  await expect(picker.getByRole('button', {name: `使用已授权文件 ${missing}`})).toHaveCount(0);
  await use.click();
  await expect(picker.getByText(/文件已变化或无法读取/)).toHaveCount(2);
  await expect(use).toHaveCount(0);
  await check.click();
  await use.click();
  await expect(picker).toBeHidden();
  await expect(panel.getByRole('combobox', {name: '要操作的应用'})).toHaveValue(capability.id);
  await expectSaved(page);
  const updated = JSON.parse(await readFile(path, 'utf8')).workflow;
  expect(updated.nodes[0]).toMatchObject({capability: capability.id, inputs: {source: original}});
  expect(checks).toEqual(Array.from({length: 4}, () => ({environment_id: capability.id})));
  expect(writes).toEqual([]);
});

test('同一应用的不同授权显示各自的材料，选择时不展示内部编号',async({page})=>{
  const other={...capability,id:'app_'+'f'.repeat(32)};
  const managed=[{...authorization,inputs:['周一/记录.txt']},{...authorization,id:other.id,inputs:['周二/记录.txt']}];
  await page.route('**/api/bootstrap',async route=>{
    const response=await route.fetch();
    const data=await response.json();
    data.purpose_operations.computer=[capability,other];
    await route.fulfill({response,json:data});
  });
  await page.route('**/api/desktop/environments',route=>route.fulfill({json:{computer:[capability,other],managed}}));
  await page.goto('/');
  await page.getByRole('button',{name:'添加节点',exact:true}).click();
  const library=page.getByRole('dialog',{name:'节点库'});
  await expect(library.getByRole('button',{name:/示例编辑器.*周一/})).toBeVisible();
  await library.getByRole('button',{name:/示例编辑器.*周二/}).click();
  const picker=page.getByRole('combobox',{name:'要操作的应用'});
  await expect(picker).toHaveValue(other.id);
  await expect(picker).toContainText('周二/记录.txt');
  await expect(picker).not.toContainText('app_');
});
