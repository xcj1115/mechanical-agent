'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

const mockKey = 'settings-ui-fake-token-1749';
const models = ['drawing-vision', 'feature-reasoner', 'review-checker'];
const catalog = [...models, models[0], 'bad space', mockKey];

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mechanical-settings-ui-'));
  const out = process.env.MECH_AGENT_SETTINGS_SCREENSHOTS || path.join(root, 'screenshots');
  await fs.mkdir(out, { recursive: true });
  const hits = [];
  const mock = http.createServer(async (req, res) => {
    try {
      hits.push({ method: req.method, path: req.url, auth: req.headers.authorization });
      res.setHeader('Content-Type', 'application/json');
      if (req.url === '/gateway/v1/models' && req.method === 'GET') {
        assert.equal(req.headers.authorization, `Bearer ${mockKey}`);
        return res.end(JSON.stringify({ data: catalog.map(id => ({ id })) }));
      }
      if (req.url === '/gateway/v1/chat/completions' && req.method === 'POST') {
        assert.equal(req.headers.authorization, `Bearer ${mockKey}`);
        const chunks = [];
        for await (const chunk of req) chunks.push(chunk);
        const data = JSON.parse(Buffer.concat(chunks));
        assert.ok(models.includes(data.model));
        return res.end(JSON.stringify({ choices: [{ message: { content: 'OK' } }] }));
      }
      res.writeHead(404); res.end();
    } catch (error) { res.writeHead(401); res.end(); }
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const endpoint = `http://127.0.0.1:${mock.address().port}/gateway/v1`;
  const env = { ...process.env, MECH_AGENT_DATA_DIR: path.join(root, 'app'),
    MECH_AGENT_PROFILE_DIR: path.join(root, 'settings'), PYTHONDONTWRITEBYTECODE: '1' };
  let app;
  try {
    app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), args: ['.'], env, timeout: 30000 });
    const w = await app.firstWindow();
    w.setDefaultTimeout(15000);
    const errors = [];
    w.on('pageerror', error => errors.push(error.message));
    const at = selector => w.locator(selector);
    const click = selector => at(selector).click();
    const text = (selector, value) => w.waitForFunction(([s, v]) => document.querySelector(s)?.textContent.includes(v), [selector, value]);
    const invoke = (name, arg) => w.evaluate(({ name, arg }) => window.desktop.invoke(name, arg), { name, arg });
    const reload = () => Promise.all([w.waitForEvent('domcontentloaded'), app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.reload())]);
    const size = (width, height) => app.evaluate(({ BrowserWindow }, [width, height]) => BrowserWindow.getAllWindows()[0].setSize(width, height), [width, height]);
    const theme = async colorScheme => {
      await app.evaluate(({ nativeTheme }, value) => { nativeTheme.themeSource = value; }, colorScheme);
      await w.emulateMedia({ colorScheme, reducedMotion: 'reduce' });
    };
    const shot = name => w.screenshot({ path: path.join(out, name + '.png'), animations: 'disabled' });
    const nav = key => click(`[data-settings-nav="${key}"]`);
    const provider = id => `[data-provider-row="${id}"]`;
    const action = (id, verb) => click(`${provider(id)} [data-provider-action="${verb}"]`);
    const options = () => at('#discovered-models option').evaluateAll(elements => elements.map(el => el.value));
    const catalogRows = () => at('[data-model-id]');
    const routeId = value => typeof value === 'string' ? value : value?.modelId;
    const fill = async (field, value) => {
      await at(`#profile-${field}`).fill(value);
    };
    const open = async () => { await click('#settings-open'); await nav('providers'); await at('#settings-title').waitFor(); };
    const save = async () => { await click('#save-profile'); await text('#providers-note', '供应商已保存'); };
    const add = async (id, name, url, model) => {
      await click('#new-profile');
      await fill('id', id); await fill('name', name); await fill('url', url);
      await catalogRows().first().fill(model);
    };
    await theme('light');
    await size(1200, 790);
    await at('#settings-open').waitFor();
    const old = await invoke('settings-save', { name: '旧版读图连接', base_url: endpoint, model: models[0], key: mockKey });
    await invoke('routes-save', { module: 'cad_to_sw', route: { interpret: old.selected, plan: old.selected, review: '' } });
    await reload();
    await verifySettingsShell(w, shot);
    await verifyCadVersionPicker(app, w);
    await open();
    const legacy = `legacy-${old.selected}`;
    await text(provider(legacy), '旧版读图连接');
    assert.equal(await at('#profile-form').isVisible(), false);
    assert.equal(await at('#sidebar').isVisible(), false);
    await action(legacy, 'edit');
    assert.equal(await at('#profile-key').inputValue(), '');
    assert.equal(await at('#profile-id').evaluate(el => el.readOnly), true);
    await fill('name', '设计资料接口');
    await save();
    let current = await invoke('settings-read');
    assert.equal(routeId(current.routes.cad_to_sw.plan), old.selected);
    assert.equal(current.providers.find(p => p.id === legacy).models[0].id, old.selected);

    await click('#new-profile');
    await click('[data-provider-kind="deepseek"]');
    assert.match(await at('#profile-url').inputValue(), /^https:\/\/api\.deepseek\.com/);
    await fill('id', 'deepseek-team');
    await catalogRows().first().fill('deepseek-chat');
    await save();
    assert.equal(hits.length, 0, 'Saving a provider must not send any request');

    await add('engineering-gateway', '公司研发网关', endpoint + '/chat/completions', '');
    await fill('key', mockKey);
    await click('#fetch-models');
    await text('#profile-note', '找到 3 个模型');
    assert.deepEqual(await options(), models);
    await at('#discovered-models').selectOption(models[0]); await click('#add-discovered');
    await at('#discovered-models').selectOption(models[1]); await click('#add-discovered');
    assert.equal(await catalogRows().count(), 2);
    await save();
    await text(provider('engineering-gateway'), '2 个模型');
    await action('engineering-gateway', 'test');
    await text(`${provider('engineering-gateway')} .provider-status`, '连接成功');
    assert.deepEqual(hits.slice(-2).map(row => [row.method, row.path]), [['GET', '/gateway/v1/models'], ['POST', '/gateway/v1/chat/completions']]);
    current = await invoke('settings-read');
    assert.doesNotMatch(JSON.stringify(current), /secret|settings-ui-fake-token/);
    const gateway = current.providers.find(p => p.id === 'engineering-gateway');
    assert.deepEqual(gateway.models.map(row => row.model), models.slice(0, 2));
    assert.equal(gateway.hasKey, true);
    const raw = await fs.readFile(path.join(env.MECH_AGENT_PROFILE_DIR, 'settings.json'), 'utf8');
    assert.doesNotMatch(raw, /settings-ui-fake-token/);

    await nav('routes');
    await click('[data-route="sw_to_cad"]');
    await text('.route-stage:has(#route-title-annotation) p', '孔位基准或分度圆');
    await text('.route-stage:has(#route-title-exchange) p', '非目标零件');
    await click('[data-route="cad_to_sw"]');
    await text('.route-stage:has(#route-title-intake_review) p', '图框、印章');
    await text('.route-stage:has(#route-title-classify_views) p', '仅见孔口');
    await at('#route-plan').selectOption(gateway.models.find(row => row.model === 'feature-reasoner').id);
    await click('#save-route'); await text('#route-note', '已保存');
    await nav('providers');
    await action('engineering-gateway', 'edit');
    assert.equal(await at('#profile-key').inputValue(), '');
    const before = hits.length;
    await fill('url', endpoint.replace('/gateway/', '/changed/'));
    await click('#fetch-models');
    await text('#profile-note', 'API 地址已更改');
    assert.equal(hits.length, before, 'Saved token must not be sent to another address');
    await pressEscapeInEditor(w);
    assert.equal(await at('#profile-form').isVisible(), false);

    await add('local-cad', '本地推理服务', 'http://127.0.0.1:11434/v1', 'cad-local-model');
    await save();
    await action(legacy, 'test'); await text(`${provider(legacy)} .provider-status`, '连接成功');
    await at('#settings-title').evaluate(el => el.focus({ preventScroll: true }));
    await shot('01-模型供应商列表');

    await size(1200, 860);
    await w.waitForFunction(() => innerHeight >= 815);
    await add('example-gateway', '工程图审阅网关', 'https://gateway.example/v1', 'drawing-vision');
    await click('#add-model'); await catalogRows().nth(1).fill('feature-reasoner');
    await w.evaluate(() => document.activeElement.blur());
    const editor = await at('#profile-form').evaluate(el => {
      const scroll = document.getElementById('settings-scroll');
      scroll.scrollTop += el.getBoundingClientRect().top - scroll.getBoundingClientRect().top - 12;
      return { root: document.scrollingElement.scrollTop, bottom: el.getBoundingClientRect().bottom, viewport: innerHeight };
    });
    assert.equal(editor.root, 0);
    assert.ok(editor.bottom <= editor.viewport + 1, JSON.stringify(editor));
    await shot('02-自定义模型API');
    await click('#cancel-profile');
    await size(1200, 790);
    await theme('dark');
    await at('#settings-scroll').evaluate(el => { el.scrollTop = 0; });
    await shot('03-深色模式');
    await size(760, 650);
    await w.waitForFunction(() => innerWidth < 815);
    await assertSettingsCoverage(w, await chromeBounds(w));
    assert.equal(await at('#settings-scroll').evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    await shot('04-窄窗口设置');
    await at('#settings-search').fill('DWG');
    await at('#settings-search').press('Enter');
    await at('#settings-templates-title').waitFor();
    await nav('routes');
    assert.equal(await at('#settings-scroll').evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    await click('#settings-back');
    await at('#panel-scrim').waitFor();
    assert.equal(await at('#work-page').isVisible(), true);
    assert.equal(await at('#sidebar').isVisible(), true);
    assert.equal(await at('#file-tabs [aria-selected="true"]').textContent(), '任务详情');
    assert.equal(await at('#file-tabs [aria-selected="true"]').evaluate(el => el === document.activeElement), true);
    await w.keyboard.press('Escape');
    await at('#panel-scrim').waitFor({ state: 'hidden' });
    assert.equal(await at('#content').evaluate(el => el.inert), false);

    await reload(); await open();
    await text(provider('engineering-gateway'), '2 个模型');
    await nav('routes'); await click('[data-route="cad_to_sw"]');
    assert.equal(await at('#route-plan').inputValue(), gateway.models[1].id);
    await nav('providers');
    await action('engineering-gateway', 'edit');
    await at('#catalog-rows').getByRole('button', { name: '移除模型 2' }).click();
    await text('#catalog-route-warning', '1 项');
    await save();
    current = await invoke('settings-read');
    assert.equal(routeId(current.routes.cad_to_sw.plan), undefined);
    assert.equal(routeId(current.routes.cad_to_sw.interpret), old.selected);
    assert.equal(current.providers.find(p => p.id === 'engineering-gateway').models[0].id, gateway.models[0].id);
    await action(legacy, 'delete'); await text('#delete-text', '1 项任务分工');
    await click('#delete-dialog [value="cancel"]');
    assert.equal(await at(provider(legacy)).isVisible(), true);
    await action(legacy, 'delete'); await click('#delete-dialog [value="delete"]');
    await text('#providers-note', '供应商已删除');
    current = await invoke('settings-read');
    assert.equal(routeId(current.routes.cad_to_sw.interpret), undefined);
    assert.equal(current.providers.some(p => p.id === legacy), false);
    assert.equal(current.providers.some(p => p.id === 'engineering-gateway'), true);
    assert.deepEqual(errors, []);
    console.log('PASS: Electron provider UI, discovery and explicit API probe, legacy routes, encrypted credentials, persistence, safe endpoint edits, targeted route cleanup, settings coverage and pane restoration in docked, expanded and narrow windows, and light/dark modes.');
  } finally {
    if (app) await app.close();
    mock.close();
    const relative = path.relative(await fs.realpath(os.tmpdir()), await fs.realpath(root));
    if (/^mechanical-settings-ui-[a-z0-9]+$/i.test(relative))
      await fs.rm(root, { recursive: true, force: true, maxRetries: 4, retryDelay: 120 });
  }
}

