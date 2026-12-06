'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

// Old builds kept 70 records and silently dropped the rest. Pinned records are never evicted;
// archived records go first once the store is full.
const HISTORY_LIMIT = 600;
const TITLE_LIMIT = 80;
const INSTRUCTION_LIMIT = 20_000;
const projectKey = folder => path.resolve(folder).toLowerCase();
const running = job => job.status === 'running' || job.status === 'stopping';
const defaults = () => ({ instructions: '', stream: true, autoCompact: true, notify: true, agentTools: true });

function cleanTitle(value) {
  if (typeof value !== 'string') throw new Error('请输入标题。');
  const title = value.replace(/\s+/g, ' ').trim();
  if (!title || [...title].length > TITLE_LIMIT || /[\u0000-\u001f\u007f]/.test(title)) throw new Error(`标题须为 1 至 ${TITLE_LIMIT} 个字符。`);
  return title;
}

function createWorkspaceStore(file) {
  let projects = [], history = [], output, warning = '', preferences = defaults();
  let readable = true;
  let writes = Promise.resolve();
  const findProject = id => projects.find(project => project.id === id);
  const findJob = id => history.find(job => job.id === id);

  function trim(list) {
    if (list.length <= HISTORY_LIMIT) return list;
    const keep = new Set(list.map(job => job.id));
    // Evict from the oldest end: archived first, then anything that is not pinned or running.
    for (const pass of [job => job.archived, () => true]) {
      for (let i = list.length - 1; i >= 0 && keep.size > HISTORY_LIMIT; i--) {
        const job = list[i];
        if (keep.has(job.id) && !job.pinned && !running(job) && pass(job)) keep.delete(job.id);
      }
    }
    return list.filter(job => keep.has(job.id));
  }

  async function load() {
    try {
      const data = JSON.parse(await fs.readFile(file, 'utf8'));
      if (!Array.isArray(data?.jobs)) throw new Error('invalid jobs');
      const seen = new Set();
      for (const project of Array.isArray(data.projects) ? data.projects : []) {
        if (typeof project?.id !== 'string' || typeof project.name !== 'string'
            || typeof project.folder !== 'string' || !path.isAbsolute(project.folder)) continue;
        const key = projectKey(project.folder);
        if (!seen.has(key) && !findProject(project.id)) { projects.push(project); seen.add(key); }
      }
      history = trim(data.jobs.filter(job => job && typeof job.id === 'string' && Array.isArray(job.sources)
        && (job.mode !== 'chat' || Array.isArray(job.messages))).map(job => {
        if (!findProject(job.projectId)) delete job.projectId;
        if (!running(job)) return job;
        return { ...job, status: 'interrupted', error: job.mode === 'chat'
          ? '上一次回复中断了，可以重新发送。' : '上次运行中断，请重新提交。' };
      }));
      if (typeof data.output === 'string' && path.isAbsolute(data.output)) output = data.output;
      if (data.preferences && typeof data.preferences === 'object') setPreferences(data.preferences, false);
    } catch (error) {
      if (error.code === 'ENOENT') return;
      readable = false;
      warning = '无法读取项目和历史记录。为保留原有记录，本次更改仅在当前窗口有效。';
    }
  }

  function save() {
    if (!readable) return Promise.resolve();
    // Read the current state in the queue so a project change and a job completion cannot overwrite each other.
    writes = writes.then(async () => {
      const temp = `${file}.${randomUUID()}.tmp`;
      try {
        await fs.mkdir(path.dirname(file), { recursive: true });
        await fs.writeFile(temp, JSON.stringify({ jobs: history, projects, output, preferences }), { flag: 'wx' });
        await fs.rename(temp, file);
        warning = '';
      } catch {
        warning = '无法保存项目和历史记录。请检查应用数据目录。';
      } finally { await fs.unlink(temp).catch(() => {}); }
    });
    return writes;
  }

  function record(job, destination) {
    history = trim([job, ...history.filter(row => row.id !== job.id)]);
    if (destination) output = destination;
  }

  async function update(id, patch = {}) {
    const job = findJob(id);
    if (!job) throw new Error('找不到该记录，请刷新后重试。');
    if (!patch || typeof patch !== 'object') throw new Error('无效的修改。');
    const changes = {};
    if (patch.title !== undefined) changes.title = cleanTitle(patch.title);
    for (const key of ['pinned', 'archived']) {
      if (patch[key] === undefined) continue;
      if (typeof patch[key] !== 'boolean') throw new Error('无效的修改。');
      changes[key] = patch[key];
    }
    if (changes.archived && running(job)) throw new Error('请先停止正在运行的任务或回复，再归档。');
    if (changes.title !== undefined) { job.title = changes.title; job.renamed = true; }
    const now = new Date().toISOString();
    for (const key of ['pinned', 'archived']) {
      if (changes[key] === undefined) continue;
      if (changes[key]) { job[key] = true; job[`${key}At`] = now; }
      else { delete job[key]; delete job[`${key}At`]; }
    }
    // Archiving releases the pin, like Codex and DeepSeek Harness; unarchiving does not restore it.
    if (changes.archived) { delete job.pinned; delete job.pinnedAt; }
    await save();
    return { job, warning };
  }

  async function remove(ids) {
    const targets = new Set(Array.isArray(ids) ? ids : [ids]);
    const busy = history.find(job => targets.has(job.id) && running(job));
    if (busy) throw new Error('请先停止正在运行的任务或回复，再删除。');
    const before = history.length;
    history = history.filter(job => !targets.has(job.id));
    if (history.length === before) throw new Error('找不到该记录，请刷新后重试。');
    await save();
    return { removed: before - history.length, warning };
  }

  function setPreferences(next, persist = true) {
    if (!next || typeof next !== 'object') throw new Error('无效的设置。');
    const value = { ...preferences };
    if (next.instructions !== undefined) {
      if (typeof next.instructions !== 'string' || next.instructions.length > INSTRUCTION_LIMIT || next.instructions.includes('\0'))
        throw new Error(`长期指令最多 ${INSTRUCTION_LIMIT} 个字符。`);
      value.instructions = next.instructions;
    }
    for (const key of ['stream', 'autoCompact', 'notify', 'agentTools']) {
      if (next[key] === undefined) continue;
      if (typeof next[key] !== 'boolean') throw new Error('无效的设置。');
      value[key] = next[key];
    }
    preferences = value;
    return persist ? save().then(() => ({ preferences, warning })) : undefined;
  }

  async function addProject(folder) {
    let resolved;
    try {
      if (typeof folder !== 'string' || !path.isAbsolute(folder)) throw new Error();
      resolved = await fs.realpath(folder);
      if (!(await fs.stat(resolved)).isDirectory()) throw new Error();
    } catch { throw new Error('无法打开项目文件夹，请选择可访问的本地文件夹。'); }
    const key = projectKey(resolved);
    const existing = projects.find(project => projectKey(project.folder) === key);
    if (existing) return { project: existing, projects, added: false, warning };
    const project = { id: randomUUID(), name: path.basename(resolved) || resolved, folder: resolved };
    projects = [project, ...projects];
    await save();
    return { project, projects, added: true, warning };
  }

  async function removeProject(id) {
    if (!findProject(id)) throw new Error('找不到该项目，请刷新后重试。');
    projects = projects.filter(project => project.id !== id);
    // The CAD executor keeps the same job object until it finishes, including during project removal.
    for (const job of history) if (job.projectId === id) delete job.projectId;
    await save();
    return { projects, warning };
  }

  return { load, save, record, update, remove, findJob, findProject, addProject, removeProject,
    setPreferences: next => setPreferences(next, true), cleanTitle,
    get history() { return history; }, get projects() { return projects; }, get preferences() { return preferences; },
    get output() { return output; }, get warning() { return warning; } };
}

module.exports = { createWorkspaceStore, cleanTitle };
