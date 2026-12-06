'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

const CHAT_LABEL = '无项目对话';
const PROJECT_LABEL = '项目对话';
const MESSAGE_LIMIT = 20_000;
const REQUEST_BYTE_LIMIT = 3_800_000; // The executor accepts 4 MB; the model's own window is applied there.
const PARALLEL_LIMIT = 3;
const TEXT_ATTACHMENT_LIMIT = 200_000;
const PROJECT_NOTES = ['AGENTS.md', 'MECHANICAL.md'];
const SOURCE_NAMES = { pdf: 'PDF 文字', docx: 'Word 文档文字', xlsx: 'Excel 表格内容', pptx: 'PowerPoint 文字', cad: '' };
const EMPTY_PROMPT = '请查看附件。';
const MAX_TOOL_ROUNDS = 32;
const STEP_NAMES = {
  list_files: '列出文件', read_file: '读取文件', cad_status: '检查 CAD',
  split_pdf_sheets: '拆分图纸 PDF', inspect_pdf_sheets: '并行视觉识页',
  run_parallel_part_agents: '并行子智能体建模', run_cad_task: '运行 CAD 任务',
  inspect_part_plan: '读取零件基准', inspect_all_part_plans: '批量汇总零件基准',
  validate_assembly_manifest: '校验装配清单', build_assembly: '构建原生装配体', run_staged_assembly: '分阶段总装配', write_file: '写入文件'
};
const EFFORTS = new Set(['default', 'off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max', 'on']);

function validateInference(inference, requireModel = false) {
  if (typeof inference?.modelId !== 'string' || !/^[a-z0-9-]{0,64}$/.test(inference.modelId)
      || !EFFORTS.has(inference.effort)) throw new Error('模型或思考强度无效。');
  if (requireModel && !inference.modelId) throw new Error('请先选择对话模型。');
  return { modelId: inference.modelId, effort: inference.effort };
}

function validAttachments(list) {
  if (list === undefined) return [];
  if (!Array.isArray(list) || list.length > 8) throw new Error('每条消息最多 8 个附件。');
  return list.map(item => {
    if (item?.kind === 'image' && typeof item.path === 'string' && path.isAbsolute(item.path) && typeof item.name === 'string')
      return { kind: 'image', name: item.name.slice(0, 200), path: item.path, size: Number(item.size) || 0 };
    if (item?.kind === 'text' && typeof item.text === 'string' && item.text.length <= TEXT_ATTACHMENT_LIMIT && typeof item.name === 'string')
      return { kind: 'text', name: item.name.slice(0, 200), text: item.text, size: Number(item.size) || 0,
        ...(typeof item.path === 'string' && path.isAbsolute(item.path) ? { path: item.path } : {}),
        ...(['text', 'pdf', 'docx', 'xlsx', 'pptx', 'cad'].includes(item.source) ? { source: item.source } : {}),
        ...(typeof item.note === 'string' && item.note ? { note: item.note.slice(0, 120) } : {}),
        ...(item.truncated === true ? { truncated: true } : {}) };
    throw new Error('附件无效，请重新添加。');
  });
}

// The model sees text attachments inline. Older images become a note so each request stays small.
function wireContent(message, latest) {
  let content = message.content;
  for (const item of message.attachments || []) {
    if (item.deleted) { content += `\n\n[附件已被用户删除：${item.name}]`; continue; }
    if (item.kind === 'text') {
      const about = [SOURCE_NAMES[item.source], item.note, item.truncated ? '内容过长，只附上了前一部分' : ''].filter(Boolean).join('，');
      content += `\n\n[附件：${item.name}${about ? `（${about}）` : ''}]\n\`\`\`\n${item.text}\n\`\`\``;
    }
    else if (!latest) content += `\n\n[此前附加的图片：${item.name}]`;
  }
  if (message.steps?.length) content += `\n\n[本轮调用过的工具：${message.steps.map(step => `${STEP_NAMES[step.name] || step.name} ${step.summary}（${{ done: '完成', failed: '失败', denied: '被拒绝' }[step.status] || step.status}）`).join('；')}]`;
  return content;
}

async function projectInstructions(project) {
  if (!project) return '';
  for (const name of PROJECT_NOTES) {
    try {
      const file = path.join(project.folder, name);
      const stat = await fs.stat(file);
      if (!stat.isFile()) continue;
      const text = (await fs.readFile(file, 'utf8')).slice(0, 16_000).trim();
      if (text) return `项目「${project.name}」的说明（${name}）：\n${text}`;
    } catch { /* The project has no notes file. */ }
  }
  return '';
}