async function chromeBounds(w) {
  const selectors = ['.titlebar', '.activity-bar', '#sidebar-toggle', '.title-label', '#settings-open'];
  return Promise.all(selectors.map(selector => w.locator(selector).boundingBox()));
}

async function assertSettingsCoverage(w, before) {
  const actual = await chromeBounds(w);
  assert.deepEqual(actual, before, 'Settings must keep the title and activity bars in place');
  const [title, strip] = actual;
  const [page, shell, menu, content] = await Promise.all(['#settings-page', '#shell', '.settings-sidebar', '#settings-scroll']
    .map(selector => w.locator(selector).boundingBox()));
  assert.ok(title && strip && page && shell && menu && content, 'Settings and both persistent bars must be visible');
  assert.deepEqual(page, { x: strip.x + strip.width, y: title.y + title.height,
    width: shell.width - strip.width, height: shell.height });
  assert.equal(menu.x + menu.width, content.x, 'Settings navigation and content must share the workspace');
  assert.equal(menu.y, content.y);
  assert.ok(content.width > menu.width);
  const workspaceOnly = ['#sidebar', '.workspace-bar', '#rail', '#sidebar-divider', '#rail-divider', '#panel-scrim'];
  const paneVisibility = await Promise.all(workspaceOnly.map(selector => w.locator(selector).isVisible()));
  assert.deepEqual(paneVisibility, workspaceOnly.map(() => false));
  assert.equal(await w.locator('#settings-open').getAttribute('aria-current'), 'page');
  assert.equal(await w.locator('#sidebar-toggle').isDisabled(), true);
  assert.equal(await w.locator('#content').evaluate(el => el.inert), false);
}

