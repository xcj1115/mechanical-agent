'use strict';
const { app, BrowserWindow, clipboard, desktopCapturer, dialog, ipcMain, nativeTheme, Notification, protocol, shell } = require('electron');
const fs = require('node:fs/promises');
const { mkdirSync } = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { randomUUID } = require('node:crypto');
const { createEngine } = require('./engine.cjs');
const { createChat, validateInference, TEXT_ATTACHMENT_LIMIT } = require('./chat.cjs');
const { createWorkspaceStore } = require('./workspace.cjs');
const { createAgentTools } = require('./agent-tools.cjs');

const appId = 'local.cad.mechanical-agent';
const appName = 'Mechanical Agent';
const origin = 'mech://app/';
const renderer = path.join(__dirname, 'renderer');
const photoTypes = ['jpg', 'jpeg', 'png', 'webp', 'bmp', 'tif', 'tiff'];
const extension = file => path.extname(file).slice(1).toLowerCase();
const photoSource = file => photoTypes.includes(extension(file));
const sourceTypes = { cad_to_sw: ['dwg', 'dxf', 'pdf', ...photoTypes], sw_to_cad: ['sldprt', 'sldasm'] };
const attachmentTypes = { image: ['png', 'jpg', 'jpeg'], spec: ['json'] };
const templateSlots = new Set(['a3', 'a4']);
const allowedArtifacts = new Set(['.pdf', '.dwg', '.dxf', '.sldprt', '.sldasm', '.slddrw', '.stp', '.step', '.json', '.jpg', '.bmp']);
const mime = { '.html': 'text/html; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.svg': 'image/svg+xml',
  '.png': 'image/png', '.ttf': 'font/ttf', '.pfb': 'application/octet-stream', '.bcmap': 'application/octet-stream' };

protocol.registerSchemesAsPrivileged([{ scheme: 'mech', privileges: {
  standard: true, secure: true, corsEnabled: true, supportFetchAPI: true, stream: true
} }]);
const isolatedData = process.env.MECH_AGENT_DATA_DIR;
// A development shortcut must not claim the installed app's taskbar identity.
const taskbarAppId = isolatedData ? `${appId}.isolated` : !app.isPackaged ? `${appId}.dev` : appId;
app.setAppUserModelId(taskbarAppId);
app.setName(appName);
// Keep the existing history and instance lock when the visible product name changes.
const dataDirectory = isolatedData && path.isAbsolute(isolatedData) ? isolatedData : path.join(app.getPath('appData'), '机械智能体');
mkdirSync(dataDirectory, { recursive: true });
app.setPath('userData', dataDirectory);
const canStart = app.requestSingleInstanceLock();
if (!canStart) app.quit();

let win;
let active;
let closing = false;
let settingsWrite = Promise.resolve();
const engine = createEngine(app.isPackaged, process.resourcesPath);
const workspace = createWorkspaceStore(path.join(dataDirectory, 'jobs.json'));
// The model's CAD runs reuse the normal task flow; the tool waits for the task to finish.
const cadWaiters = new Map();
async function runCadForAgent({ module, mode = 'local', sources, pdfPage, inference, notes, projectId }) {
  const job = await startJob({
    module, mode, sources,
    ...(pdfPage ? { pdfPage } : {}),
    ...(inference ? { inference } : {}),
    notes: `由对话智能体发起。${notes ? ` ${notes}` : ''}`, projectId
  });
  send('agent-job', job);
  return new Promise(resolve => cadWaiters.set(job.id, resolve));
}
const approvals = new Map();
function approveTool(job, step, signal) {
  if (job?.autoApproveAssembly === true && (step?.name === 'build_assembly' || step?.name === 'write_file')) {
    return Promise.resolve('allow');
  }
  return new Promise(resolve => {
    const key = `${job.id}:${step.id}`;
    const done = answer => { approvals.delete(key); signal.removeEventListener('abort', cancel); resolve(answer); };
    const cancel = () => done('deny');
    approvals.set(key, done);
    signal.addEventListener('abort', cancel, { once: true });
    if (win && !win.isDestroyed() && !win.isFocused()) notify(job.title, `需要你的批准：${step.summary}`);
  });
}
const defaultOutput = () => path.join(app.getPath('documents'), appName, '任务');
const agentTools = createAgentTools({
  engine, workspace,
  conversationFolder: id => conversationFolder(id),
  taskOutputRoot: () => workspace.output || defaultOutput(),
  runCad: runCadForAgent
});
const chat = createChat({ workspace, engine, tools: agentTools, approve: approveTool, adopt: (id, files) => adoptFiles(id, files), delta: item => send('chat-delta', item), finished(job) {
  send('chat-finished', { job, warning: workspace.warning });
  notify(job.title, job.status === 'complete' ? '模型已回复。' : job.error || '回复未完成。');
  closeWhenIdle();
} });

function within(root, file) {
  const rel = path.relative(root, file);
  return !path.isAbsolute(rel) && rel !== '..' && !rel.startsWith(`..${path.sep}`);
}
function heading(name) { return name === 'sw_to_cad' ? '模型出图' : '图纸建模'; }
function send(channel, item) { if (win && !win.isDestroyed()) win.webContents.send(`mech:${channel}`, item); }
function setPreview(state, { name, hwnd, minimized, jpeg, stage } = {}) {
  if (state !== active) return;
  const valid = ['SolidWorks', 'AutoCAD'].includes(name) && Number.isSafeInteger(hwnd) && hwnd > 0
    && (name !== 'AutoCAD' || state.job.module === 'sw_to_cad');
  const previous = state.preview;
  const sameWindow = hwnd === previous?.hwnd && name === previous?.name;
  const next = valid ? { id: state.job.id, name, hwnd, minimized: minimized === true } : null;
  if (next?.minimized && typeof jpeg === 'string' && jpeg.length < 500_000 && /^[A-Za-z0-9+/]+={0,2}$/.test(jpeg)) {
    next.jpeg = jpeg;
    next.stage = typeof stage === 'string' ? stage.slice(0, 60) : '';
  } else if (sameWindow && next?.minimized === previous?.minimized) {
    return;
  }
  if (!next && !previous) return;
  state.preview = next;
  send('cad-preview', next);
}

let previewSourceId = '';
let cachedWin32Windows = [];
let win32RefreshAt = 0;

function isCadWindowTitle(name) {
  const title = String(name || '').trim();
  if (!title || /\bMechanical Agent\b/i.test(title)) return false;
  return /\bSOLIDWORKS\b/i.test(title) || /\bAutoCAD\b/i.test(title);
}

function formatCadWindow(item) {
  const title = String(item.name || '').trim();
  const app = /\bSOLIDWORKS\b/i.test(title) ? 'SolidWorks' : 'AutoCAD';
  const match = /^window:(\d+):/.exec(item.id || '');
  const hwnd = match ? Number(match[1]) : 0;
  const docMatch = /\[([^\]]+)\]/.exec(title);
  const shortTitle = docMatch ? `${app === 'SolidWorks' ? 'SW' : 'AutoCAD'} · ${docMatch[1]}` : (app === 'SolidWorks' ? 'SW' : 'AutoCAD');
  return { sourceId: item.id, hwnd, app, title, shortTitle, minimized: false };
}

async function refreshWin32Windows(force = false) {
  const now = Date.now();
  if (active && !force) return cachedWin32Windows;
  if (!force && now - win32RefreshAt < 10_000) return cachedWin32Windows;
  win32RefreshAt = now;
  try {
    const res = await engine({ action: 'cad-windows-win32' }, { timeout: 6_000 });
    if (Array.isArray(res)) cachedWin32Windows = res;
  } catch { /* ignore */ }
  return cachedWin32Windows;
}

async function listCadWindows(forceWin32 = false) {
  const list = [];
  const seen = new Set();
  try {
    const sources = await desktopCapturer.getSources({ types: ['window'], thumbnailSize: { width: 0, height: 0 } });
    for (const item of sources) {
      if (!item?.id || seen.has(item.id) || !isCadWindowTitle(item.name)) continue;
      seen.add(item.id);
      list.push(formatCadWindow(item));
    }
  } catch { /* ignore */ }
  if (forceWin32 || !list.length) await refreshWin32Windows(forceWin32);
  for (const w of cachedWin32Windows) {
    if (!w?.sourceId || seen.has(w.sourceId)) continue;
    seen.add(w.sourceId);
    list.push({ ...w, minimized: true });
  }
  list.sort((a, b) => (a.minimized !== b.minimized ? (a.minimized ? 1 : -1)
    : a.app === b.app ? a.title.localeCompare(b.title) : a.app === 'SolidWorks' ? -1 : 1));
  return list;
}

