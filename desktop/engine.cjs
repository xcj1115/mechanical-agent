'use strict';
const { spawn } = require('node:child_process');
const path = require('node:path');
const { createInterface } = require('node:readline');

function createEngine(packaged, resourcesPath) {
  const project = path.dirname(__dirname);
  const executable = packaged
    ? path.join(resourcesPath, 'cad-engine', 'CadEngine.exe')
    : path.join(project, '.venv', 'Scripts', 'python.exe');
  const args = packaged ? ['--desktop-request'] : [path.join(project, 'desktop_engine.py'), '--desktop-request'];
  return (payload, { timeout = 30_000, timeoutMessage = '执行器响应超时。请检查 CAD 是否有待处理的对话框。',
    progress = () => {}, preview = () => {}, signal } = {}) => new Promise((resolve, reject) => {
    if (signal?.aborted) return reject(new Error('请求已中断。'));
    const child = spawn(executable, args, { windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] });
    const lines = createInterface({ input: child.stdout, crlfDelay: Infinity });
    let response;
    let timedOut = false;
    const timer = setTimeout(() => { timedOut = true; child.kill(); }, timeout);
    const abort = () => child.kill();
    signal?.addEventListener('abort', abort, { once: true });
    child.stderr.resume();
    child.stdin.on('error', () => {}); // An early process failure is handled on close.
    lines.on('line', line => {
      if (line.length > 1_100_000) return;
      try {
        const msg = JSON.parse(line);
        if (msg.type === 'progress') progress(msg);
        if (msg.type === 'cad-preview') preview(msg);
        if (msg.type === 'result' || msg.type === 'error') response = msg;
      } catch { /* CAD libraries may write diagnostic text. */ }
    });
    child.once('error', () => {
      clearTimeout(timer);
      reject(new Error('无法启动 CAD 执行器。请检查安装包是否完整。'));
    });
    child.once('close', code => {
      clearTimeout(timer);
      lines.close();
      signal?.removeEventListener('abort', abort);
      if (signal?.aborted) reject(new Error('请求已中断。'));
      else if (timedOut) reject(new Error(timeoutMessage));
      else if (response?.type === 'error') reject(new Error(response.message));
      else if (code !== 0 || response?.type !== 'result') reject(new Error('执行器未返回可用结果。'));
      else resolve(response.value);
    });
    child.stdin.end(JSON.stringify(payload));
  });
}
module.exports = { createEngine };
