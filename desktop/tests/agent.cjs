'use strict';
// Chat model tool calls: read a project file, write with approval, refuse a write, and keep tool steps in history.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-agent-test-'));
  const project = path.join(root, '减速器');
  await fs.mkdir(project);
  await fs.writeFile(path.join(project, '说明.txt'), '底板厚 10 mm，四个 M8 通孔。');
  const env = { ...process.env, MECH_AGENT_DATA_DIR: path.join(root, 'app'), MECH_AGENT_PROFILE_DIR: path.join(root, 'profile'), PYTHONDONTWRITEBYTECODE: '1' };
  const calls = [], errors = [];
  const toolCall = (name, args) => ({ choices: [{ message: { content: '', tool_calls: [{ id: `call_${calls.length}`, type: 'function',
    function: { name, arguments: JSON.stringify(args) } }] }, finish_reason: 'tool_calls' }] });
  const reply = text => ({ choices: [{ message: { content: text }, finish_reason: 'stop' }] });
  const mock = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = JSON.parse(Buffer.concat(chunks));
    calls.push(body);
    const last = body.messages.at(-1);
    let answer;
    if (last.role === 'user' && last.content.includes('板厚')) answer = toolCall('read_file', { path: '项目/说明.txt' });
    else if (last.role === 'tool' && last.content.includes('底板厚')) answer = toolCall('write_file', { path: '项目/钻孔宏.swp', content: "' M8 x4" });
    else if (last.role === 'user' && last.content.includes('再写')) answer = toolCall('write_file', { path: '项目/第二个.swp', content: 'x' });
    else if (last.role === 'tool' && last.content.includes('拒绝')) answer = reply('好的，没有写入第二个文件。');
    else answer = reply('底板厚 10 mm，钻孔宏已写入项目文件夹。');
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify(answer));
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
  const app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), executablePath, args: executablePath ? [] : ['.'], env, timeout: 30_000 });
  const w = await app.firstWindow();
  w.setDefaultTimeout(20_000);
  w.on('pageerror', error => errors.push(error.message));
  const at = selector => w.locator(selector);
  const click = selector => at(selector).click();
  const text = (selector, value) => w.waitForFunction(([s, v]) => [...document.querySelectorAll(s)].some(el => el.textContent.includes(v) && el.getClientRects().length), [selector, value]);
  const send = async value => { await at('#chat-notes').fill(value); await at('#chat-notes').press('Control+Enter'); };
  try {
    await at('#version').waitFor({ state: 'attached' });
    await w.evaluate(([url]) => window.desktop.invoke('providers-save', { base_url: url, models: ['agent-model'] }), [`http://127.0.0.1:${mock.address().port}/v1`]);
    await app.evaluate(({ dialog }, folder) => { dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] }); }, project);
    await w.reload();
    await at('#version').waitFor({ state: 'attached' });
    await click('#add-project');
    await text('#project-list', '减速器');
    await at('.project-row').getByRole('button', { name: '项目操作：减速器' }).click();
    await at('.project-menu:visible').getByRole('button', { name: '新建项目对话' }).click();
    await click('#inference-chip');
    await click('#inference-model-link');
    await at('#inference-model-list').getByRole('button', { name: 'agent-model', exact: true }).click();
    await w.keyboard.press('Escape');

    // Read is automatic; the write waits for approval.
    await send('板厚多少？顺便写个钻孔宏。');
    await at('[data-approve="allow"]').waitFor();
    await text('.agent-approval', '写入文件');
    await assert.rejects(fs.access(path.join(project, '钻孔宏.swp')));
    await click('[data-approve="allow"]');
    await text('#chat-messages .chat-assistant:not(.chat-live)', '钻孔宏已写入');
    assert.equal(await fs.readFile(path.join(project, '钻孔宏.swp'), 'utf8'), "' M8 x4");
    assert.ok(calls[0].tools.some(tool => tool.function.name === 'run_cad_task'));
    for (const expectedTool of ['split_pdf_sheets', 'inspect_pdf_sheets', 'run_parallel_part_agents',
      'inspect_part_plan', 'inspect_all_part_plans', 'validate_assembly_manifest', 'build_assembly']) {
      assert.ok(calls[0].tools.some(tool => tool.function.name === expectedTool), `missing standardized tool: ${expectedTool}`);
    }
    assert.ok(calls[0].messages[0].content.includes('并行子智能体建模'), 'parallel sub-agent SOP missing from system prompt');
    assert.ok(calls[1].messages.at(-1).content.includes('底板厚 10 mm'), 'the file content goes back to the model');
    await text('.agent-steps summary', '调用了 2 个工具');

    // Refusing a write keeps the file system unchanged and tells the model.
    await send('再写一个宏。');
    await at('[data-approve="deny"]').waitFor();
    await click('[data-approve="deny"]');
    await text('#chat-messages .chat-assistant:not(.chat-live)', '没有写入第二个文件');
    await assert.rejects(fs.access(path.join(project, '第二个.swp')));
    assert.ok(calls.at(-1).messages.at(-1).content.includes('用户拒绝'));
    // Earlier turns reach the model as a short note, not the full tool exchange.
    assert.ok(calls.at(-1).messages.some(message => message.role === 'assistant' && String(message.content).includes('本轮调用过的工具')));
    assert.ok(!calls.at(-1).messages.slice(0, -2).some(message => message.role === 'tool'));
    const saved = (await w.evaluate(() => window.desktop.invoke('bootstrap'))).history.find(job => job.mode === 'chat');
    assert.deepEqual(saved.messages[1].steps.map(step => [step.name, step.status]), [['read_file', 'done'], ['write_file', 'done']]);
    assert.equal(saved.messages[3].steps[0].status, 'denied');
    assert.deepEqual(errors, []);
    console.log('PASS: tool definitions sent, project file read, write after approval, refused write, steps saved and summarised in history.');
  } finally {
    await app.close().catch(() => {});
    await new Promise(resolve => mock.close(resolve));
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
