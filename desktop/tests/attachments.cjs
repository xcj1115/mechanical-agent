'use strict';
// Chat attachments: drag and drop, file button, PDF text, CAD summary, file panel preview, rename and delete.
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const http = require('node:http');
const os = require('node:os');
const path = require('node:path');
const { once } = require('node:events');
const { _electron } = require('playwright-core');
const { steps } = require('./attachments-steps.cjs');

const PNG = 'iVBORw0KGgoAAAANSUhEUgAAAAIAAAACCAYAAABytg0kAAAAFElEQVR4nGP8z8DwnwEJMDGgAQBc8AQC/0ZhVgAAAABJRU5ErkJggg==';

function pdf(content) {
  const objects = ['<</Type/Catalog/Pages 2 0 R>>', '<</Type/Pages/Kids[3 0 R]/Count 1>>',
    '<</Type/Page/Parent 2 0 R/MediaBox[0 0 300 200]/Contents 4 0 R/Resources<</Font<</F1 5 0 R>>>>>>',
    `<</Length ${Buffer.byteLength(content)}>>\nstream\n${content}\nendstream`, '<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>'];
  let body = '%PDF-1.4\n';
  const offsets = objects.map((object, index) => { const at = Buffer.byteLength(body); body += `${index + 1} 0 obj\n${object}\nendobj\n`; return at; });
  const xref = Buffer.byteLength(body);
  body += `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n${offsets.map(at => `${String(at).padStart(10, '0')} 00000 n \n`).join('')}`;
  return body + `trailer\n<</Size ${objects.length + 1}/Root 1 0 R>>\nstartxref\n${xref}\n%%EOF\n`;
}

async function main() {
  const root = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-attach-test-'));
  const env = { ...process.env, MECH_AGENT_DATA_DIR: path.join(root, 'app'), MECH_AGENT_PROFILE_DIR: path.join(root, 'profile'), PYTHONDONTWRITEBYTECODE: '1' };
  const files = { pdf: path.join(root, '设计说明.pdf'), dxf: path.join(root, '四孔板.dxf'), folder: path.join(root, '资料') };
  await fs.writeFile(files.pdf, pdf('BT /F1 14 Tf 20 150 Td (Plate thickness 10 mm, four holes D8 through) Tj ET'));
  await fs.copyFile(path.join(__dirname, "../../tests/fixtures/plate.dxf"), files.dxf);
  await fs.mkdir(files.folder);
  const calls = [], errors = [];
  const mock = http.createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    calls.push(JSON.parse(Buffer.concat(chunks)));
    res.setHeader('Content-Type', 'application/json');
    res.end(JSON.stringify({ choices: [{ message: { content: '已阅读附件。' }, finish_reason: 'stop' }] }));
  });
  mock.listen(0, '127.0.0.1');
  await once(mock, 'listening');
  const executablePath = process.env.MECH_AGENT_TEST_EXE || undefined;
  const app = await _electron.launch({ cwd: path.resolve(__dirname, '..'), executablePath, args: executablePath ? [] : ['.'], env, timeout: 30_000 });
  const w = await app.firstWindow();
  w.setDefaultTimeout(20_000);
  w.on('pageerror', error => errors.push(error.message));
  const at = selector => w.locator(selector);
  const ctx = { app, w, at, root, files, calls, errors, assert, fs, path, PNG,
    click: selector => at(selector).click(),
    invoke: (name, arg) => w.evaluate(([name, arg]) => window.desktop.invoke(name, arg), [name, arg]),
    text: (selector, value) => w.waitForFunction(([s, v]) => [...document.querySelectorAll(s)].some(el => el.textContent.includes(v) && el.getClientRects().length), [selector, value]),
    chips: count => w.waitForFunction(n => document.querySelectorAll('#chat-files .attachment-chip:not(.reading)').length === n, count),
    url: `http://127.0.0.1:${mock.address().port}/v1` };
  try {
    await at('#version').waitFor({ state: 'attached' });
    await steps(ctx);
    assert.deepEqual(errors, []);
    console.log('PASS: drag and drop, file button, PDF text, CAD summary, folder refused, file-only message, conversation file panel, image and PDF preview, rename and delete without touching originals.');
  } catch (error) {
    console.error('UI state:', await w.evaluate(() => ({ toast: document.querySelector('#toast')?.innerText, chips: document.querySelector('#chat-files')?.innerText, error: document.querySelector('#task-error')?.innerText })).catch(String), errors);
    throw error;
  } finally {
    await app.close().catch(() => {});
    await new Promise(resolve => mock.close(resolve));
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