function createChat({ workspace, engine, finished, delta, adopt = async (_id, files) => files, tools, approve }) {
  const active = new Map();

  async function payloadFor(job, selected, message) {
    const preferences = workspace.preferences;
    const project = workspace.findProject(job.projectId);
    const instructions = [preferences.instructions?.trim(), await projectInstructions(project)].filter(Boolean).join('\n\n');
    let base = job.summary?.upto || 0;
    const build = () => ({ action: 'chat', inference: selected, instructions, summary: job.summary?.content || '', base,
      stream: preferences.stream !== false, autoCompact: preferences.autoCompact !== false,
      ...(tools && (preferences.agentTools !== false || job.assemblyPartsDir) ? { tools: tools.definitions } : {}),
      images: (message.attachments || []).filter(item => item.kind === 'image' && !item.deleted).map(item => item.path),
      messages: [...job.messages.slice(base), message].map((item, index, list) => ({
        role: item.role, content: wireContent(item, index === list.length - 1) })) });
    let payload = build();
    while (Buffer.byteLength(JSON.stringify(payload)) > REQUEST_BYTE_LIMIT && base < job.messages.length) {
      base += 2;
      payload = build();
    }
    if (Buffer.byteLength(JSON.stringify(payload)) > REQUEST_BYTE_LIMIT) throw new Error('消息和附件过大，请缩短内容。');
    payload.dropped = base - (job.summary?.upto || 0);
    return payload;
  }

  async function finish(job, payload, controller) {
    const streaming = { content: '', reasoning: '', steps: [] };
    job.streaming = streaming;
    const turn = [], texts = [], usage = {};
    let result;
    const progress = item => {
      if (item.event === 'delta') {
        streaming.content += item.content || '';
        streaming.reasoning += item.reasoning || '';
        delta({ id: job.id, content: item.content || '', reasoning: item.reasoning || '' });
      } else if (item.event === 'status') delta({ id: job.id, status: String(item.text || '') });
    };
    const report = step => delta({ id: job.id, step: { ...step } });
    try {
      await workspace.save();
      for (let round = 0; ; round++) {
        result = await engine({ ...payload, ...(turn.length ? { turn } : {}) }, { timeout: 420_000,
          timeoutMessage: '模型响应超时，请重试。', signal: controller.signal, progress });
        if (result.summary && Number.isInteger(result.summary.upto)) {
          job.summary = result.summary;
          payload = { ...payload, summary: result.summary.content, base: result.summary.upto,
            messages: payload.messages.slice(result.summary.upto - (payload.base || 0)) };
        }
        for (const [key, value] of Object.entries(result.usage || {})) usage[key] = (usage[key] || 0) + value;
        if (result.reply) texts.push(result.reply);
        const calls = payload.tools?.length ? result.toolCalls || [] : [];
        if (!calls.length) break;
        if (round >= MAX_TOOL_ROUNDS) { texts.push(`已连续调用工具 ${MAX_TOOL_ROUNDS} 轮，先停在这里。需要继续请告诉我。`); break; }
        turn.push({ role: 'assistant', content: result.reply || '', tool_calls: calls });
        if (streaming.content && !streaming.content.endsWith('\n\n')) { streaming.content += '\n\n'; delta({ id: job.id, content: '\n\n' }); }
        for (const call of calls) {
          const step = { id: call.id, name: call.name, summary: tools.describe(call.name, tools.parse(call)), status: 'running' };
          streaming.steps.push(step);
          if (tools.needsApproval(call.name) && !(job.allowTools || []).includes(call.name)) {
            step.status = 'waiting'; report(step);
            const answer = await approve(job, step, controller.signal);
            if (controller.signal.aborted) throw new Error('aborted');
            if (answer === 'always') job.allowTools = [...(job.allowTools || []), call.name];
            if (answer === 'deny') {
              Object.assign(step, { status: 'denied', output: '已拒绝' }); report(step);
              turn.push({ role: 'tool', tool_call_id: call.id, content: '用户拒绝了这次操作。不要重复同样的操作，请说明情况或询问用户。' });
              continue;
            }
            step.status = 'running';
          }
          report(step);
          const outcome = await tools.run(job, call, controller.signal, status => delta({ id: job.id, status }));
          if (controller.signal.aborted) throw new Error('aborted');
          Object.assign(step, { status: outcome.ok ? 'done' : 'failed', output: outcome.output.slice(0, 6000) });
          report(step);
          turn.push({ role: 'tool', tool_call_id: call.id, content: outcome.output });
        }
      }
      job.messages = [...job.messages, job.pendingMessage, assistant(job, { ...result, usage,
        reply: texts.join('\n\n').trim() || '（已完成工具调用，没有文字回复。）', steps: streaming.steps })];
      job.context = result.context;
      delete job.pendingMessage;
      job.status = 'complete';
    } catch (error) {
      if (controller.signal.aborted && (streaming.content.trim() || streaming.steps.length)) {
        // Keep what the model already wrote, as Codex and Claude Code do when a reply is interrupted.
        job.messages = [...job.messages, job.pendingMessage, assistant(job, { reply: streaming.content.trim() || '（已停止。）',
          reasoning: streaming.reasoning.trim(), stopped: true, steps: streaming.steps })];
        delete job.pendingMessage;
        job.status = 'complete';
      } else {
        job.status = controller.signal.aborted ? 'interrupted' : 'failed';
        job.error = controller.signal.aborted ? (controller.signal.reason === 'stop' ? '已停止生成。可以编辑后重新发送。'
          : '上一次回复中断了，可以重新发送。') : error.message;
      }
    } finally {
      delete job.streaming;
      job.updated = new Date().toISOString();
      await workspace.save();
      active.delete(job.id);
      finished(job);
    }
  }

  function assistant(job, result) {
    const meta = { profile: job.inference.modelId, model: result.model || job.modelName || '', effort: result.effort || job.inference.effort };
    for (const key of ['usage', 'duration', 'ttft', 'truncated', 'stopped']) if (result[key]) meta[key] = result[key];
    const steps = (result.steps || []).map(({ id, name, summary, status, output }) => ({ id, name, summary, status, output }));
    if (job.modelName) meta.name = job.modelName;
    if (job.providerName) meta.provider = job.providerName;
    return { role: 'assistant', content: result.reply, created: new Date().toISOString(),
      ...(result.reasoning ? { reasoning: result.reasoning } : {}), ...(steps.length ? { steps } : {}), meta };
  }

  async function start({ id, message, inference, rewind, retry, attachments, projectId, modelName, providerName,
                         title: customTitle, extraRoots, assemblyPartsDir, autoApproveAssembly,
                         parentJobId, sideKind } = {}) {
    const existing = id ? workspace.findJob(id) : null;
    if (id && existing?.mode !== 'chat') throw new Error('找不到该对话。请新建对话。');
    if (existing && active.has(existing.id)) throw new Error('请等当前对话回复完成，或先停止生成。');
    if (active.size >= PARALLEL_LIMIT) throw new Error(`最多同时进行 ${PARALLEL_LIMIT} 个对话回复。`);
    if (existing?.archived) throw new Error('该对话已归档。请先取消归档再继续。');
    const selected = validateInference(inference, true);
    let pendingMessage;
    if (retry === true) {
      if (!existing?.pendingMessage) throw new Error('没有需要重试的消息。');
      pendingMessage = existing.pendingMessage;
    } else {
      const files = validAttachments(attachments);
      // A message may carry only attachments, as in Codex; the model then gets a short default prompt.
      const text = typeof message === 'string' && message.trim() ? message.trim() : files.length ? EMPTY_PROMPT : '';
      if (typeof message !== 'string' && message !== undefined || (message || '').length > MESSAGE_LIMIT || !text || text.includes('\0'))
        throw new Error(`请输入 1 至 ${MESSAGE_LIMIT} 个字符的消息，或添加附件。`);
      pendingMessage = { role: 'user', content: text, created: new Date().toISOString() };
      if (files.length) pendingMessage.attachments = files;
    }
    if (rewind !== undefined) {
      if (!existing || !Number.isInteger(rewind) || rewind < 0 || rewind % 2 || rewind > existing.messages.length)
        throw new Error('无法从该消息重新开始。');
      if (existing.summary && rewind < existing.summary.upto) throw new Error('该消息已压缩进摘要，无法编辑。可从摘要之后的消息开始。');
    }
    const project = projectId ? workspace.findProject(projectId) : null;
    if (projectId && !project) throw new Error('该项目已移除，请重新选择。');
    const now = new Date().toISOString();
    const firstFile = pendingMessage.attachments?.[0]?.name;
    const title = [...(pendingMessage.content === EMPTY_PROMPT && firstFile ? firstFile : pendingMessage.content).replace(/\s+/g, ' ')];
    const job = existing || { id: randomUUID(), created: now, title: (typeof customTitle === 'string' && customTitle.trim())
      ? customTitle.trim().slice(0, 60)
      : (title.length > 38 ? `${title.slice(0, 38).join('')}…` : title.join('')),
      label: assemblyPartsDir ? '智能体总装配' : project ? PROJECT_LABEL : CHAT_LABEL, mode: 'chat', sources: [], messages: [],
      ...(project ? { projectId: project.id } : {}),
      ...(typeof parentJobId === 'string' && parentJobId ? { parentJobId } : {}),
      ...(sideKind === 'same' || sideKind === 'sub' ? { sideKind } : {}),
      ...(Array.isArray(extraRoots) && extraRoots.length ? { extraRoots: extraRoots.filter(r => typeof r === 'string' && path.isAbsolute(r)).slice(0, 6) } : {}),
      ...(typeof assemblyPartsDir === 'string' && path.isAbsolute(assemblyPartsDir) ? { assemblyPartsDir } : {}),
      ...(autoApproveAssembly === true ? { autoApproveAssembly: true } : {}) };
    if (rewind !== undefined) job.messages = job.messages.slice(0, rewind);
    const names = { modelName: typeof modelName === 'string' ? modelName.slice(0, 180) : '',
      providerName: typeof providerName === 'string' ? providerName.slice(0, 80) : '' };
    Object.assign(job, { status: 'running', pendingMessage, updated: now, inference: selected, ...names });
    delete job.error;
    if (pendingMessage.attachments?.length) pendingMessage.attachments = await adopt(job.id, pendingMessage.attachments);
    const payload = await payloadFor(job, selected, pendingMessage);
    const controller = new AbortController();
    active.set(job.id, controller);
    workspace.record(job);
    void finish(job, payload, controller);
    return job;
  }

  async function compact({ id, inference } = {}) {
    const job = workspace.findJob(id);
    if (job?.mode !== 'chat') throw new Error('找不到该对话。');
    if (active.has(job.id)) throw new Error('请等当前回复完成后再压缩。');
    const base = job.summary?.upto || 0;
    const end = job.messages.length - 2;
    if (end - base < 2) throw new Error('对话较短，暂不需要压缩。');
    const selected = validateInference(inference, true);
    const controller = new AbortController();
    active.set(job.id, controller);
    try {
      const result = await engine({ action: 'chat-compact', inference: selected, base, summary: job.summary?.content || '',
        messages: job.messages.slice(base, end).map((item, index) => ({ role: item.role, content: wireContent(item, false) })) },
      { timeout: 150_000, timeoutMessage: '压缩超时，请重试。', signal: controller.signal });
      job.summary = result.summary;
      job.updated = new Date().toISOString();
      await workspace.save();
      return { job, compacted: end - base };
    } finally { active.delete(job.id); }
  }

  async function fork({ id, upto } = {}) {
    const source = workspace.findJob(id);
    if (source?.mode !== 'chat') throw new Error('找不到该对话。');
    const end = upto === undefined ? source.messages.length : upto;
    if (!Number.isInteger(end) || end < 2 || end % 2 || end > source.messages.length) throw new Error('只能从一条完整的回复处创建分支。');
    const now = new Date().toISOString();
    const base = source.title.replace(/（分支(?: \d+)?）$/, '');
    const count = workspace.history.filter(job => job.forkOf === source.id).length;
    const job = { id: randomUUID(), created: now, updated: now, title: workspace.cleanTitle(`${base}（分支${count ? ` ${count + 1}` : ''}）`.slice(-80)),
      label: source.label, mode: 'chat', sources: [], status: 'complete', forkOf: source.id,
      messages: structuredClone(source.messages.slice(0, end)), ...(source.inference ? { inference: { ...source.inference } } : {}),
      ...(source.projectId ? { projectId: source.projectId } : {}),
      ...(source.summary && source.summary.upto <= end ? { summary: { ...source.summary } } : {}) };
    workspace.record(job);
    await workspace.save();
    return job;
  }

  function stop(id) {
    const controller = active.get(id);
    if (!controller) return false;
    controller.abort('stop');
    return true;
  }

  return { start, stop, fork, compact, isActive: id => active.has(id), get busy() { return active.size > 0; },
    abort: () => { for (const controller of active.values()) controller.abort('close'); } };
}

module.exports = { createChat, validateInference, TEXT_ATTACHMENT_LIMIT };
