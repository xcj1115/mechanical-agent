'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

const contracts = [
  { summary: '已读取板件轮廓和孔位。', findings: [], questions: [] },
  { summary: '建议先拉伸板件，再一次切除四个通孔。', steps: [], questions: [] },
  { summary: '已按输入证据复核。', issues: [], questions: [] }
];

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mechanical-inference-test-'));
  const env = { ...process.env, MECH_AGENT_DATA_DIR: path.join(root, 'app'),
    MECH_AGENT_PROFILE_DIR: path.join(root, 'profile'), PYTHONDONTWRITEBYTECODE: '1' };
  const shots = process.env.MECH_AGENT_UI_SHOTS;
  if (shots) await fs.mkdir(shots, { recursive: true });
  const output = path.join(root, 'output');
  const source = path.join(root, '四孔板示例.dxf');
  await fs.copyFile(path.join(__dirname, "../../tests/fixtures/plate.dxf"), source);
  const calls = [];
  const errors = [];
  let stderr = '';
  const mock = http.createServer(async (req, res) => {
    try {
      const chunks = [];
      for await (const part of req) chunks.push(part);
      assert.equal(req.method, 'POST');
      assert.equal(req.url, '/v1/chat/completions');
      const payload = JSON.parse(Buffer.concat(chunks));
      const prompt = payload.messages[0].content;
      const evidence = JSON.parse(payload.messages[1].content);
      assert.ok(evidence.source.evidence.length > 0);
      const review = Object.hasOwn(evidence, 'candidate');
      calls.push({ model: payload.model, effort: payload.reasoning_effort, thinking: payload.thinking,
        previous: Object.keys(evidence.previous_stages), review });
      res.setHeader('Content-Type', 'application/json');
      let result;
      if (review) {
        const checks = JSON.parse(prompt.match(/检查顺序：(\[.*?\])。/)[1]);
        result = { return_to: null, checks: checks.map(() => ({ status: 'pass', detail: '核验模拟通过', evidence_ids: [] })) };
      } else {
        const role = contracts.findIndex((_, index) => prompt.includes(['"findings"', '"steps"', '"issues"'][index]));
        assert.notEqual(role, -1);
        result = { ...contracts[role] };
        if (prompt.includes('在正常 JSON 中返回 part_families 数组')) result.part_families = [];
        if (role === 2 && Object.keys(evidence.previous_stages).length === 5)
          result.acceptance = Object.fromEntries(['identity', 'definition', 'feature_tree', 'constraints', 'roundtrip', 'assembly']
            .map(id => [id, { status: 'requires_cad_check', detail: '待实际 CAD 回读', evidence_ids: [] }]));
      }
      res.end(JSON.stringify({ choices: [{ message: { content: JSON.stringify(result) }, finish_reason: 'stop' }] }));
    } catch (error) { errors.push(error.message); res.writeHead(400); res.end(); }
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const url = `http://127.0.0.1:${mock.address().port}/v1`;
  let app, w;
  const launch = async () => {
    const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
    app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), executablePath, args: executablePath ? [] : ['.'], env, timeout: 30_000 });
    app.process().stderr?.on('data', buffer => { stderr = (stderr + buffer.toString()).slice(-3000); });
    w = await app.firstWindow();
    w.setDefaultTimeout(15_000);
    w.on('pageerror', error => errors.push(error.message));
    await at('#sidebar #version').waitFor();
  };
  const at = selector => w.locator(selector);
  const click = selector => at(selector).click();
  const invoke = (name, arg) => w.evaluate(({ name, arg }) => window.desktop.invoke(name, arg), { name, arg });
  const size = (x, y) => app.evaluate(({ BrowserWindow }, [x, y]) => BrowserWindow.getAllWindows()[0].setSize(x, y), [x, y]);
  const text = (selector, value) => w.waitForFunction(([s, v]) => document.querySelector(s)?.textContent.includes(v), [selector, value]);
  const nav = key => click(`[data-settings-nav="${key}"]`);
  const shot = async name => { if (shots) await w.screenshot({ path: path.join(shots, `${name}.png`), animations: 'disabled' }); };
  const checkCards = async () => {
    const titles = await at('.start-card strong').allTextContents();
    assert.deepEqual(titles, ['模型出图', '图纸建模']);
    assert.deepEqual(await at('.roadmap-chip em').allTextContents(), ['规划中', '规划中']);
    assert.equal(await at('button.start-card').count(), 2);
    assert.deepEqual(await at('.start-card[aria-pressed="true"] strong').allTextContents(), [await at('#module-label').innerText()]);
    assert.equal(await at('#start-environment').isVisible(), true);
    const cards = await at('.start-card').evaluateAll(nodes => nodes.map(card => {
      const bounds = card.getBoundingClientRect();
      const text = card.querySelector('.start-card-copy');
      const style = getComputedStyle(text.querySelector('strong'));
      return { top: bounds.top, width: bounds.width, clipped: text.scrollWidth > text.clientWidth + 1
        || text.getBoundingClientRect().bottom > bounds.bottom, font: parseFloat(style.fontSize) };
    }));
    assert.ok(cards.every(card => !card.clipped && card.font >= 14));
  };
  const chooseFile = filename => app.evaluate(({ dialog }, filename) => {
    dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [filename] });
  }, filename);
  const openModels = async () => {
    if (await at('#inference-popover').isHidden()) await click('#inference-chip');
    await click('#inference-model-link');
  };
  const fitsModelMenu = () => w.evaluate(() => {
    const menu = document.querySelector('#inference-popover').getBoundingClientRect();
    const panel = document.querySelector('#work-page').getBoundingClientRect();
    return menu.left >= panel.left && menu.right <= panel.right && menu.top >= panel.top && menu.bottom <= panel.bottom;
  });
  const chooseModel = async label => {
    await openModels();
    await at('#inference-model-list').getByRole('button', { name: label }).click();
  };
  const chooseEffort = async level => {
    if (await at('#inference-popover').isHidden()) await click('#inference-chip');
    await click(`[data-effort="${level}"]`);
    await w.keyboard.press('Escape');
  };
  const submit = async () => {
    await click('#run-task');
    await w.waitForFunction(() => document.querySelector('#thread-status')?.dataset.state === 'complete', null, { timeout: 45_000 });
  };

  try {
    await launch();
    await size(1270, 800);
    await click('#inference-chip');
    await text('#effort-note', '本地执行不调用模型');
    await w.keyboard.press('Escape');
    assert.equal(await at('#inference-popover').isHidden(), true);
    await w.keyboard.press('Control+,');
    await at('#settings-general-title').waitFor();
    await click('[data-theme="light"]');
    await w.waitForFunction(() => getComputedStyle(document.documentElement).colorScheme === 'light');
    await at('#pref-steps').selectOption('compact');
    await shot('02-常规设置');
    await at('#settings-search').fill('默认输出');
    await at('#settings-search').press('Enter');
    await at('#settings-workspace-title').waitFor();
    await at('#pref-module').selectOption('cad_to_sw');
    await at('#pref-mode').selectOption('models');
    await chooseFile(output);
    await click('#pref-output');
    await text('#pref-output-value', output);
    await nav('providers');
    await click('#new-profile');
    for (const [key, value] of [['id', 'deepseek-fixture'], ['name', 'DeepSeek 演示'], ['url', url]])
      await at(`#profile-${key}`).fill(value);
    await at('[data-model-id]').fill('deepseek-cad-preview');
    await at('[data-model-reasoning]').selectOption('deepseek');
    await click('#save-profile');
    await text('#providers-note', '供应商已保存');
    const saved = await invoke('providers-save', { provider_id: 'cad-gateway', name: '工程模型网关',
      kind: 'custom', base_url: url, models: ['feature-planner', 'drawing-fast'], model_reasoning: { 'feature-planner': 'compatible' } });
    const profile = saved.providers.find(row => row.id === 'cad-gateway').models[0];
    await invoke('routes-save', { module: 'cad_to_sw', route: { plan: profile.id, interpret: '', review: '' } });
    await click('#settings-back');
    await app.close();
    app = undefined;

    await launch();
    await size(1270, 800);
    await text('#module-label', '图纸建模');
    await text('#mode-label', '模型协作');
    assert.equal(await at('#shell').getAttribute('data-steps'), 'compact');
    assert.equal(await at('#output-name').getAttribute('title'), output);
    await checkCards([5]);
    await shot('00-首页');
    const menu = at('#inference-chip');
    await menu.press('ArrowDown');
    await text('#inference-model-list', '工程模型网关');
    assert.equal(await w.evaluate(() => document.activeElement?.classList.contains('inference-option')), true);
    await w.keyboard.press('Escape');
    assert.equal(await menu.evaluate(el => document.activeElement === el), true);
    await openModels();
    await shot('01-选择模型');
    await at('#model-search').fill('PREVIEW');
    assert.equal(await at('#inference-model-list .inference-option').count(), 1);
    await at('#inference-model-list .inference-option').click();
    await text('#inference-model-label', 'deepseek-cad-preview');
    await chooseEffort('max');
    await text('#inference-effort-label', '最高');
    await click('#inference-chip');
    assert.equal(await at('#effort-title').textContent(), '最高');
    await shot('03-思考强度');
    await w.keyboard.press('Escape');
    await click('#settings-open');
    await nav('routes');
    await click('[data-route="sw_to_cad"]');
    assert.equal(await at('#route-stages > li').count(), 6);
    assert.equal(await at('#route-layout').inputValue(), '');
    await text('#route-layout', '使用当前模型');
    await text('#route-defaults-value', 'deepseek-cad-preview');
    await at('#route-effort-layout').selectOption('high');
    await click('[data-route="cad_to_sw"]');
    assert.equal(await at('#route-stages > li').count(), 6);
    assert.equal(await at('#route-classify_views').inputValue(), '');
    await at('#route-effort-plan').selectOption('medium');
    await click('#save-route');
    await text('#route-note', '已保存');
    await click('[data-route="sw_to_cad"]');
    assert.equal(await at('#route-effort-layout').inputValue(), 'high');
    await click('#save-route');
    await text('#route-note', '已保存');
    await shot('07-模型出图任务分工');
    await click('[data-route="cad_to_sw"]');
    assert.equal(await at('#route-effort-plan').inputValue(), 'medium');
    await shot('08-图纸建模任务分工');
    await click('#settings-back');
    await chooseFile(source);
    await click('[data-start-module="cad_to_sw"]');
    await text('#source-list', '四孔板示例.dxf');
    await text('#drop-label', '更换文件');
    await submit();
    const stages = ['intake_review', 'interpret', 'classify_views', 'plan', 'feature_checks', 'review'];
    assert.deepEqual(calls, stages.flatMap((stage, index) => [false, true].map(review => stage === 'plan'
      ? { model: 'feature-planner', effort: 'medium', thinking: undefined, previous: stages.slice(0, index), review }
      : { model: 'deepseek-cad-preview', effort: 'max', thinking: { type: 'enabled' }, previous: stages.slice(0, index), review })));
    const [task] = (await invoke('bootstrap')).history;
    assert.equal(task.results[0].stages.length, 6);
    assert.ok(task.results[0].stages.every(x => x.effort === (x.role === 'plan' ? 'medium' : 'max')));
    assert.equal(path.dirname(task.results[0].folder), output);
    const report = JSON.parse(await fs.readFile(path.join(task.results[0].folder, '任务结果.json'), 'utf8'));
    assert.equal(report.stages.plan.model, 'feature-planner');
    assert.equal(report.stages.plan.effort, 'medium');
    assert.equal(report.stages.review.effort, 'max');

    await click('#new-task');
    await openModels();
    await at('#model-search').fill('');
    await at('#inference-model-list').getByRole('button', { name: /^按阶段分工/ }).click();
    await w.keyboard.press('Escape');
    await click('#drop');
    // Only one stage has its own model, so the task cannot start without a composer model.
    await click('#run-task');
    await text('#task-error', '为每个环节指定模型');
    await invoke('routes-save', { module: 'cad_to_sw', route: Object.fromEntries(stages.map(id => [id, { modelId: profile.id, effort: '' }])) });
    await w.reload();
    await at('#sidebar #version').waitFor();
    await text('#inference-model-list', 'feature-planner');
    await chooseFile(source);
    await click('#drop');
    await text('#inference-model-label', '按阶段分工');
    await chooseEffort('medium');
    await submit();
    assert.deepEqual(calls.slice(12), stages.flatMap((_, index) => [false, true].map(review => ({
      model: 'feature-planner', effort: 'medium', thinking: undefined, previous: stages.slice(0, index), review }))));
    assert.equal(calls.length, 24);
    await click('#new-task');
    assert.equal(await at('#drop').evaluate(el => document.activeElement === el), true);
    await chooseModel('drawing-fast');
    await click('#inference-chip');
    assert.equal(await at('#inference-effort-list [data-effort]').count(), 1);
    await text('#effort-note', '可用档位取决于');
    await w.keyboard.press('Escape');
    await size(780, 650);
    await w.waitForFunction(() => innerWidth < 810);
    await checkCards([2, 1, 2]);
    if (shots) await at('#toast').waitFor({ state: 'hidden' });
    await shot('06-窄窗口首页');
    await openModels();
    assert.equal(await fitsModelMenu(), true);
    await shot('04-窄窗口模型菜单');
    await w.keyboard.press('Escape');
    await size(820, 670);
    await click('#start-environment');
    await at('#rail-divider').waitFor();
    await checkCards([2, 1, 2]);
    assert.equal(await at('#cad-list').isVisible(), true);
    await openModels();
    assert.equal(await fitsModelMenu(), true);
    await w.keyboard.press('Escape');
    await click('#settings-open');
    await nav('general');
    await click('[data-theme="dark"]');
    await w.waitForFunction(() => getComputedStyle(document.documentElement).colorScheme === 'dark');
    await shot('05-深色设置');
    await nav('routes');
    assert.equal(await at('#route-stages > li').count(), 6);
    assert.equal(await at('#settings-scroll').evaluate(el => el.scrollWidth <= el.clientWidth + 1), true);
    await at('#settings-scroll').evaluate(el => { el.scrollTop = 0; });
    await shot('09-窄窗口任务分工');
    await nav('cad');
    await text('#prefs-cad-list', 'SolidWorks');
    await nav('shortcuts');
    await text('#about-version', require('../package.json').version);
    assert.deepEqual(errors, []);
    console.log('PASS: workflow cards and model menu in wide, narrow and docked layouts, model requests, DXF evidence, settings persistence and themes.');
  } catch (error) {
    if (w) console.error('STATE:', await w.evaluate(() => [document.querySelector('#thread-status')?.innerText, document.querySelector('#task-error')?.innerText, document.querySelector('#toast')?.innerText, 'src=' + document.querySelector('#source-list')?.innerText, 'mode=' + document.querySelector('#mode-label')?.innerText, 'module=' + document.querySelector('#module-label')?.innerText, 'run=' + document.querySelector('#run-task')?.disabled + '/' + document.querySelector('#run-label')?.innerText, 'fields=' + document.querySelector('#job-fields')?.disabled, 'title=' + document.querySelector('#workspace-title')?.innerText].join(' | ')).catch(String), 'calls:', calls.length);
    if (stderr) console.error(stderr);
    throw error;
  } finally {
    if (app) await app.close().catch(() => {});
    await new Promise(resolve => mock.close(resolve));
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