async function verifySettingsShell(w, shot) {
  const at = selector => w.locator(selector);
  const click = selector => at(selector).click();
  const focused = () => w.evaluate(() => document.activeElement.id);
  const workspaceLayout = () => w.evaluate(() => {
    const sidebar = document.getElementById('sidebar');
    const rail = document.getElementById('rail');
    const tabs = Array.from(document.querySelectorAll('#file-tabs [role="tab"]'));
    return { sidebar: sidebar.getBoundingClientRect().width, rail: rail.getBoundingClientRect().width,
      expanded: document.getElementById('rail-expand').getAttribute('aria-pressed'),
      tabs: tabs.map(tab => tab.id), active: tabs.find(tab => tab.getAttribute('aria-selected') === 'true')?.id };
  });

  await at('#sidebar-divider').press('ArrowRight');
  await click('#rail-toggle');
  await at('#rail-divider').press('ArrowLeft');
  await click('#tab-add');
  const chrome = await chromeBounds(w);
  const docked = await workspaceLayout();
  assert.ok(docked.sidebar > 0 && docked.rail > 0);
  assert.equal(docked.tabs.length, 2);
  await shot('00-工作台分栏');
  await click('#settings-open');
  await assertSettingsCoverage(w, chrome);
  assert.equal(await focused(), 'settings-general-title');
  await click('#settings-back');
  assert.deepEqual(await workspaceLayout(), docked);
  assert.equal(await at('#sidebar-toggle').isEnabled(), true);
  assert.equal(await focused(), 'settings-open');

  await click('#rail-expand');
  const expanded = await workspaceLayout();
  assert.equal(expanded.expanded, 'true');
  await click('#settings-open');
  await assertSettingsCoverage(w, chrome);
  await w.keyboard.press('Escape');
  await click('#settings-back');
  assert.deepEqual(await workspaceLayout(), expanded);
  assert.equal(await focused(), expanded.active);
  await click('#rail-expand');

  await click('#settings-open');
  await click('#nav-back');
  assert.equal(await at('#work-page').isVisible(), true);
  assert.deepEqual(await workspaceLayout(), docked);
  await click('#nav-forward');
  await assertSettingsCoverage(w, chrome);
  await click('#workspace-home');
  assert.equal(await at('#work-page').isVisible(), true);
  assert.deepEqual(await workspaceLayout(), docked);
  await click('#settings-open');
  await click('#activity-search');
  assert.equal(await at('#history-page').isVisible(), true);
  assert.equal(await focused(), 'history-search');
  await click('#settings-open');
  await click('#settings-back');
  assert.equal(await at('#history-page').isVisible(), true);
  await click('#workspace-home');
  await click('#settings-open');
  await click('#cad-open');
  assert.equal(await at('#work-page').isVisible(), true);
  assert.equal(await at('#rail').isVisible(), true);
  assert.equal(await at('#file-tabs [aria-selected="true"]').textContent(), '任务详情');
}

