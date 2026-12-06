'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

const contracts = {
  findings: { summary: '确认图纸中存在四个孔。', findings: [], questions: [] },
  steps: { summary: '先拉伸基体，再切除通孔。', steps: [], questions: [] },
  issues: { summary: '方案已复核。', issues: [], questions: [] }
};
const firstQuestion = '四孔板适合怎么建模？';
const followUp = '四个通孔能用同一个草图吗？';
const afterRestart = '继续解释一下完全约束。';
const oversizedHistory = '这次请给长回复。';
const afterLongReply = '简短回答即可。';

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-workspace-test-'));
  const appData = path.join(root, 'application');
  const project = path.join(root, '机械臂');
  const longProject = path.join(root, '自动化零件图纸与装配模型验证目录');
  const output = path.join(root, 'output');
  const source = path.join(project, '四孔板示例.dxf');
  const dataFile = path.join(appData, 'jobs.json');
  const env = { ...process.env, MECH_AGENT_DATA_DIR: appData,
    MECH_AGENT_PROFILE_DIR: path.join(root, 'profile'), PYTHONDONTWRITEBYTECODE: '1' };
  const shots = process.env.MECH_AGENT_WORKSPACE_SHOTS;
  await Promise.all([appData, project, longProject, output, ...(shots ? [shots] : [])]
    .map(folder => fs.mkdir(folder, { recursive: true })));
  await fs.copyFile(path.join(__dirname, "../../tests/fixtures/plate.dxf"), source);
  await fs.writeFile(dataFile, JSON.stringify({ output, jobs: [{ id: 'legacy-job', created: new Date().toISOString(),
    title: '旧任务.dxf', status: 'complete', mode: 'local', module: 'cad_to_sw', label: '图纸建模', sources: [], results: [] }] }));

  const errors = [], chatCalls = [];
  const cadGate = Promise.withResolvers();
  let retryCount = 0;
  const mock = http.createServer(async (req, res) => {
    try {
      assert.equal(req.method, 'POST');
      assert.equal(req.url, '/v1/chat/completions');
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const body = JSON.parse(Buffer.concat(chunks));
      let reply;
      if (body.model === 'cad-stage-fixture') {
        const instructions = body.messages[0].content;
        const evidence = JSON.parse(body.messages[1].content);
        assert.ok(evidence.source.evidence.length);
        await cadGate.promise;
        if (Object.hasOwn(evidence, 'candidate')) {
          const checks = JSON.parse(instructions.match(/检查顺序：(\[.*?\])。/)[1]);
          reply = JSON.stringify({ return_to: null, checks: checks.map(() => ({
            status: 'pass', detail: '核验模拟通过', evidence_ids: [] })) });
        } else {
          const role = Object.keys(contracts).find(key => instructions.includes(`"${key}"`));
          assert.ok(role);
          const result = { ...contracts[role] };
          if (instructions.includes('在正常 JSON 中返回 part_families 数组')) result.part_families = [];
          if (role === 'issues' && Object.keys(evidence.previous_stages).length === 5)
            result.acceptance = Object.fromEntries(['identity', 'definition', 'feature_tree', 'constraints', 'roundtrip', 'assembly']
              .map(id => [id, { status: 'requires_cad_check', detail: '待实际 CAD 回读', evidence_ids: [] }]));
          reply = JSON.stringify(result);
        }
      } else {
        assert.equal(body.model, 'deepseek-chat-fixture');
        assert.equal(body.reasoning_effort, 'high');
        assert.deepEqual(body.thinking, { type: 'enabled' });
        assert.equal(body.messages[0].role, 'system');
        assert.ok(body.messages[0].content.includes('Mechanical Agent'));
        const turns = body.messages.slice(1);
        assert.ok(turns.every((message, i) => message.role === (i % 2 ? 'assistant' : 'user')
          && Object.keys(message).length === 2 && typeof message.content === 'string'));
        const prompt = turns.at(-1).content;
        chatCalls.push({ prompt, context: turns.slice(0, -1) });
        if (prompt === afterRestart && !retryCount++) { res.writeHead(429); return res.end(); }
        if (prompt === firstQuestion) reply = '先拉伸基体，再切除四个通孔。';
        else if (prompt === followUp) reply = '可以。把四个圆放在同一个完全约束的草图中，再做一次贯穿切除。';
        else if (prompt === oversizedHistory) reply = '长'.repeat(26_000);
        else reply = '锁定圆心位置与直径，让草图没有剩余自由度。';
      }
      res.setHeader('Content-Type', 'application/json');
      res.end(JSON.stringify({ choices: [{ message: { content: reply }, finish_reason: 'stop' }] }));
    } catch (error) { errors.push(error.message); res.writeHead(400).end(); }
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');

  let app, window;
  const at = selector => window.locator(selector);
  const click = selector => at(selector).click();
  const text = (selector, value) => window.waitForFunction(([sel, expected]) =>
    [...document.querySelectorAll(sel)].some(el => el.textContent.includes(expected) && el.getClientRects().length), [selector, value]);
  const invoke = (name, value) => window.evaluate(([name, value]) => window.desktop.invoke(name, value), [name, value]);
  const history = async () => JSON.parse(await fs.readFile(dataFile, 'utf8'));
  const open = async () => {
    const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
    app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), env, executablePath, args: executablePath ? [] : ['.'], timeout: 30_000 });
    window = await app.firstWindow();
    window.setDefaultTimeout(14_000);
    window.on('pageerror', error => errors.push(error.message));
    await text('#version', require('../package.json').version);
  };
  const setPickers = () => app.evaluate(({ dialog }, filename) => {
    let folder;
    globalThis.chooseFixtureProject = value => { folder = value; };
    dialog.showOpenDialog = async (_window, options) => {
      if (options.properties.includes('openDirectory')) {
        return { canceled: !folder, filePaths: folder ? [folder] : [] };
      }
      globalThis.sourcePickerLocation = options.defaultPath;
      return { canceled: false, filePaths: [filename] };
    };
  }, source);
  const selectFolder = async folder => {
    await app.evaluate((_electron, value) => globalThis.chooseFixtureProject(value), folder);
    await click('#add-project');
  };
  const chooseModel = async name => {
    await click('#inference-chip');
    await click('#inference-model-link');
    await at('#inference-model-list').getByRole('button', { name, exact: true }).click();
  };
  const message = async content => {
    await at('#chat-notes').fill(content);
    await at('#chat-notes').press('Control+Enter');
  };
  const snapshot = async name => { if (shots) await window.screenshot({ path: path.join(shots, `${name}.png`), animations: 'disabled' }); };
  const row = folder => at('.project-row').filter({ has: at('.project-toggle').getByText(folder, { exact: true }) });

  try {
    await open();
    await setPickers();
    await text('#recent-list', '旧任务.dxf');
    await selectFolder(null);
    await selectFolder(project);
    await text('#project-list', '机械臂');
    const added = (await history()).projects[0];
    assert.equal(added.folder, project);
    await selectFolder(project.toUpperCase());
    await text('#toast', '已在项目列表');
    assert.equal(await at('.project-group').count(), 1);
    await selectFolder(longProject);
    await text('#project-list', path.basename(longProject));
    const arm = row('机械臂');
    const action = arm.getByRole('button', { name: '项目操作：机械臂' });
    await action.click();
    await at('.project-menu:visible').getByRole('button', { name: '移除项目' }).click();
    await text('#project-remove-note', '本地文件及产物会保留');
    await click('#cancel-project-remove');
    assert.equal(await at('.project-group').count(), 2);
    await at('.project-menu:visible').getByRole('button', { name: '新建项目任务' }).click();
    await text('#workspace-title', '机械臂 / 新建任务');
    const original = await fs.readFile(source);
    await invoke('providers-save', { provider_id: 'mock-workspace', name: '本地验收模型', kind: 'custom',
      base_url: `http://127.0.0.1:${mock.address().port}/v1`, models: ['cad-stage-fixture', 'deepseek-chat-fixture'],
      model_reasoning: { 'deepseek-chat-fixture': 'deepseek' } });
    await window.reload();
    await text('#project-list', '机械臂');
    await action.click();
    await at('.project-menu:visible').getByRole('button', { name: '新建项目任务' }).click();
    await click('[data-quick-module="cad_to_sw"]');
    await setPickers();
    await click('#drop');
    await text('#source-list', '四孔板示例.dxf');
    assert.equal(await app.evaluate(() => globalThis.sourcePickerLocation), project);
    await chooseModel('cad-stage-fixture');
    await click('#run-task');
    await text('.project-tasks', '四孔板示例.dxf');
    assert.equal(await at('#recent-list').getByText('四孔板示例.dxf').count(), 0);
    await snapshot('01-项目任务');

    await click('#new-chat');
    assert.equal(await at('#drop').isVisible(), false);
    assert.equal(await at('#pick-output').isVisible(), false);
    await message(firstQuestion);
    await text('#task-error', '选择对话模型');
    await click('#inference-chip');
    await click('#inference-model-link');
    assert.equal(await at('#inference-model-list').getByText('按阶段分工').count(), 0);
    await at('#inference-model-list').getByRole('button', { name: 'deepseek-chat-fixture', exact: true }).click();
    await click('[data-effort="high"]');
    await window.keyboard.press('Escape');
    await message(firstQuestion);
    await text('#chat-messages .chat-assistant', '先拉伸基体');
    await message(followUp);
    await text('#chat-messages .chat-assistant', '一次贯穿切除');
    assert.deepEqual(chatCalls[1].context.map(x => x.content), [firstQuestion, '先拉伸基体，再切除四个通孔。']);
    assert.ok(chatCalls.every(call => !JSON.stringify(call).includes(project)));
    await snapshot('02-无项目对话');

    await action.click();
    await at('.project-menu:visible').getByRole('button', { name: '移除项目' }).click();
    await snapshot('03-移除项目');
    await click('#confirm-project-remove');
    await at('.project-row').getByText('机械臂', { exact: true }).waitFor({ state: 'detached' });
    await text('#recent-list', '四孔板示例.dxf');
    cadGate.resolve();
    await at('#recent-list').getByRole('button', { name: '四孔板示例.dxf' }).click();
    await text('#thread-status', '候选方案已保存');
    let saved = await history();
    const savedCad = saved.jobs.find(job => job.title === '四孔板示例.dxf');
    assert.equal(savedCad.projectId, undefined);
    assert.deepEqual(await fs.readFile(source), original);
    const { folder, files } = savedCad.results[0];
    assert.ok(files.length && (await fs.stat(path.join(folder, files[0]))).size > 0);
    const chatId = saved.jobs.find(job => job.title === firstQuestion).id;
    await app.close();

    await open();
    await text('#project-list', path.basename(longProject));
    assert.equal(await at('.project-group').count(), 1);
    await text('#recent-list', '旧任务.dxf');
    await text('#recent-list', '四孔板示例.dxf');
    await at('#recent-list').getByRole('button', { name: firstQuestion }).click();
    await text('#chat-messages .chat-assistant', '一次贯穿切除');
    await text('#inference-model-label', 'deepseek-chat-fixture');
    await message(afterRestart);
    await text('#chat-status', '429');
    await click('#retry-chat');
    assert.equal(await at('#chat-notes').inputValue(), afterRestart);
    await click('#run-task');
    await text('#chat-messages .chat-assistant', '剩余自由度');
    assert.deepEqual(chatCalls[2].context.map(x => x.role), ['user', 'assistant', 'user', 'assistant']);
    assert.deepEqual(chatCalls[2].context, chatCalls[3].context);
    assert.equal(await at('#chat-messages .chat-user').count(), 3);

    await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(780, 650));
    await at('#sidebar-divider').press('Home');
    const metrics = await at('#sidebar').evaluate(sidebar => {
      const wide = sidebar.clientWidth;
      const toggle = sidebar.querySelector('.project-toggle');
      const projectName = toggle.querySelector('span');
      const action = sidebar.querySelector('.project-action');
      const chatText = sidebar.querySelector('#new-chat span');
      return { width: wide, scroll: sidebar.scrollWidth, hasLongName: projectName.scrollWidth > projectName.clientWidth,
        title: toggle.title, actionWidth: action.offsetWidth, chatClipped: chatText.scrollWidth > chatText.clientWidth,
        font: parseFloat(getComputedStyle(chatText).fontSize) };
    });
    assert.ok(metrics.width < 170 && metrics.scroll <= metrics.width);
    assert.ok(metrics.hasLongName && metrics.title === longProject);
    assert.ok(metrics.actionWidth >= 30 && !metrics.chatClipped && metrics.font >= 13);
    await snapshot('04-窄侧栏');

    await message(oversizedHistory);
    await text('#chat-messages .chat-assistant', '长'.repeat(50));
    await message(afterLongReply);
    await at('#chat-messages .chat-assistant').last().getByText('剩余自由度', { exact: false }).waitFor();
    saved = await history();
    assert.equal(saved.jobs.find(job => job.id === chatId).messages.length, 10);
    // The 128K window of this model now holds the long reply instead of dropping the whole history.
    assert.equal(chatCalls.at(-1).context.length, 8);
    assert.deepEqual(errors, []);
    console.log('PASS: legacy history, project folder deduplication, CAD task attribution and unassign during execution, multi-turn and retry, restart, narrow layout and context limit.');
  } catch (error) {
    if (errors.length) console.error('Collected errors:', errors);
    throw error;
  } finally {
    cadGate.resolve();
    if (app) await app.close().catch(() => {});
    await new Promise(resolve => mock.close(resolve));
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
