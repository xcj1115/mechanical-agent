'use strict';
// Codex-style full-height Right-Rail Side Sub-Chat ("侧边子对话" only).
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-sidechat-test-'));
  const env = {
    ...process.env,
    MECH_AGENT_DATA_DIR: path.join(root, 'app'),
    MECH_AGENT_PROFILE_DIR: path.join(root, 'profile'),
    PYTHONDONTWRITEBYTECODE: '1'
  };
  const calls = [];
  const errors = [];
  const mock = http.createServer(async (req, res) => {
    try {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const body = JSON.parse(Buffer.concat(chunks));
      calls.push(body);
      const last = String(body.messages.at(-1)?.content || '');
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      const send = value => res.write(`data: ${JSON.stringify(value)}\n\n`);
      send({ choices: [{ delta: { reasoning_content: '核对侧边子对话上下文。' } }] });
      send({ choices: [{ delta: { content: `侧边子对话已收到：${last.slice(-40)}` } }] });
      send({ choices: [{ delta: {}, finish_reason: 'stop' }] });
      send({ choices: [], usage: { prompt_tokens: 400, completion_tokens: 30, prompt_cache_hit_tokens: 200 } });
      res.end('data: [DONE]\n\n');
    } catch (err) {
      errors.push(err.message);
      res.writeHead(400).end();
    }
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const url = `http://127.0.0.1:${mock.address().port}/v1`;

  const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
  const app = await _electron.launch({
    cwd: path.resolve(__dirname, '..'),
    executablePath,
    args: executablePath ? [] : ['.'],
    env,
    timeout: 30_000
  });
  const w = await app.firstWindow();
  w.setDefaultTimeout(15_000);
  w.on('pageerror', err => errors.push(err.message));

  const at = selector => w.locator(selector);
  const invoke = (name, arg) => w.evaluate(([n, a]) => window.desktop.invoke(n, a), [name, arg]);
  const waitText = (selector, value) => w.waitForFunction(
    ([s, v]) => [...document.querySelectorAll(s)].some(el => el.textContent.includes(v) && el.getClientRects().length),
    [selector, value]
  );

  try {
    await at('#version').waitFor({ state: 'attached' });
    await invoke('providers-save', {
      provider_id: 'mock',
      name: '本地测试网关',
      kind: 'custom',
      base_url: url,
      models: ['deepseek-chat'],
      model_reasoning: { 'deepseek-chat': 'deepseek' },
      model_meta: { 'deepseek-chat': { label: 'DeepSeek 测试', defaultEffort: 'high' } }
    });
    await w.reload();
    await at('#version').waitFor({ state: 'attached' });

    // Only "开启侧面子对话" exists; no "同一个对话进行" tab or button
    assert.equal(await at('#side-chat-sub-btn').isVisible(), true);
    assert.equal(await at('#side-chat-same-btn').count(), 0);
    assert.equal(await at('#side-mode-same').count(), 0);
    assert.equal(await at('#side-chat-pane').isHidden(), true);

    // Start a main chat conversation
    await at('#new-chat').click();
    await at('#inference-chip').click();
    await at('#inference-model-link').click();
    await at('#inference-model-list').getByRole('button', { name: 'DeepSeek 测试', exact: true }).click();
    await w.keyboard.press('Escape');

    await at('#chat-notes').fill('主对话第一句：法兰外径 120 mm');
    await at('#chat-notes').press('Control+Enter');
    await waitText('#chat-messages', '法兰外径 120 mm');
    await w.waitForFunction(() => !document.querySelector('#chat-stop').getClientRects().length);

    const mainChatId = (await invoke('bootstrap')).history[0].id;

    // Click "开启侧面子对话" -> full-height right rail tab "侧边子对话" (hiding pinned CAD/preview)
    await at('#side-chat-sub-btn').click();
    assert.equal(await at('#rail').isVisible(), true);
    assert.equal(await at('#side-chat-pane').isVisible(), true);
    assert.equal(await at('#rail-pinned').isVisible(), false);
    assert.equal(await at('#file-tabs [aria-selected="true"]').textContent(), '侧边子对话');
    assert.equal(await at('#side-sub-bar').isVisible(), true);
    assert.equal(await at('#side-carry-context').isChecked(), true);

    await at('#side-chat-input').fill('子对话一：帮我查一下 GB/T 5782 M10 螺母厚度');
    await at('#side-chat-input').press('Control+Enter');
    await waitText('#side-chat-messages', 'GB/T 5782 M10 螺母厚度');
    await w.waitForFunction(() => document.querySelector('#side-chat-stop').hidden);

    const histAfterSub1 = (await invoke('bootstrap')).history;
    assert.equal(histAfterSub1.length, 2);
    const sub1 = histAfterSub1.find(j => j.id !== mainChatId);
    assert.equal(sub1.sideKind, 'sub');
    assert.equal(sub1.parentJobId, mainChatId);
    assert.ok(String(calls.at(-1).messages.at(-1).content).includes('关联主对话'));
    assert.equal(await at('#chat-messages .chat-user').count(), 1);

    // Spawn a 2nd independent side sub-chat via "+ 新建"
    await at('#side-sub-new').click();
    await at('#side-carry-context').uncheck();
    await at('#side-chat-input').fill('子对话二：纯独立问题，不带上下文');
    await at('#side-chat-input').press('Control+Enter');
    await waitText('#side-chat-messages', '纯独立问题');
    await w.waitForFunction(() => document.querySelector('#side-chat-stop').hidden);

    const histAfterSub2 = (await invoke('bootstrap')).history;
    assert.equal(histAfterSub2.length, 3);
    assert.ok(!String(calls.at(-1).messages.at(-1).content).includes('关联主对话'));

    // Close -> returns right rail to "文件" and shows only #browse-side-sub
    await at('#side-chat-close').click();
    assert.equal(await at('#side-chat-pane').isHidden(), true);
    assert.equal(await at('#files-pane').isVisible(), true);
    assert.equal(await at('#rail-pinned').isVisible(), true);
    assert.equal(await at('#browse-side-sub').isVisible(), true);
    assert.equal(await at('#browse-side-same').count(), 0);

    // Re-open from #browse-side-sub and promote to main view
    await at('#browse-side-sub').click();
    assert.equal(await at('#side-chat-pane').isVisible(), true);
    await at('#side-chat-promote').click();
    await waitText('#chat-messages', '纯独立问题');

    // Toggle off via top-bar button
    await at('#side-chat-sub-btn').click();
    assert.equal(await at('#side-chat-pane').isHidden(), true);
    assert.deepEqual(errors, [], `unexpected page/mock errors: ${errors.join('; ')}`);
    console.log('SIDE_CHAT_TEST_PASS');
  } finally {
    await app.close();
    mock.close();
    await fs.rm(root, { recursive: true, force: true }).catch(() => {});
  }
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