async function pressEscapeInEditor(w) {
  await w.locator('#profile-name').focus();
  await w.keyboard.press('Escape');
}

async function verifyCadVersionPicker(app, w) {
  await app.evaluate(({ ipcMain }) => {
    ipcMain.removeHandler('mech:cad-status');
    ipcMain.removeHandler('mech:cad-launch');
    ipcMain.handle('mech:cad-status', () => ({
      SolidWorks: { state: 'idle', installations: [
        { id: 'a'.repeat(20), label: 'SolidWorks 2026' },
        { id: 'b'.repeat(20), label: 'SolidWorks 2022' }
      ] },
      AutoCAD: { state: 'connected', version: '25.1s', release: 2026, installations: [] }
    }));
    ipcMain.handle('mech:cad-launch', (_event, request) => {
      globalThis.capturedCadLaunch = request;
      return { message: '已选择测试版本' };
    });
  });
  await w.locator('#settings-open').click();
  await w.locator('[data-settings-nav="cad"]').click();
  const list = w.locator('#prefs-cad-list');
  const version = list.getByRole('combobox', { name: '选择 SolidWorks 版本' });
  await w.locator('#prefs-refresh').click();
  await version.waitFor();
  assert.deepEqual(await version.locator('option').allTextContents(), ['SolidWorks 2026', 'SolidWorks 2022']);
  await version.selectOption({ label: 'SolidWorks 2022' });
  await list.getByRole('button', { name: '打开', exact: true }).click();
  await w.getByText('已选择测试版本').waitFor();
  assert.deepEqual(await app.evaluate(() => globalThis.capturedCadLaunch),
    { name: 'SolidWorks', installationId: 'b'.repeat(20) });
  assert.equal(await list.getByText('AutoCAD 2026').count(), 1);
  await w.locator('#settings-back').click();
}

main().catch(error => { console.error(error); process.exitCode = 1; });