function allowCadPreview(window) {
  const contents = window.webContents;
  const session = contents.session;
  const page = origin + 'index.html';
  session.setPermissionCheckHandler(() => false);
  session.setPermissionRequestHandler((sender, permission, answer, details) => {
    const allowedTarget = !!previewSourceId || (!!active?.preview && !active.preview.minimized);
    answer(allowedTarget && sender === contents && permission === 'display-capture'
      && details.isMainFrame && details.requestingUrl === page && details.securityOrigin === origin);
  });
  session.setDisplayMediaRequestHandler(async (request, answer) => {
    const chosenId = previewSourceId;
    const jobTarget = active?.preview;
    const frame = request.frame;
    if ((!chosenId && (!jobTarget || jobTarget.minimized))
        || frame !== contents.mainFrame || frame.url !== page || request.securityOrigin !== origin
        || !request.videoRequested || request.audioRequested) return answer({});
    let source;
    try {
      const windows = await desktopCapturer.getSources({ types: ['window'], thumbnailSize: { width: 0, height: 0 } });
      if (chosenId) {
        const cand = windows.find(item => item.id === chosenId);
        if (cand && (isCadWindowTitle(cand.name) || (jobTarget && cand.id === `window:${jobTarget.hwnd}:0`))) {
          source = cand;
        }
      }
      if (!source && jobTarget && !jobTarget.minimized) {
        source = windows.find(item => item.id === `window:${jobTarget.hwnd}:0`);
      }
    } catch { /* A disappearing window can interrupt source enumeration. */ }
    if (!frame.detached && !contents.isDestroyed()) {
      answer(source ? { video: source } : {});
    }
  });
}

function notify(title, body) {
  if (!workspace.preferences.notify || !win || win.isDestroyed() || win.isFocused() || !Notification.isSupported()) return;
  const note = new Notification({ title: String(title).slice(0, 80), body: String(body).slice(0, 180), icon: path.join(__dirname, 'assets', 'mark.png') });
  note.on('click', () => { if (win && !win.isDestroyed()) { if (win.isMinimized()) win.restore(); win.focus(); } });
  note.show();
}
const IMAGE_TYPES = ['png', 'jpg', 'jpeg', 'webp', 'gif'];
const DOCUMENT_TYPES = ['pdf', 'docx', 'xlsx', 'pptx'];
const CAD_TYPES = ['dxf', 'dwg', 'sldprt', 'sldasm'];
const TEXT_TYPES = ['txt', 'md', 'markdown', 'csv', 'tsv', 'json', 'xml', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'log', 'html', 'htm',
  'py', 'js', 'mjs', 'cjs', 'ts', 'c', 'h', 'cpp', 'hpp', 'cs', 'java', 'm', 'vb', 'bas', 'swp', 'lsp', 'scr', 'bat', 'ps1', 'sql', 'tex', 'gcode', 'nc'];
const ATTACH_LIMIT = 8;
const BYTES_LIMIT = 25_000_000;
const attachmentDirectory = path.join(dataDirectory, 'attachments');
const conversationDirectory = path.join(dataDirectory, 'conversations');
const conversationFolder = id => path.join(conversationDirectory, String(id).replace(/[^a-z0-9-]/gi, ''));
const safeName = name => path.basename(String(name)).replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_').replace(/[. ]+$/, '').slice(0, 120) || '附件';
async function stage(file) {
  if (within(attachmentDirectory, file) || within(conversationDirectory, file)) return file;
  const folder = path.join(attachmentDirectory, randomUUID());
  await fs.mkdir(folder, { recursive: true });
  const copy = path.join(folder, safeName(path.basename(file)));
  await fs.copyFile(file, copy);
  return copy;
}
async function stageBytes(name, bytes) {
  const folder = path.join(attachmentDirectory, randomUUID());
  const file = path.join(folder, name);
  await fs.mkdir(folder, { recursive: true });
  await fs.writeFile(file, bytes, { flag: 'wx' });
  return file;
}
async function freeName(folder, name) {
  const ext = path.extname(name), stem = name.slice(0, name.length - ext.length);
  for (let n = 1; ; n++) {
    const candidate = path.join(folder, n === 1 ? name : `${stem} (${n})${ext}`);
    try { await fs.access(candidate); } catch { return candidate; }
  }
}
// Move staged attachments into the conversation folder once the conversation exists.
async function adoptFiles(jobId, files) {
  const folder = conversationFolder(jobId);
  const adopted = [];
  for (const item of files) {
    if (!item.path) { adopted.push(item); continue; }
    if (within(folder, item.path)) { adopted.push(item); continue; }
    if (!within(attachmentDirectory, item.path)) throw new Error('附件位置无效，请重新添加。');
    await fs.mkdir(folder, { recursive: true });
    const target = await freeName(folder, safeName(item.name));
    await fs.rename(item.path, target);
    await fs.rmdir(path.dirname(item.path)).catch(() => {});
    adopted.push({ ...item, path: target });
  }
  return adopted;
}
const kib = size => size >= 1_048_576 ? `${(size / 1_048_576).toFixed(1)} MB` : `${Math.max(1, Math.round(size / 1024))} KB`;

function decodeText(buffer) {
  try { return new TextDecoder('utf-8', { fatal: true }).decode(buffer).replace(/^\uFEFF/, ''); }
  catch { return new TextDecoder('gbk').decode(buffer); } // Windows tools often save Chinese text as GBK.
}

async function readAttachment(file) {
  const name = path.basename(file);
  let stat;
  try { stat = await fs.stat(file); } catch { throw new Error(`${name} 无法读取，文件可能已移动。`); }
  if (stat.isDirectory()) throw new Error(`${name} 是文件夹，请拖入其中的文件。`);
  if (!stat.isFile()) throw new Error(`${name} 不是普通文件。`);
  const ext = path.extname(file).slice(1).toLowerCase();
  if (IMAGE_TYPES.includes(ext)) {
    if (stat.size > 5_000_000) throw new Error(`${name} 超过 5 MB，请压缩后再发送。`);
    return { kind: 'image', name, path: await stage(file), origin: file, size: stat.size };
  }
  if (ext === 'pdf') {
    if (stat.size > BYTES_LIMIT) throw new Error(`${name} 超过 25 MB。`);
    // The renderer extracts PDF text with the bundled PDF.js.
    const copy = await stage(file);
    return { kind: 'pdf', name, path: copy, origin: file, size: stat.size, bytes: new Uint8Array(await fs.readFile(copy)) };
  }
  if (DOCUMENT_TYPES.includes(ext) || CAD_TYPES.includes(ext)) {
    if (stat.size > 128_000_000) throw new Error(`${name} 超过 128 MB。`);
    const cad = CAD_TYPES.includes(ext);
    const result = await engine({ action: 'extract-text', file }, { timeout: cad ? 75_000 : 40_000,
      timeoutMessage: cad ? `读取 ${name} 超时，请检查 CAD 软件是否有待处理的对话框。` : `读取 ${name} 超时。` });
    // CAD files are read in place (assemblies resolve their parts by path), then copied for the conversation folder.
    return { kind: 'text', name, path: await stage(file), origin: file, size: stat.size, text: result.text, source: cad ? 'cad' : ext,
      note: result.note || '', ...(result.truncated ? { truncated: true } : {}) };
  }
  if (stat.size > TEXT_ATTACHMENT_LIMIT * 3) throw new Error(`${name} 为 ${kib(stat.size)}，文本附件最多约 200 KB，请截取需要的部分。`);
  const buffer = await fs.readFile(file);
  if (buffer.includes(0)) throw new Error(`${name} 不是文本文件，暂不支持此类型。`);
  let text = decodeText(buffer);
  const truncated = text.length > TEXT_ATTACHMENT_LIMIT;
  if (truncated) text = text.slice(0, TEXT_ATTACHMENT_LIMIT);
  return { kind: 'text', name, path: await stage(file), origin: file, size: stat.size, text, source: 'text', ...(truncated ? { truncated: true } : {}) };
}

async function readAttachments(list) {
  const files = [], errors = [];
  const unique = [...new Set(list)];
  if (unique.length > ATTACH_LIMIT) errors.push(`每次最多添加 ${ATTACH_LIMIT} 个附件，已忽略其余 ${unique.length - ATTACH_LIMIT} 个。`);
  for (const file of unique.slice(0, ATTACH_LIMIT)) {
    try { files.push(await readAttachment(file)); } catch (error) { errors.push(error.message); }
  }
  return { files, errors };
}

