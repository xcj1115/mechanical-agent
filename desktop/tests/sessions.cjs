'use strict';
// Conversation management, streaming, model details and effort levels against a local mock API.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-sessions-test-'));
  const env = { ...process.env, MECH_AGENT_DATA_DIR: path.join(root, 'app'), MECH_AGENT_PROFILE_DIR: path.join(root, 'profile'), PYTHONDONTWRITEBYTECODE: '1' };
  const calls = [], errors = [];
  const mock = http.createServer(async (req, res) => {
    try {
      const chunks = [];
      for await (const chunk of req) chunks.push(chunk);
      const body = JSON.parse(Buffer.concat(chunks));
      calls.push(body);
      const last = body.messages.at(-1).content;
      if (!body.stream) {
        res.setHeader('Content-Type', 'application/json');
        return res.end(JSON.stringify({ choices: [{ message: { content: '- 用户在设计四孔板\n- 厚度 10 mm' }, finish_reason: 'stop' }] }));
      }
      res.writeHead(200, { 'Content-Type': 'text/event-stream' });
      const send = value => res.write(`data: ${JSON.stringify(value)}\n\n`);
      if (last.includes('慢一点')) {
        for (let i = 0; i < 60 && !res.destroyed; i++) { send({ choices: [{ delta: { content: `第${i}段。` } }] }); await sleep(120); }
        return res.end();
      }
      send({ choices: [{ delta: { reasoning_content: '先确认板厚。' } }] });
      const reply = `## 方案\n\n回答：${last}\n\n| 项目 | 值 |\n| --- | --- |\n| 厚度 | 10 mm |\n\n\`\`\`vb\nDim swApp As Object\n\`\`\``;
      for (const part of reply.match(/[\s\S]{1,12}/g)) send({ choices: [{ delta: { content: part } }] });
      send({ choices: [{ delta: {}, finish_reason: 'stop' }] });
      send({ choices: [], usage: { prompt_tokens: 1200, completion_tokens: 80, completion_tokens_details: { reasoning_tokens: 20 }, prompt_cache_hit_tokens: 600 } });
      res.end('data: [DONE]\n\n');
    } catch (error) { errors.push(error.message); res.writeHead(400).end(); }
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const url = `http://127.0.0.1:${mock.address().port}/v1`;
  const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
  const app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), executablePath, args: executablePath ? [] : ['.'], env, timeout: 30_000 });
  const w = await app.firstWindow();
  w.setDefaultTimeout(15_000);
  w.on('pageerror', error => errors.push(error.message));
  const at = selector => w.locator(selector);
  const click = selector => at(selector).click();
  const invoke = (name, arg) => w.evaluate(([name, arg]) => window.desktop.invoke(name, arg), [name, arg]);
  const text = (selector, value) => w.waitForFunction(([s, v]) => [...document.querySelectorAll(s)].some(el => el.textContent.includes(v) && el.getClientRects().length), [selector, value]);
  const send = async content => { await at('#chat-notes').fill(content); await at('#chat-notes').press('Control+Enter'); };
  const idle = () => w.waitForFunction(() => !document.querySelector('#chat-stop').getClientRects().length && document.querySelector('#chat-messages .chat-footer'));
  const menu = async (title, action) => {
    const row = at('#recent-list .session-row, #pinned-list .session-row').filter({ has: w.getByText(title, { exact: true }) }).first();
    await row.hover();
    await row.getByRole('button', { name: '更多操作' }).click();
    await click(`#session-menu [data-session-action="${action}"]`);
  };
  try {
    await at('#version').waitFor({ state: 'attached' });
    await invoke('providers-save', { provider_id: 'mock', name: '本地网关', kind: 'custom', base_url: url,
      models: ['deepseek-chat', 'gpt-5-mini', 'plain-model'], model_reasoning: { 'deepseek-chat': 'deepseek' },
      model_meta: { 'deepseek-chat': { label: 'DeepSeek 对话', defaultEffort: 'high' }, 'plain-model': { context: 32000 } } });
    await w.reload();
    await at('#version').waitFor({ state: 'attached' });

    // Model menu shows details; effort levels follow the protocol detected for each model.
    await click('#new-chat');
    await click('#inference-chip');
    await click('#inference-model-link');
    await text('#inference-model-list', '128K 上下文');
    await text('#inference-model-list', 'gpt-5-mini（本地网关）');
    await at('#inference-model-list').getByRole('button', { name: 'gpt-5-mini', exact: true }).click();
    await text('#effort-title', '默认');
    assert.deepEqual(await at('#inference-effort-list [data-effort]').evaluateAll(n => n.map(x => x.dataset.effort)), ['default', 'minimal', 'low', 'medium', 'high']);
    await click('[data-effort="low"]');
    await text('#inference-effort-label', '低');
    await at('[data-effort="low"]').press('ArrowRight');
    await text('#effort-title', '中');
    await click('#inference-model-link');
    await at('#inference-model-list').getByRole('button', { name: 'DeepSeek 对话', exact: true }).click();
    await text('#effort-note', '使用模型默认档：高');
    await w.keyboard.press('Escape');
    assert.equal(await at('#inference-popover').isHidden(), true);

    // Long-term instructions reach the system prompt; streaming shows reasoning, Markdown and usage.
    await w.keyboard.press('Control+,');
    await click('[data-settings-nav="personal"]');
    await at('#pref-instructions').fill('尺寸单位统一用毫米。');
    await click('#instructions-save');
    await text('#instructions-note', '已保存');
    await click('#settings-back');
    await click('#new-chat');
    await send('四孔板怎么建模？');
    await idle();
    const first = calls.at(-1);
    assert.equal(first.stream, true);
    assert.ok(first.messages[0].content.includes('尺寸单位统一用毫米'));
    assert.equal(first.reasoning_effort, 'high');
    await text('.chat-reasoning summary', '思考过程');
    assert.equal(await at('.chat-assistant .md h4').first().textContent(), '方案');
    assert.equal(await at('.chat-assistant .md-table td').nth(1).textContent(), '10 mm');
    await text('.chat-assistant .md-code-bar', 'vb');
    await text('.chat-meta', '输入 1.2K（缓存 600）');
    await text('.chat-meta', '输出 80（思考 20）');

    // Edit the first message and resend: later replies are replaced.
    await at('.chat-user').first().hover();
    await at('.chat-user').first().getByRole('button', { name: '编辑并重新发送' }).click();
    await text('#edit-banner', '正在编辑第 1 条消息');
    await at('#chat-notes').fill('四孔板厚 10 mm 怎么建模？');
    await at('#chat-notes').press('Control+Enter');
    await idle();
    assert.equal(calls.at(-1).messages.length, 2);
    assert.equal(await at('.chat-user').count(), 1);
    await text('.chat-assistant', '四孔板厚 10 mm');

    // Stop a reply part way; the partial text stays.
    await send('请慢一点回答');
    await text('.chat-live', '第2段');
    await click('#chat-stop');
    await text('.chat-meta', '已停止生成');
    assert.equal(await at('.chat-assistant').count(), 2);

    // /compact folds earlier turns into a summary.
    await send('/compact');
    await text('.chat-summary', '已压缩为摘要');
    const saved = (await invoke('bootstrap')).history[0];
    assert.equal(saved.summary.upto, 2);

    // Rename, pin, fork, export, archive with undo, delete.
    const title = saved.title;
    await menu(title, 'rename');
    await at('#rename-input').fill('四孔板建模讨论');
    await at('#rename-input').press('Enter');
    await text('#recent-list', '四孔板建模讨论');
    await menu('四孔板建模讨论', 'pin');
    await text('#pinned-list', '四孔板建模讨论');
    await menu('四孔板建模讨论', 'fork');
    await text('#recent-list', '四孔板建模讨论（分支）');
    const exported = path.join(root, 'export.md');
    await app.evaluate(({ dialog }, file) => { dialog.showSaveDialog = async () => ({ canceled: false, filePath: file }); }, exported);
    await menu('四孔板建模讨论（分支）', 'export-md');
    await text('#toast', '已导出');
    const markdown = await fs.readFile(exported, 'utf8');
    assert.ok(markdown.startsWith('# 四孔板建模讨论（分支）') && markdown.includes('思考过程'));
    await menu('四孔板建模讨论', 'archive');
    await text('#toast', '已归档');
    assert.equal(await at('#pinned-section').isVisible(), false);
    await click('#toast-action');
    await text('#recent-list', '四孔板建模讨论');
    await menu('四孔板建模讨论', 'archive');
    await click('#activity-search');
    await click('[data-filter="archived"]');
    await text('#history-list', '四孔板建模讨论');
    await at('#history-search').fill('板厚');
    await text('#history-list .history-snippet', '板厚');
    await at('#history-search').fill('');
    await at('#history-list .session-row').first().getByRole('button', { name: '更多操作' }).click();
    await click('#session-menu [data-session-action="delete"]');
    await text('#session-delete-text', '无法撤销');
    await click('#session-delete-confirm');
    await text('#history-list', '暂无已归档的记录');
    const left = (await invoke('bootstrap')).history;
    assert.deepEqual(left.map(job => job.title), ['四孔板建模讨论（分支）']);
    assert.deepEqual(errors, []);
    console.log('PASS: model details and effort levels, instructions, streaming with reasoning, Markdown and usage, edit and resend, stop, /compact, rename, pin, fork, export, archive with undo, content search and delete.');
  } finally {
    await app.close().catch(() => {});
    await new Promise(resolve => mock.close(resolve));
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