const exportName = title => String(title).replace(/[<>:"/\\|?*\u0000-\u001f]/g, '_').replace(/[. ]+$/, '').slice(0, 80) || '对话';
function markdownExport(job) {
  const lines = [`# ${job.title}`, '', `- 类型：${job.label || heading(job.module)}`, `- 创建：${job.created}`];
  if (job.mode !== 'chat') {
    lines.push(`- 执行方式：${job.mode === 'local' ? '本地执行' : '模型协作'}`, `- 状态：${job.status}`, '', '## 来源', '',
      ...job.sources.map(file => `- ${file}`));
    if (job.notes) lines.push('', '## 备注', '', job.notes);
    for (const row of job.results || []) {
      lines.push('', `## 结果 · ${row.source}`, '');
      if (row.error) lines.push(`未完成：${row.error}`);
      if (row.folder) lines.push(`目录：${row.folder}`, '', ...(row.files || []).map(file => `- ${file}`));
      for (const stage of row.stages || []) lines.push('', `### ${stage.label || stage.role} · ${stage.model || stage.connection} · ${stage.effort || "default"}`, '', stage.summary);
    }
    if (job.log?.length) lines.push('', '## 执行记录', '', ...job.log.map(step => `- ${step.label}${step.detail ? `：${step.detail}` : ''}`));
    return lines.join('\n') + '\n';
  }
  if (job.summary) lines.push('', '> 较早的对话已压缩为摘要：', '', ...job.summary.content.split('\n').map(line => `> ${line}`));
  for (const message of job.messages) {
    const meta = message.meta || {};
    const who = message.role === 'user' ? '你' : `Mechanical Agent${meta.model ? ` · ${meta.model}` : ''}`;
    lines.push('', `## ${who}${message.created ? ` · ${message.created}` : ''}`, '');
    for (const item of message.attachments || []) lines.push(`> 附件：${item.name}`);
    if (message.reasoning) lines.push('<details><summary>思考过程</summary>', '', message.reasoning, '', '</details>', '');
    lines.push(message.content);
  }
  return lines.join('\n') + '\n';
}

function register(channel, callback) {
  ipcMain.handle(`mech:${channel}`, (event, data) => {
    if (!win || event.sender.id !== win.webContents.id || !event.senderFrame?.url.startsWith(origin)
        || event.senderFrame.parent !== null) throw new Error('无效的工作台窗口。');
    return callback(data);
  });
}
function queuesSettings(payload, timeout = 35_000) {
  const queued = settingsWrite.then(() => engine(payload, { timeout }));
  settingsWrite = queued.catch(() => {});
  return queued;
}

function jobInput(raw) {
  if (!raw || !Object.hasOwn(sourceTypes, raw.module) || !['local', 'models'].includes(raw.mode))
    throw new Error('请选择任务方向和执行方式。');
  const sources = Array.isArray(raw.sources) ? [...new Set(raw.sources)] : [];
  const cap = raw.mode === 'local' && raw.module === 'sw_to_cad' ? 12 : 1;
  if (sources.length < 1 || sources.length > cap) throw new Error(`当前方式可选择 ${cap === 1 ? '1 个' : '1–12 个'}输入文件。`);
  if (sources.some(f => typeof f !== 'string' || f.length > 4096 || !path.isAbsolute(f)
    || !sourceTypes[raw.module].includes(path.extname(f).slice(1).toLowerCase()))) throw new Error('文件类型与所选方向不符。');
  const pdf = path.extname(sources[0]).toLowerCase() === '.pdf';
  const photo = photoSource(sources[0]);
  if (pdf && (raw.mode !== 'models' || !Number.isInteger(raw.pdfPage) || raw.pdfPage < 1 || raw.pdfPage > 99999))
    throw new Error('PDF 建模需要模型协作和有效的物理页码。');
  if (photo && raw.mode !== 'models') throw new Error('照片建模需要模型协作。');
  const reviewDrawing = raw.reviewDrawing === true;
  if (reviewDrawing && (raw.module !== 'sw_to_cad' || raw.mode !== 'models'
    || path.extname(sources[0]).toLowerCase() !== '.sldprt')) throw new Error('请选择单个 SolidWorks 零件进行出图核验。');
  const output = raw.output || workspace.output || defaultOutput();
  if (typeof output !== 'string' || !path.isAbsolute(output)) throw new Error('请选择输出文件夹。');
  const notes = typeof raw.notes === 'string' ? raw.notes.slice(0, 6000).trim() : '';
  const attachmentKind = raw.mode === 'models' ? 'image' : raw.module === 'cad_to_sw' ? 'spec' : '';
  const attachment = attachmentKind ? raw[attachmentKind] : '';
  if (attachment && (typeof attachment !== 'string' || attachment.length > 4096 || !path.isAbsolute(attachment)
    || !attachmentTypes[attachmentKind].includes(path.extname(attachment).slice(1).toLowerCase()))) throw new Error('附件类型无效。');
  const inference = raw.mode === 'models' ? validateInference(raw.inference ?? { modelId: '', effort: 'default' }) : null;
  return { action: 'run', module: raw.module, mode: raw.mode, sources, output, notes,
    ...(pdf ? { pdfPage: raw.pdfPage } : {}),
    ...(reviewDrawing ? { reviewDrawing } : {}),
    ...(inference ? { inference } : {}),
    image: attachmentKind === 'image' ? attachment || '' : '', spec: attachmentKind === 'spec' ? attachment || '' : '' };
}

function previousRuns(parent) {
  const runs = [];
  for (let previous = parent; previous && runs.length < 4; previous = workspace.findJob(previous.continuedFrom)) {
    runs.push({ mode: previous.mode, status: previous.status, notes: previous.notes?.slice(0, 1500) || '',
      error: (previous.error || previous.results?.find(row => row.error)?.error || '').slice(0, 300),
      summaries: (previous.results?.[0]?.stages || []).slice(0, 6).map(stage => ({
        label: stage.label?.slice(0, 80) || '', summary: stage.summary?.slice(0, 350) || ''
      })) });
  }
  return runs.reverse();
}

async function startJob(raw) {
  if (closing || active) throw new Error('已有任务在运行，或工作台正在关闭。');
  const payload = jobInput(raw);
  if (raw.projectId && !workspace.findProject(raw.projectId)) throw new Error('该项目已移除，请重新选择任务所属项目。');
  const parent = raw.continuedFrom ? workspace.findJob(raw.continuedFrom) : null;
  if (raw.continuedFrom) {
    if (!parent || !['local', 'models'].includes(parent.mode) || parent.module !== payload.module
      || (parent.projectId || '') !== (raw.projectId || '') || parent.sources.length !== payload.sources.length
      || !payload.sources.every((file, index) => file === parent.sources[index]) || payload.pdfPage !== parent.pdfPage)
      throw new Error('无法沿用该任务，请重新打开原任务或新建任务。');
    for (const file of [...payload.sources, payload.image, payload.spec].filter(Boolean)) {
      if (!(await fs.stat(file).catch(() => null))?.isFile())
        throw new Error(`上次使用的文件「${path.basename(file)}」已移动或不可用，请重新选择。`);
    }
    if (closing || active) throw new Error('已有任务在运行，或工作台正在关闭。');
    if (payload.mode === 'models') {
      payload.priorRuns = previousRuns(parent);
      payload.priorCadReports = [];
      for (let job = parent, count = 0; job && count < 4; job = workspace.findJob(job.continuedFrom), count++) {
        const row = job.results?.[0];
        const report = row?.files?.find(file => typeof file === 'string'
          && (file === '执行报告.json' || file.endsWith('/执行报告.json')));
        if (row?.ok && row.folder && report && within(row.folder, path.resolve(row.folder, report)))
          payload.priorCadReports.push(path.resolve(row.folder, report));
      }
    }
  }
  const id = randomUUID();
  const title = path.basename(payload.sources[0]) + (payload.pdfPage ? ` · 第 ${payload.pdfPage} 页`
    : payload.sources.length > 1 ? ` 等 ${payload.sources.length} 个` : '');
  const job = { id, title, label: heading(payload.module), status: 'running', module: payload.module, mode: payload.mode,
    created: new Date().toISOString(), sources: payload.sources, output: payload.output, notes: payload.notes, log: [], results: [] };
  if (raw.projectId) job.projectId = raw.projectId;
  if (parent) job.continuedFrom = parent.id;
  if (payload.inference) job.inference = payload.inference;
  if (payload.pdfPage) job.pdfPage = payload.pdfPage;
  if (payload.reviewDrawing) job.reviewDrawing = true;
  if (payload.image || payload.spec) job.attachment = payload.image ? { kind: 'image', path: payload.image } : { kind: 'spec', path: payload.spec };
  const state = { job, cancelFile: null, requested: false, preview: null };
  active = state; // Set before creating temporary paths or waiting on I/O.
  workspace.record(job, payload.output);
  void finishJob(state, payload);
  return job;
}
function closeWhenIdle() {
  if (closing && !active && !chat.busy && win && !win.isDestroyed()) win.close();
}
async function finishJob(state, payload) {
  const { job } = state;
  let dir;
  try {
    await workspace.save();
    dir = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-agent-job-'));
    state.cancelFile = path.join(dir, 'stop');
    if (state.requested) await fs.writeFile(state.cancelFile, '', { flag: 'wx' });
    // Six work/review pairs can repeat twice after a return to an upstream stage.
    const drawing = payload.module === 'sw_to_cad';
    const reviewTime = payload.reviewDrawing ? 900_000 : drawing ? 225_000
      : (payload.pdfPage || photoSource(payload.sources[0])) ? 130_000 : 0;
    const perSource = payload.mode === 'local' ? 225_000 : (drawing ? 10_860_000 : 5_460_000) + reviewTime;
    const timeout = perSource * payload.sources.length + 15_000;
    const result = await engine({ ...payload, cancelFile: state.cancelFile }, { timeout, preview: item => setPreview(state, item), progress: item => {
      const step = { label: item.label, detail: item.detail, index: item.index, total: item.total, source: item.source };
      job.log = [...job.log, step].slice(-120);
      send('progress', { id: job.id, ...step });
    } });
    Object.assign(job, result);
  } catch (error) {
    job.status = state.requested ? 'cancelled' : 'failed';
    job.error = error.message;
  } finally {
    setPreview(state);
    if (dir) {
      await fs.unlink(state.cancelFile).catch(() => {});
      await fs.rmdir(dir).catch(() => {});
    }
    await workspace.save();
    active = null;
    send('finished', { job, warning: workspace.warning });
    cadWaiters.get(job.id)?.(job);
    cadWaiters.delete(job.id);
    notify(job.title, job.status === 'complete' && job.module === 'sw_to_cad'
      ? '出图审阅件已保存，尚未通过工程验收。'
      : { complete: '任务已完成。', partial: '任务部分完成。', cancelled: '任务已停止。' }[job.status] || job.error || '任务未完成。');
    closeWhenIdle();
  }
}
async function stopJob(id) {
  if (!active || active.job.id !== id) return false;
  const state = active;
  state.requested = true;
  if (state.cancelFile) await fs.writeFile(state.cancelFile, '', { flag: 'wx' }).catch(error => {
    if (error.code !== 'EEXIST' && error.code !== 'ENOENT') throw error;
  });
  state.job.status = 'stopping';
  return true;
}

async function chatFiles(id) {
  const job = workspace.findJob(id);
  if (job?.mode !== 'chat') throw new Error('找不到该对话。');
  const seen = new Map();
  for (const [index, message] of job.messages.entries()) for (const item of message.attachments || []) {
    if (!item.path || item.deleted || seen.has(item.path)) continue;
    seen.set(item.path, { path: item.path, name: item.name, kind: item.kind, source: item.source || '', note: item.note || '', message: index });
  }
  const files = [];
  for (const item of seen.values()) {
    try { const stat = await fs.stat(item.path); files.push({ ...item, size: stat.size, modified: stat.mtime.toISOString() }); }
    catch { files.push({ ...item, missing: true }); }
  }
  return { folder: conversationFolder(id), files };
}
async function chatFilePath(id, file) {
  if (typeof file !== 'string' || !path.isAbsolute(file)) throw new Error('文件路径无效。');
  const resolved = path.resolve(file);
  const staged = within(attachmentDirectory, resolved);
  if (!staged && (!workspace.findJob(id) || !within(conversationFolder(id), resolved))) throw new Error('该文件不属于此对话。');
  try { if (!(await fs.stat(resolved)).isFile()) throw new Error(); } catch { throw new Error('文件已被移动或删除。'); }
  return resolved;
}

async function resultPath({ id, index, file } = {}) {
  const job = workspace.history.find(j => j.id === id);
  const result = Number.isInteger(index) ? job?.results?.[index] : null;
  if (!result?.folder || typeof job.output !== 'string') throw new Error('没有可打开的产物。');
  const out = await fs.realpath(job.output);
  const folder = await fs.realpath(result.folder);
  if (folder === out || !within(out, folder) || !(await fs.stat(folder)).isDirectory()) throw new Error('产物目录不再可用。');
  if (file === undefined) return folder;
  if (typeof file !== 'string' || !result.files?.includes(file) || !allowedArtifacts.has(path.extname(file).toLowerCase()))
    throw new Error('该文件不在任务产物中。');
  const resolved = await fs.realpath(path.resolve(folder, file));
  if (!within(folder, resolved) || !(await fs.stat(resolved)).isFile()) throw new Error('产物文件已移动或不可用。');
  return resolved;
}

async function openLocal(file) {
  const message = await shell.openPath(file);
  if (message) throw new Error('Windows 无法打开此文件。请检查关联的软件。');
  return true;
}

async function sourcePath({ id, index, attachment } = {}) {
  const job = workspace.history.find(j => j.id === id);
  const source = attachment === true ? job?.attachment?.path : Number.isInteger(index) ? job?.sources?.[index] : null;
  const allowed = attachment === true ? attachmentTypes[job?.attachment?.kind] : sourceTypes[job?.module];
  if (!allowed || typeof source !== 'string' || !path.isAbsolute(source)) throw new Error('找不到任务来源文件。');
  const type = value => path.extname(value).slice(1).toLowerCase();
  try {
    const resolved = await fs.realpath(source);
    if (allowed.includes(type(source)) && allowed.includes(type(resolved)) && (await fs.stat(resolved)).isFile()) return resolved;
  } catch { /* The selected input may have been moved since the job ran. */ }
  throw new Error('任务来源文件已移动或不可用。');
}

function prepareIpc() {
  register('bootstrap', () => ({ version: app.getVersion(), output: workspace.output || defaultOutput(),
    history: workspace.history, projects: workspace.projects, warning: workspace.warning, preferences: workspace.preferences,
    cadPreview: active?.preview || null }));
  register('preferences-save', next => workspace.setPreferences(next));
  register('job-update', ({ id, ...patch } = {}) => {
    if (patch.archived && (active?.job.id === id || chat.isActive(id))) throw new Error('请先停止正在运行的任务或回复，再归档。');
    return workspace.update(id, patch);
  });
  register('job-delete', ids => {
    const list = Array.isArray(ids) ? ids : [ids];
    if (!list.length || list.some(id => typeof id !== 'string')) throw new Error('请选择要删除的记录。');
    if (list.some(id => active?.job.id === id || chat.isActive(id))) throw new Error('请先停止正在运行的任务或回复，再删除。');
    const folders = list.filter(id => workspace.findJob(id)?.mode === 'chat').map(conversationFolder);
    return workspace.remove(list).then(async result => {
      await Promise.all(folders.map(folder => fs.rm(folder, { recursive: true, force: true }).catch(() => {})));
      return result;
    });
  });
  register('chat-stop', id => chat.stop(id));
  register('chat-approve', ({ id, step, answer } = {}) => {
    if (!['allow', 'always', 'deny'].includes(answer)) throw new Error('无效的选择。');
    const done = approvals.get(`${id}:${step}`);
    if (!done) throw new Error('这个请求已经结束。');
    done(answer);
    return true;
  });
  register('copy-text', async text => {
    if (typeof text !== 'string' || text.length > 2_000_000) throw new Error('无法复制此内容。');
    await clipboard.writeText(text);
    return true;
  });
  register('clipboard-files', () => engine({ action: 'clipboard-files' }, { timeout: 8_000 }));
  register('chat-fork', async raw => {
    const copy = await chat.fork(raw);
    const source = conversationFolder(raw.id), target = conversationFolder(copy.id);
    // The branch gets its own copy of the files so deleting either conversation keeps the other intact.
    try { await fs.cp(source, target, { recursive: true, errorOnExist: false }); } catch (error) { if (error.code !== 'ENOENT') throw error; }
    for (const message of copy.messages) for (const item of message.attachments || [])
      if (item.path && within(source, item.path)) item.path = path.join(target, path.relative(source, item.path));
    await workspace.save();
    return copy;
  });
  register('chat-files', id => chatFiles(id));
  register('chat-file-action', async ({ id, file, action, name } = {}) => {
    const target = await chatFilePath(id, file);
    if (action === 'open') return openLocal(target);
    if (action === 'reveal') { shell.showItemInFolder(target); return true; }
    if (action === 'folder') return openLocal(path.dirname(target));
    const job = workspace.findJob(id);
    const linked = (job?.messages || []).flatMap(message => message.attachments || []).filter(item => item.path === target);
    if (action === 'delete') {
      await fs.rm(target, { force: true });
      for (const item of linked) { item.deleted = true; delete item.text; }
    } else if (action === 'rename') {
      const next = safeName(name);
      if (!next || next !== String(name).trim()) throw new Error('文件名不能包含 \\ / : * ? " < > | 等字符。');
      const renamed = path.join(path.dirname(target), next);
      if (renamed !== target) {
        try { await fs.access(renamed); throw new Error('同名文件已存在。'); } catch (error) { if (error.code !== 'ENOENT') throw error; }
        await fs.rename(target, renamed);
      }
      for (const item of linked) { item.path = renamed; item.name = next; }
    } else throw new Error('未知操作。');
    if (job) job.updated = new Date().toISOString();
    await workspace.save();
    return { job, files: await chatFiles(id) };
  });
  register('chat-file-bytes', async ({ id, file } = {}) => {
    const target = await chatFilePath(id, file);
    if ((await fs.stat(target)).size > 25_000_000) throw new Error('文件超过 25 MB，请在系统中打开。');
    return new Uint8Array(await fs.readFile(target));
  });
  register('chat-folder-open', async id => {
    const folder = conversationFolder(id);
    if (!workspace.findJob(id)) throw new Error('找不到该对话。');
    await fs.mkdir(folder, { recursive: true });
    return openLocal(folder);
  });
  register('chat-compact', raw => chat.compact(raw));
  register('job-export', async ({ id, format } = {}) => {
    const job = workspace.findJob(id);
    if (!job || !['md', 'json'].includes(format)) throw new Error('找不到可导出的记录。');
    const result = await dialog.showSaveDialog(win, { title: '导出记录', defaultPath: `${exportName(job.title)}.${format}`,
      filters: [format === 'md' ? { name: 'Markdown', extensions: ['md'] } : { name: 'JSON', extensions: ['json'] }] });
    if (result.canceled || !result.filePath) return null;
    const { streaming: _live, ...record } = job;
    await fs.writeFile(result.filePath, format === 'md' ? markdownExport(job) : JSON.stringify(record, null, 2), 'utf8');
    return { file: result.filePath };
  });
  register('chat-attach', async () => {
    const selection = await dialog.showOpenDialog(win, { title: '添加附件', properties: ['openFile', 'multiSelections'],
      filters: [{ name: '支持的文件', extensions: [...IMAGE_TYPES, ...DOCUMENT_TYPES, ...CAD_TYPES, ...TEXT_TYPES] },
        { name: '所有文件', extensions: ['*'] }] });
    return selection.canceled ? { files: [], errors: [] } : readAttachments(selection.filePaths);
  });
  register('chat-attach-paths', list => {
    if (!Array.isArray(list) || list.some(file => typeof file !== 'string' || file.length > 4096 || !path.isAbsolute(file)))
      throw new Error('无法读取拖入的文件。');
    return readAttachments(list);
  });
  register('chat-attach-bytes', async list => {
    // Screenshots pasted from the clipboard and files dragged from a browser have no path; keep a copy in app data.
    if (!Array.isArray(list) || list.length > ATTACH_LIMIT) throw new Error(`每次最多添加 ${ATTACH_LIMIT} 个附件。`);
    const files = [], errors = [];
    for (const item of list) {
      const name = typeof item?.name === 'string' && item.name.trim() ? path.basename(item.name).slice(0, 120) : '粘贴的图片.png';
      if (!(item?.bytes instanceof Uint8Array) || item.bytes.length > BYTES_LIMIT) { errors.push(`${name} 超过 25 MB 或无法读取。`); continue; }
      const file = await stageBytes(safeName(name), item.bytes);
      const result = await readAttachments([file]);
      files.push(...result.files); errors.push(...result.errors);
    }
    return { files, errors };
  });
  register('open-external', async url => {
    let parsed;
    try { parsed = new URL(url); } catch { throw new Error('链接无效。'); }
    if (!['https:', 'http:'].includes(parsed.protocol)) throw new Error('只能打开网页链接。');
    await shell.openExternal(parsed.href);
    return true;
  });
  register('project-add', async () => {
    const selection = await dialog.showOpenDialog(win, { title: '选择项目文件夹', properties: ['openDirectory', 'createDirectory'] });
    return selection.canceled ? null : workspace.addProject(selection.filePaths[0]);
  });
  register('project-remove', id => workspace.removeProject(id));
  register('chat-start', raw => {
    if (closing) throw new Error('工作台正在关闭。');
    const clean = { ...(raw && typeof raw === 'object' ? raw : {}) };
    delete clean.extraRoots;
    delete clean.assemblyPartsDir;
    delete clean.autoApproveAssembly;
    if (typeof clean.parentJobId === 'string' && clean.parentJobId) {
      const parent = workspace.findJob(clean.parentJobId);
      if (parent) {
        const inherited = [];
        if (typeof parent.output === 'string' && path.isAbsolute(parent.output)) inherited.push(parent.output);
        if (Array.isArray(parent.extraRoots)) inherited.push(...parent.extraRoots);
        if (inherited.length) clean.extraRoots = [...new Set(inherited)].slice(0, 6);
      } else {
        delete clean.parentJobId;
      }
    }
    return chat.start(clean);
  });
  register('theme', theme => {
    if (!['system', 'light', 'dark'].includes(theme)) throw new Error('未知的外观设置。');
    nativeTheme.themeSource = theme;
  });
  register('pick-sources', async ({ module, multiple, projectId } = {}) => {
    if (!Object.hasOwn(sourceTypes, module)) throw new Error('请选择有效的任务方向。');
    const project = workspace.findProject(projectId);
    const selection = await dialog.showOpenDialog(win, { title: '选择任务文件', properties: ['openFile', ...(multiple === true ? ['multiSelections'] : [])],
      ...(project ? { defaultPath: project.folder } : {}), filters: [{ name: heading(module), extensions: sourceTypes[module] }] });
    return selection.canceled ? [] : selection.filePaths;
  });
  register('source-bytes', async list => {
    if (!Array.isArray(list) || !list.length || list.length > 12 || list.some(item =>
      typeof item?.name !== 'string' || !Object.values(sourceTypes).some(types => types.includes(extension(safeName(item.name))))
      || !(item.bytes instanceof Uint8Array) || !item.bytes.length || item.bytes.length > BYTES_LIMIT)) {
      throw new Error('无法读取附加文件。请选择受支持的文件，每个文件最多 25 MB。');
    }
    const files = [];
    for (const item of list) files.push(await stageBytes(safeName(item.name), item.bytes));
    return files;
  });
  register('photo-preview', file => {
    if (typeof file !== 'string' || file.length > 4096 || !path.isAbsolute(file) || !photoSource(file))
      throw new Error('请选择支持的图纸图片。');
    return engine({ action: 'photo-preview', file });
  });
  register('pdf-page-preview', ({ file, page } = {}) => {
    if (typeof file !== 'string' || !path.isAbsolute(file) || path.extname(file).toLowerCase() !== '.pdf'
      || !Number.isInteger(page) || page < 1 || page > 99999) throw new Error('请选择 PDF 与有效页码。');
    return engine({ action: 'pdf-page-preview', file, page });
  });
  const splitDirs = new Set();
  register('pdf-split-all', async ({ file, output, maxAutoPages, pages } = {}) => {
    if (typeof file !== 'string' || !path.isAbsolute(file) || path.extname(file).toLowerCase() !== '.pdf')
      throw new Error('请选择有效的 PDF 文件。');
    const baseOut = (typeof output === 'string' && path.isAbsolute(output)) ? output : (workspace.output || defaultOutput());
    const stem = safeName(path.basename(file, path.extname(file)));
    const targetDir = path.join(baseOut, 'PDF自动拆分', stem);
    await fs.mkdir(targetDir, { recursive: true });
    const res = await engine({
      action: 'pdf-split-all',
      file,
      output: targetDir,
      ...(Number.isInteger(maxAutoPages) && maxAutoPages > 0 ? { maxAutoPages } : {}),
      ...(Array.isArray(pages) && pages.length ? { pages } : {})
    }, { timeout: 120_000 });
    if (res?.output_dir) {
      const real = await fs.realpath(res.output_dir).catch(() => res.output_dir);
      splitDirs.add(real);
    }
    return res;
  });
  register('pdf-inspect-sheets', ({ dir, files, inference, token, maxWorkers = 4, force = false } = {}) => {
    const validFiles = Array.isArray(files) && files.length && files.every(f => typeof f === 'string' && path.isAbsolute(f));
    if (!validFiles && (typeof dir !== 'string' || !path.isAbsolute(dir)))
      throw new Error('无效的图纸拆分目录。');
    const inf = inference ? validateInference(inference) : { modelId: '', effort: 'default' };
    return engine({
      action: 'pdf-inspect-sheets',
      ...(validFiles ? { files: files.slice(0, 32) } : { dir }),
      inference: inf,
      force: !!force,
      maxWorkers: Math.max(1, Math.min(6, Number(maxWorkers) || 4))
    }, {
      timeout: 300_000,
      timeoutMessage: '并行分类识图超时，请重试。',
      progress: item => send('pdf-scan-progress', { token, label: item.label, detail: item.detail })
    });
  });
  register('open-split-dir', async dir => {
    if (typeof dir !== 'string' || !path.isAbsolute(dir)) throw new Error('目录路径无效。');
    const real = await fs.realpath(dir).catch(() => { throw new Error('拆分目录不存在。'); });
    const baseOut = workspace.output || defaultOutput();
    if (!splitDirs.has(real) && !within(baseOut, real) && !within(defaultOutput(), real))
      throw new Error('只能打开当前任务输出目录下的拆分文件夹。');
    return openLocal(real);
  });
  register('start-parallel-parts', async (raw = {}) => {
    if (closing || active) throw new Error('已有任务在运行，或工作台正在关闭。');
    const tasks = Array.isArray(raw.tasks) ? raw.tasks : [];
    if (!tasks.length || tasks.length > 24) throw new Error('请选择 1 至 24 个单件图纸进行并行建模。');
    const cleaned = tasks.map(item => {
      if (!item || typeof item.source !== 'string' || !path.isAbsolute(item.source))
        throw new Error('并行建模任务包含无效的源文件路径。');
      return {
        source: item.source,
        page: Number.isInteger(item.page) && item.page >= 1 ? item.page : 1,
        ...(item.item_no ? { item_no: String(item.item_no).slice(0, 16) } : {}),
        ...(item.title ? { title: String(item.title).slice(0, 80) } : {}),
        ...(item.drawing_or_std ? { drawing_or_std: String(item.drawing_or_std).slice(0, 64) } : {}),
        ...(typeof item.is_standard === 'boolean' ? { is_standard: item.is_standard } : {}),
        ...(item.label ? { label: String(item.label).slice(0, 80) } : {}),
        ...(item.notes ? { notes: String(item.notes).slice(0, 2000) } : {})
      };
    });
    const baseOut = (typeof raw.output === 'string' && path.isAbsolute(raw.output)) ? raw.output : (workspace.output || defaultOutput());
    const batchName = safeName(raw.batchName || '并行零件建模');
    const stamp = new Date().toISOString().replace(/[-:T]/g, '').slice(0, 14);
    const outDir = path.join(baseOut, `${batchName}-${stamp}`);
    const inference = validateInference(raw.inference ?? { modelId: '', effort: 'default' });
    const assemblySheets = Array.isArray(raw.assemblySheets) ? raw.assemblySheets
      .filter(s => s && typeof s.file === 'string' && path.isAbsolute(s.file))
      .slice(0, 4)
      .map(s => ({
        file: s.file,
        page: Number.isInteger(s.page) && s.page >= 1 ? s.page : 1,
        title: String(s.title || '').slice(0, 120),
        scale: s.scale ? String(s.scale).slice(0, 32) : '',
        summary: String(s.summary || '').slice(0, 600),
        bom: Array.isArray(s.bom) ? s.bom.slice(0, 40) : [],
        assembly_relations: Array.isArray(s.assembly_relations) ? s.assembly_relations.slice(0, 24).map(x => String(x).slice(0, 200)) : []
      })) : [];
    const autoAssemble = raw.autoAssemble === true;
    const id = randomUUID();
    const job = {
      id,
      title: `${batchName} · 并行 ${cleaned.length} 件${autoAssemble ? ' + 自动装配' : ''}`,
      label: autoAssemble ? '并行建模与自动装配' : '并行零件建模',
      status: 'running',
      module: 'cad_to_sw',
      mode: 'models',
      created: new Date().toISOString(),
      sources: cleaned.map(t => t.source),
      taskSpecs: cleaned,
      output: outDir,
      notes: typeof raw.notes === 'string' ? raw.notes.slice(0, 2000) : '',
      inference,
      ...(autoAssemble ? { autoAssemble: true } : {}),
      ...(assemblySheets.length ? { assemblySheets } : {}),
      log: [],
      results: []
    };
    if (raw.projectId && workspace.findProject(raw.projectId)) job.projectId = raw.projectId;
    const state = { job, cancelFile: null, requested: false, preview: null };
    active = state;
    workspace.record(job, baseOut);
    void (async () => {
      let dir;
      let shouldAutoAssemble = false;
      try {
        await workspace.save();
        dir = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-agent-par-'));
        state.cancelFile = path.join(dir, 'stop');
        if (state.requested) await fs.writeFile(state.cancelFile, '', { flag: 'wx' });
        const summary = await engine({
          action: 'parallel-part-modeling',
          tasks: cleaned,
          output: outDir,
          inference,
          maxWorkers: Math.max(1, Math.min(6, Number(raw.maxWorkers) || 6)),
          cancelFile: state.cancelFile
        }, {
          timeout: Math.max(600_000, cleaned.length * 180_000),
          timeoutMessage: '并行零件建模超时，请检查 CAD 状态。',
          progress: item => {
            const step = { label: item.label, detail: item.detail };
            job.log = [...job.log, step].slice(-160);
            send('progress', { id: job.id, ...step });
          }
        });
        job.status = state.requested ? 'cancelled' : summary.ok ? 'complete' : summary.succeeded > 0 ? 'partial' : 'failed';
        job.results = (summary.results || []).map(r => ({
          ok: r.ok,
          source: r.label || path.basename(r.source),
          folder: r.folder || outDir,
          files: r.part_file ? ['CAD产物/可编辑零件.SLDPRT', '执行报告.json', '建模执行记录.json'] : [],
          state: r.stage,
          coverage: r.coverage,
          questions: r.questions || [],
          error: r.error || undefined
        }));
        job.total = summary.total;
        job.completed = summary.succeeded;
        const failedLabels = (summary.results || []).filter(r => !r.ok).map(r => r.label || path.basename(r.source || '')).filter(Boolean);
        shouldAutoAssemble = autoAssemble && !state.requested && (summary.succeeded || 0) > 0 && failedLabels.length === 0;
        if (shouldAutoAssemble) {
          const step = { label: '自动衔接总装配', detail: `全部 ${summary.succeeded}/${summary.total} 件建模完成，正在自动启动 SolidWorks 原生总装配…` };
          job.log = [...job.log, step].slice(-160);
          send('progress', { id: job.id, ...step });
        } else if (autoAssemble && !state.requested && failedLabels.length > 0) {
          const step = {
            label: '存在失败件，已暂停自动装配',
            detail: `以下 ${failedLabels.length} 个零件未完成建模（${failedLabels.slice(0, 6).join('、')}），为避免缺件导致错装，已暂停自动总装配；请先修复失败件后再点击「一键分阶段总装配」。`
          };
          job.log = [...job.log, step].slice(-160);
          send('progress', { id: job.id, ...step });
        }
      } catch (error) {
        job.status = state.requested ? 'cancelled' : 'failed';
        job.error = error.message;
      } finally {
        if (dir) {
          await fs.unlink(state.cancelFile).catch(() => {});
          await fs.rmdir(dir).catch(() => {});
        }
        await workspace.save();
        active = null;
        send('finished', { job, warning: workspace.warning });
        if (shouldAutoAssemble && !closing) {
          try {
            const asmJob = await startAssemblyAgentJob({
              jobId: job.id,
              inference,
              autoApprove: true
            });
            send('assembly-auto-started', { job: asmJob, sourceJobId: job.id });
            notify(job.title, `建模完成（${job.completed}/${job.total}），已自动进入 SolidWorks 总装配。`);
          } catch (asmErr) {
            const failStep = { label: '自动装配未启动', detail: asmErr.message || String(asmErr) };
            job.log = [...job.log, failStep].slice(-160);
            await workspace.save();
            send('finished', { job, warning: asmErr.message || '自动装配启动失败，可手动点击「一键智能体总装配」。' });
          }
        } else {
          notify(job.title, job.status === 'complete' ? `全部 ${job.completed}/${job.total} 件并行建模完成。`
            : job.status === 'partial' ? `并行建模完成 ${job.completed}/${job.total} 件，有部分零件待复核。`
            : job.error || '并行建模未完成。');
        }
        closeWhenIdle();
      }
    })();
    return job;
  });
  register('retry-failed-parts', async (raw = {}) => {
    if (closing || active) throw new Error('已有任务在运行，或工作台正在关闭。');
    const job = workspace.findJob(raw.jobId);
    if (!job || !job.output || !path.isAbsolute(job.output)) throw new Error('找不到可补跑的并行建模任务。');
    const results = Array.isArray(job.results) ? job.results : [];
    const failedRows = results.filter(r => r && !r.ok && r.kind !== 'staged_assembly');
    if (!failedRows.length) throw new Error('当前任务没有失败零件需要补跑。');
    const specs = Array.isArray(job.taskSpecs) && job.taskSpecs.length ? job.taskSpecs : [];
    const retryTasks = [];
    for (const row of failedRows) {
      let spec = specs.find(t => (t.label && t.label === row.source) || path.basename(t.source || '') === row.source);
      if (!spec) {
        const idx = results.indexOf(row);
        if (idx >= 0 && specs[idx]) spec = specs[idx];
        else if (idx >= 0 && Array.isArray(job.sources) && typeof job.sources[idx] === 'string' && path.isAbsolute(job.sources[idx])) {
          spec = { source: job.sources[idx], page: 1, label: row.source };
        }
      }
      if (spec && typeof spec.source === 'string' && path.isAbsolute(spec.source)) retryTasks.push(spec);
    }
    if (!retryTasks.length) throw new Error('未找到失败零件的原始图纸路径，请重新发起任务。');
    const inference = raw.inference?.modelId ? validateInference(raw.inference)
      : (job.inference ? validateInference(job.inference) : { modelId: '', effort: 'default' });
    job.status = 'running';
    job.updated = new Date().toISOString();
    delete job.error;
    const startStep = { label: '补跑失败零件', detail: `仅重跑 ${retryTasks.length} 个未完成零件（${retryTasks.map(t => t.label || path.basename(t.source)).join('、')}），保留其余已完成模型` };
    job.log = [...(job.log || []), startStep].slice(-200);
    const state = { job, cancelFile: null, requested: false, preview: null };
    active = state;
    workspace.record(job, path.dirname(job.output));
    send('progress', { id: job.id, ...startStep });
    void (async () => {
      let dir;
      let shouldAutoAssemble = false;
      try {
        await workspace.save();
        dir = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-agent-retry-'));
        state.cancelFile = path.join(dir, 'stop');
        if (state.requested) await fs.writeFile(state.cancelFile, '', { flag: 'wx' });
        const summary = await engine({
          action: 'parallel-part-modeling',
          tasks: retryTasks,
          output: job.output,
          inference,
          maxWorkers: Math.max(1, Math.min(6, retryTasks.length)),
          preserveExisting: true,
          cancelFile: state.cancelFile
        }, {
          timeout: Math.max(480_000, retryTasks.length * 180_000),
          timeoutMessage: '补跑失败零件超时，请检查 CAD 状态。',
          progress: item => {
            const step = { label: item.label, detail: item.detail };
            job.log = [...(job.log || []), step].slice(-200);
            send('progress', { id: job.id, ...step });
          }
        });
        const mergedResults = (summary.results || []).map(r => ({
          ok: r.ok,
          source: r.label || path.basename(r.source || ''),
          folder: r.folder || job.output,
          files: r.part_file ? ['CAD产物/可编辑零件.SLDPRT', '执行报告.json', '建模执行记录.json'] : [],
          state: r.stage,
          coverage: r.coverage,
          questions: r.questions || [],
          error: r.error || undefined
        }));
        if (mergedResults.length >= (job.total || 0)) {
          job.results = mergedResults;
          job.total = summary.total;
          job.completed = summary.succeeded;
        } else {
          const bySource = new Map(mergedResults.map(r => [r.source, r]));
          job.results = results.map(old => bySource.get(old.source) || old);
          job.completed = job.results.filter(r => r.ok && r.kind !== 'staged_assembly').length;
          job.total = job.results.filter(r => r.kind !== 'staged_assembly').length;
        }
        const failedLabels = job.results.filter(r => !r.ok && r.kind !== 'staged_assembly').map(r => r.source).filter(Boolean);
        job.status = state.requested ? 'cancelled' : failedLabels.length === 0 ? 'complete' : job.completed > 0 ? 'partial' : 'failed';
        job.updated = new Date().toISOString();
        shouldAutoAssemble = job.autoAssemble === true && !state.requested && job.completed > 0 && failedLabels.length === 0;
        if (shouldAutoAssemble) {
          const step = { label: '自动衔接总装配', detail: `全部 ${job.completed}/${job.total} 件已补齐，正在自动启动 SolidWorks 原生总装配…` };
          job.log = [...(job.log || []), step].slice(-200);
          send('progress', { id: job.id, ...step });
        }
      } catch (error) {
        job.status = state.requested ? 'cancelled' : 'partial';
        job.error = error.message;
        job.updated = new Date().toISOString();
      } finally {
        if (dir) {
          await fs.unlink(state.cancelFile).catch(() => {});
          await fs.rmdir(dir).catch(() => {});
        }
        await workspace.save();
        active = null;
        send('finished', { job, warning: workspace.warning });
        if (shouldAutoAssemble && !closing) {
          try {
            const asmJob = await startAssemblyAgentJob({
              jobId: job.id,
              inference,
              autoApprove: true
            });
            send('assembly-auto-started', { job: asmJob, sourceJobId: job.id });
            notify(job.title, `失败件已补齐（${job.completed}/${job.total}），已自动进入 SolidWorks 总装配。`);
          } catch (asmErr) {
            const failStep = { label: '自动装配未启动', detail: asmErr.message || String(asmErr) };
            job.log = [...(job.log || []), failStep].slice(-200);
            await workspace.save();
            send('finished', { job, warning: asmErr.message || '自动装配启动失败，可手动点击「一键分阶段总装配」。' });
          }
        }
        closeWhenIdle();
      }
    })();
    return job;
  });
  register('open-job-output', async id => {
    const job = workspace.findJob(id);
    if (!job?.output || typeof job.output !== 'string' || !path.isAbsolute(job.output))
      throw new Error('该任务暂无可打开的输出目录。');
    const real = await fs.realpath(job.output).catch(() => { throw new Error('任务输出目录不存在。'); });
    return openLocal(real);
  });
  async function startAssemblyAgentJob(raw = {}) {
    if (active) throw new Error('已有任务在运行，请等待完成或先停止后再启动分阶段总装配。');
    const srcJob = raw.jobId ? workspace.findJob(raw.jobId) : null;
    const rawDir = (typeof raw.partsDir === 'string' && path.isAbsolute(raw.partsDir))
      ? raw.partsDir
      : (srcJob?.output && path.isAbsolute(srcJob.output) ? srcJob.output : '');
    if (!rawDir) throw new Error('请选择已建模零件的输出目录。');
    const partsDir = await fs.realpath(rawDir).catch(() => { throw new Error('指定的零件输出目录不存在。'); });

    // Gather assembly drawing sheets from caller, source job, or sibling 图纸索引.json
    let sheets = Array.isArray(raw.assemblySheets) && raw.assemblySheets.length
      ? raw.assemblySheets
      : (Array.isArray(srcJob?.assemblySheets) ? srcJob.assemblySheets : []);
    if (!sheets.length && srcJob?.sources?.length && typeof srcJob.sources[0] === 'string') {
      const idxPath = path.join(path.dirname(srcJob.sources[0]), '图纸索引.json');
      try {
        const idx = JSON.parse(await fs.readFile(idxPath, 'utf8'));
        if (Array.isArray(idx?.assembly_sheets) && idx.assembly_sheets.length) sheets = idx.assembly_sheets;
      } catch { /* No saved sheet index next to split sources. */ }
    }
    sheets = sheets.filter(s => s && typeof s.file === 'string' && path.isAbsolute(s.file)).slice(0, 4);

    // Resolve an active model and cap reasoning effort so each small batch finishes in ~10–25s
    let inference = raw.inference?.modelId ? validateInference(raw.inference)
      : (srcJob?.inference?.modelId ? validateInference(srcJob.inference) : { modelId: '', effort: 'default' });
    const snap = await engine({ action: 'settings-read' }, { timeout: 12_000 }).catch(() => null);
    const profiles = Array.isArray(snap?.profiles) ? snap.profiles : [];
    let chosenProfile = profiles.find(p => p.id === inference.modelId) || null;
    if (!inference.modelId) {
      chosenProfile = profiles.find(p => p.details?.vision) || profiles[0] || null;
      if (!chosenProfile) throw new Error('尚未配置模型连接，请先在「设置 → 模型」中添加模型后再启动总装配。');
      inference = { modelId: chosenProfile.id, effort: inference.effort || 'default' };
    }
    if (['max', 'xhigh', 'high'].includes(inference.effort)) {
      const opts = Array.isArray(chosenProfile?.reasoningOptions) ? chosenProfile.reasoningOptions : [];
      const capped = opts.includes('medium') ? 'medium' : opts.includes('low') ? 'low' : 'default';
      inference = { modelId: inference.modelId, effort: capped };
    }

    const outAsmDir = path.join(partsDir, '装配交付');
    const baseName = srcJob ? srcJob.title.replace(/\s*·\s*(并行|分阶段).*$/, '') : path.basename(partsDir);
    const baseTitle = (typeof raw.title === 'string' && raw.title.trim())
      ? raw.title.trim()
      : `${baseName} · 分阶段总装配`;
    const followNotes = typeof raw.notes === 'string' ? raw.notes.trim().slice(0, 2000) : '';
    const reuseInPlace = !!srcJob && srcJob.mode !== 'chat';

    let job;
    if (reuseInPlace) {
      job = srcJob;
      job.status = 'running';
      job.updated = new Date().toISOString();
      delete job.error;
      job.assemblyPartsDir = partsDir;
      job.assemblyOutput = outAsmDir;
      job.inference = inference;
      if (sheets.length) job.assemblySheets = sheets;
      if (!Array.isArray(job.log)) job.log = [];
      if (!Array.isArray(job.results)) job.results = [];
      const startStep = {
        label: raw.resume ? '继续分阶段总装配' : '启动分阶段总装配',
        detail: followNotes ? `补充要求：${followNotes}` : `基于 ${partsDir} 执行 5 阶段分批总装配`
      };
      job.log = [...job.log, startStep].slice(-200);
      send('progress', { id: job.id, ...startStep });
    } else {
      const id = randomUUID();
      job = {
        id,
        title: baseTitle,
        label: '分阶段分批次总装配',
        status: 'running',
        module: 'cad_to_sw',
        mode: 'models',
        created: new Date().toISOString(),
        updated: new Date().toISOString(),
        sources: sheets.length ? sheets.map(s => s.file) : [partsDir],
        output: partsDir,
        assemblyPartsDir: partsDir,
        assemblyOutput: outAsmDir,
        notes: followNotes || '5 阶段分批装配：架构分批 → 逐批 3~5 件定位（共享缓存）→ 清单预检 → SolidWorks 原生总装与干涉检测 → 碰撞局部微调',
        inference,
        ...(sheets.length ? { assemblySheets: sheets } : {}),
        log: [],
        results: []
      };
      if (raw.projectId && workspace.findProject(raw.projectId)) job.projectId = raw.projectId;
    }

    const state = { job, cancelFile: null, requested: false, preview: null };
    active = state;
    workspace.record(job, partsDir);

    void (async () => {
      let dir;
      try {
        await workspace.save();
        dir = await fs.mkdtemp(path.join(os.tmpdir(), 'mech-agent-asm-'));
        state.cancelFile = path.join(dir, 'stop');
        if (state.requested) await fs.writeFile(state.cancelFile, '', { flag: 'wx' });
        const summary = await engine({
          action: 'staged-assembly',
          partsDir,
          output: outAsmDir,
          inference,
          assemblySheets: sheets,
          assemblyName: baseName,
          notes: followNotes,
          resume: raw.resume === true,
          cancelFile: state.cancelFile
        }, {
          timeout: 1_200_000,
          timeoutMessage: '分阶段总装配超时，请检查模型接口或 SolidWorks 弹窗。',
          progress: item => {
            const step = { label: item.label, detail: item.detail };
            job.log = [...job.log, step].slice(-200);
            send('progress', { id: job.id, ...step });
          }
        });
        const files = [];
        for (const p of [summary.sldasm, summary.stp, summary.preview_front_bmp, summary.preview_bmp, summary.manifest_path, path.join(outAsmDir, '分阶段装配汇总.json')]) {
          if (typeof p === 'string' && p) files.push(path.relative(outAsmDir, p));
        }
        const isum = summary.interference_summary || {};
        const unexpected = Number(isum.unexpected_count || 0);
        const expectedThread = Number(isum.expected_thread_count || 0);
        const envMm = summary.reopened_bounding_box?.envelope_mm;
        const cachePct = summary.cache_stats?.hit_rate_pct ?? 0;
        const stages = [
          {
            role: 'plan',
            label: `分阶段总装配 · ${summary.batch_count || 0} 批次 / ${summary.instance_count || 0} 实例`,
            summary: `总包络 ${envMm ? JSON.stringify(envMm) + ' mm' : '已核验'}；干涉检测：螺纹副预期啮合 ${expectedThread} 处，非预期碰撞 ${unexpected} 处；缓存命中率 ${cachePct}%；耗时 ${summary.elapsed_seconds}s；已同步到 ${path.join(partsDir, '模型')}`
          }
        ];
        const asmResult = {
          ok: true,
          kind: 'staged_assembly',
          source: `${summary.assembly_name || baseName}（总装配体）`,
          folder: outAsmDir,
          files,
          state: 'cad_complete',
          coverage: unexpected === 0 ? 'assembly_zero_collision' : 'assembly_with_collisions',
          stages,
          questions: unexpected > 0
            ? (isum.unexpected_interferences || []).slice(0, 6).map(r => `非预期碰撞：${(r.components || []).join(' ↔ ')}（${r.volume_mm3} mm³）`)
            : []
        };
        const keptResults = (job.results || []).filter(r => r?.kind !== 'staged_assembly');
        job.results = [asmResult, ...keptResults];
        job.status = state.requested ? 'cancelled' : 'complete';
        job.updated = new Date().toISOString();
        if (!reuseInPlace) {
          job.total = summary.batch_count || 1;
          job.completed = summary.batch_count || 1;
        }
      } catch (error) {
        job.status = state.requested ? 'cancelled' : 'failed';
        job.error = error.message;
        job.updated = new Date().toISOString();
      } finally {
        if (dir) {
          await fs.unlink(state.cancelFile).catch(() => {});
          await fs.rmdir(dir).catch(() => {});
        }
        await workspace.save();
        active = null;
        send('finished', { job, warning: workspace.warning });
        notify(job.title, job.status === 'complete'
          ? `分阶段总装配完成（${outAsmDir}）。`
          : job.error || '分阶段总装配未完成。');
        closeWhenIdle();
      }
    })();
    return job;
  }
  register('start-assembly-agent', raw => startAssemblyAgentJob(raw));
  register('pick-attachment', async kind => {
    if (!['image', 'spec'].includes(kind)) throw new Error('附件类型无效。');
    const selection = await dialog.showOpenDialog(win, { properties: ['openFile'],
      filters: [{ name: kind === 'image' ? '参考图' : '已核对方案', extensions: kind === 'image' ? ['png', 'jpg', 'jpeg'] : ['json'] }] });
    return selection.canceled ? '' : selection.filePaths[0];
  });
  register('pick-output', async () => {
    const result = await dialog.showOpenDialog(win, { title: '选择输出文件夹', properties: ['openDirectory', 'createDirectory'] });
    return result.canceled ? '' : result.filePaths[0];
  });
  register('cad-status', () => engine({ action: 'cad-status' }, { timeout: 12_000 }));
  register('cad-launch', request => engine(typeof request === 'string'
    ? { action: 'cad-launch', name: request }
    : { action: 'cad-launch', name: request?.name, installationId: request?.installationId }));
  register('cad-windows', ({ force } = {}) => listCadWindows(force === true));
  register('cad-window-restore', async hwnd => {
    if (!Number.isSafeInteger(hwnd) || hwnd <= 0) throw new Error('无效的窗口句柄。');
    await engine({ action: 'cad-window-restore', hwnd }, { timeout: 6_000 });
    await new Promise(resolve => setTimeout(resolve, 420));
    return listCadWindows(true);
  });
  register('cad-minimized-frame', appName => {
    if (!['SolidWorks', 'AutoCAD'].includes(appName)) return { jpeg: null };
    if (active) return { jpeg: null, busy: true };
    return engine({ action: 'cad-minimized-frame', app: appName }, { timeout: 8_000 }).catch(() => ({ jpeg: null }));
  });
  register('cad-preview-select', sourceId => {
    if (sourceId === '' || sourceId === null || sourceId === undefined) {
      previewSourceId = '';
      return '';
    }
    if (typeof sourceId !== 'string' || !/^window:\d+:\d+$/.test(sourceId))
      throw new Error('无效的 CAD 窗口标识。');
    previewSourceId = sourceId;
    return previewSourceId;
  });
  register('open-output-root', async () => {
    const root = workspace.output || defaultOutput();
    await fs.mkdir(root, { recursive: true });
    return openLocal(root);
  });
  register('drawing-templates-read', () => queuesSettings({ action: 'drawing-templates-read' }));
  register('drawing-template-import', async slot => {
    if (!templateSlots.has(slot)) throw new Error('请选择正确的纸幅。');
    if (active) throw new Error('请等本地 CAD 任务结束后再导入模板。');
    const result = await dialog.showOpenDialog(win, { title: `导入 ${slot.toUpperCase()} 出图模板`,
      properties: ['openFile'], filters: [{ name: 'AutoCAD 图框', extensions: ['dwg'] }] });
    if (result.canceled) return null;
    const file = result.filePaths[0];
    if (!file || !path.isAbsolute(file) || path.extname(file).toLowerCase() !== '.dwg') throw new Error('请选择 DWG 文件。');
    return queuesSettings({ action: 'drawing-template-import', slot, file }, 65_000);
  });
  register('drawing-template-clear', slot => {
    if (!templateSlots.has(slot)) throw new Error('请选择正确的纸幅。');
    return queuesSettings({ action: 'drawing-template-clear', slot });
  });
  register('settings-read', () => queuesSettings({ action: 'settings-read' }));
  register('providers-save', raw => queuesSettings({ ...raw, action: 'providers-save' }));
  register('providers-delete', current => queuesSettings({ action: 'providers-delete', current }));
  register('providers-discover', raw => engine({ ...raw, action: 'providers-discover' }, { timeout: 32_000 }));
  register('settings-save', raw => queuesSettings({ ...raw, action: 'settings-save' }));
  register('settings-delete', id => queuesSettings({ action: 'settings-delete', id }));
  register('settings-test', id => engine({ action: 'settings-test', id }, { timeout: 35_000 }));
  register('routes-save', raw => queuesSettings({ ...raw, action: 'routes-save' }));
  register('start', startJob);
  register('stop', stopJob);
  register('open-result', async arg => openLocal(await resultPath(arg)));
  register('open-source', async arg => openLocal(await sourcePath(arg)));
  register('artifact-text', async arg => {
    const file = await resultPath(arg);
    if (path.extname(file).toLowerCase() !== '.json' || (await fs.stat(file)).size > 2_000_000)
      throw new Error('仅支持预览 2 MB 内的 JSON。可用系统应用打开原件。');
    return fs.readFile(file, 'utf8');
  });
  register('pdf-bytes', async arg => {
    const file = await resultPath(arg);
    if (path.extname(file).toLowerCase() !== '.pdf' || (await fs.stat(file)).size > 18_000_000)
      throw new Error('仅支持预览 18 MB 内的 PDF。可用系统应用打开原件。');
    return new Uint8Array(await fs.readFile(file));
  });
}

function titleBarOverlay() {
  const dark = nativeTheme.shouldUseDarkColors;
  return { height: 33, color: dark ? '#22292b' : '#f0f7f7', symbolColor: dark ? '#eff3f3' : '#293637' };
}
const windowIcon = path.join(__dirname, 'assets', process.platform === 'win32' ? 'mark.ico' : 'mark.png');
function createWindow() {
  win = new BrowserWindow({ width: 1440, height: 860, minWidth: 760, minHeight: 610,
    backgroundColor: nativeTheme.shouldUseDarkColors ? '#191d1e' : '#ffffff', title: appName,
    icon: windowIcon, titleBarStyle: 'hidden', titleBarOverlay: titleBarOverlay(),
    webPreferences: { preload: path.join(__dirname, 'preload.cjs'), sandbox: true, contextIsolation: true,
      nodeIntegration: false, webviewTag: false, spellcheck: false }
  });
  // Tell the Windows taskbar which icon belongs to this identity; otherwise it may reuse a cached Electron icon.
  if (process.platform === 'win32') win.setAppDetails({ appId: taskbarAppId, appIconPath: app.isPackaged ? process.execPath : windowIcon,
    appIconIndex: 0, relaunchDisplayName: appName });
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  win.webContents.on('will-navigate', event => event.preventDefault());
  allowCadPreview(win);
  win.on('close', ev => {
    if (!active && !chat.busy) return;
    ev.preventDefault();
    if (closing) return;
    closing = true;
    if (active) void stopJob(active.job.id).catch(() => { closing = false; });
    chat.abort();
    send('closing', null);
  });
  win.on('closed', () => { win = null; });
  win.loadURL(origin + 'index.html');
}

if (canStart) {
  app.on('second-instance', () => { if (win) { if (win.isMinimized()) win.restore(); win.focus(); } });
  app.on('window-all-closed', () => app.quit());
  nativeTheme.on('updated', () => { if (win && !win.isDestroyed()) win.setTitleBarOverlay(titleBarOverlay()); });
  app.whenReady().then(async () => {
    protocol.handle('mech', async req => {
      try {
        const url = new URL(req.url);
        if (url.hostname !== 'app' || req.method !== 'GET') return new Response(null, { status: 404 });
        const pathname = decodeURIComponent(url.pathname).replace(/^\/+/, '');
        const file = path.resolve(renderer, pathname || 'index.html');
        const type = mime[path.extname(file)];
        if (!type || !within(renderer, file)) return new Response(null, { status: 404 });
        return new Response(await fs.readFile(file), { headers: { 'Content-Type': type, 'X-Content-Type-Options': 'nosniff' } });
      } catch { return new Response(null, { status: 404 }); }
    });
    await workspace.load();
    await fs.rm(attachmentDirectory, { recursive: true, force: true }).catch(() => {});
    prepareIpc();
    createWindow();
  });
}
