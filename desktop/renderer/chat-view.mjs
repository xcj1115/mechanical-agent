import { renderMarkdown } from './markdown.mjs';
import { effortLabels } from './inference-picker.mjs';

const number = value => value >= 1_000_000 ? `${+(value / 1_000_000).toFixed(1)}M` : value >= 1000 ? `${+(value / 1000).toFixed(1)}K` : String(value);
export const tokens = number;

export function createChatView({ $, el, icon, button, actions }) {
  const notes = $('chat-notes');
  const drafts = new Map();
  const live = new Map();
  let draftKey = '', renderedKey = '', current = null;

  function selectDraft(key) {
    if (key === draftKey) return;
    if (draftKey && notes.value) drafts.set(draftKey, notes.value);
    draftKey = key;
    notes.value = drafts.get(key) || '';
    drafts.delete(key);
  }

  function clearDraft(key) {
    drafts.delete(key);
    if (key === draftKey) notes.value = '';
  }

  function link(label, href) {
    const a = el('a', 'md-link', label);
    a.href = href;
    a.title = href;
    a.addEventListener('click', event => { event.preventDefault(); actions.openLink(href); });
    return a;
  }

  function codeBlock(code, language) {
    const box = el('div', 'md-code');
    const bar = el('div', 'md-code-bar');
    const copy = button('复制', 'md-copy', () => actions.copy(code, '代码已复制。'), 'copy');
    copy.setAttribute('aria-label', `复制${language || ''}代码`);
    bar.append(el('span', '', language || '代码'), copy);
    const pre = el('pre');
    pre.append(el('code', '', code));
    box.append(bar, pre);
    return box;
  }

  const markdown = text => renderMarkdown(text, { link, codeBlock });

  function metaLine(meta = {}) {
    const usage = meta.usage || {};
    const parts = [meta.name || meta.model, meta.effort && meta.effort !== 'default' ? `思考${effortLabels[meta.effort] || meta.effort}` : ''];
    if (usage.input !== undefined) parts.push(`输入 ${number(usage.input)}${usage.cached ? `（缓存 ${number(usage.cached)}）` : ''}`);
    if (usage.output !== undefined) parts.push(`输出 ${number(usage.output)}${usage.reasoning ? `（思考 ${number(usage.reasoning)}）` : ''}`);
    if (meta.duration) parts.push(`${meta.duration < 10 ? meta.duration.toFixed(1) : Math.round(meta.duration)} 秒`);
    if (meta.duration && usage.output) parts.push(`${Math.round(usage.output / Math.max(0.2, meta.duration - (meta.ttft || 0)))} token/秒`);
    if (meta.stopped) parts.push('已停止生成');
    if (meta.truncated) parts.push('达到输出上限');
    return parts.filter(Boolean).join(' · ');
  }

  function reasoningBlock(text, open = false) {
    const box = el('details', 'chat-reasoning');
    box.open = open;
    const summary = el('summary');
    summary.append(icon('bolt'), el('span', '', `思考过程 · ${[...text].length} 字`));
    const body = el('div', 'chat-reasoning-body');
    body.append(markdown(text));
    box.append(summary, body);
    return box;
  }

  const STEP_NAMES = {
    list_files: '列出文件', read_file: '读取文件', cad_status: '检查 CAD 环境',
    split_pdf_sheets: '拆分图纸 PDF', inspect_pdf_sheets: '并行视觉识页',
    run_parallel_part_agents: '并行子智能体建模', run_cad_task: '运行 CAD 任务',
    inspect_part_plan: '读取零件基准', inspect_all_part_plans: '批量汇总零件基准',
    validate_assembly_manifest: '校验装配清单', build_assembly: '构建原生装配体', run_staged_assembly: '分阶段总装配', write_file: '写入文件'
  };
  const STEP_STATE = { running: '进行中', waiting: '等待你的批准', done: '完成', failed: '失败', denied: '已拒绝' };
  const STEP_ICON = { running: 'activity', waiting: 'shield', done: 'check', failed: 'close', denied: 'close' };
  const APPROVAL_TEXT = {
    run_cad_task: '智能体想运行标准化 CAD 建模/出图任务，会调用 SolidWorks / AutoCAD 并在输出目录生成文件。',
    split_pdf_sheets: '智能体想将多页/拼版图纸 PDF 拆分为独立单件 PDF 并写入输出目录。',
    run_parallel_part_agents: '智能体想派生多个并行零件子智能体同步识图，并通过 SolidWorks 队列批量生成原生零件模型。',
    build_assembly: '智能体想在 SolidWorks 中生成 GB/T 标准件、执行原生装配、干涉检测并导出 .SLDASM 与 .stp。',
    run_staged_assembly: '智能体想按「架构分批 → 逐批 3~5 件依次定位 → 清单预检 → SolidWorks 原生装配与干涉微调」执行分阶段总装配。',
    write_file: '智能体想在项目或对话文件夹中写入文件。'
  };

  function stepNode(job, step, live) {
    const row = el('li', 'agent-step');
    row.dataset.state = step.status;
    const head = el('div', 'agent-step-head');
    head.append(icon(STEP_ICON[step.status] || 'activity'), el('strong', '', STEP_NAMES[step.name] || step.name),
      el('span', 'agent-step-summary', step.summary || ''), el('small', '', STEP_STATE[step.status] || step.status));
    row.append(head);
    if (live && step.status === 'waiting') {
      const bar = el('div', 'agent-approval');
      bar.append(el('span', '', APPROVAL_TEXT[step.name] || '智能体想执行本地文件或 CAD 操作。'));
      for (const [label, answer, style] of [['允许', 'allow', 'primary'], ['本对话始终允许', 'always', 'secondary'], ['拒绝', 'deny', 'danger']]) {
        const b = button(label, `button ${style} compact`, () => actions.approve(job, step, answer));
        b.dataset.approve = answer;
        bar.append(b);
      }
      row.append(bar);
    }
    if (step.output && step.status !== 'waiting') {
      const more = el('details', 'agent-step-output');
      more.append(el('summary', '', '查看结果'), el('pre', '', step.output));
      row.append(more);
    }
    return row;
  }

  function stepList(job, steps, live) {
    const box = el('details', 'agent-steps');
    box.open = live;
    const failed = steps.filter(step => step.status === 'failed' || step.status === 'denied').length;
    const summary = el('summary');
    summary.append(icon('terminal'), el('span', '', `调用了 ${steps.length} 个工具${failed ? `，${failed} 个未完成` : ''}`));
    const list = el('ol', 'agent-step-list');
    list.append(...steps.map(step => stepNode(job, step, live)));
    box.append(summary, list);
    return box;
  }

  function attachmentList(job, items = []) {
    const list = el('div', 'chat-attachments');
    for (const item of items) {
      const chip = item.deleted ? el('span', 'chat-attachment') : button('', 'chat-attachment', event => actions.openFile(job, item, event.currentTarget));
      chip.title = item.deleted ? `${item.name}（已删除）` : `预览 ${item.name}`;
      if (item.deleted) chip.dataset.deleted = 'true';
      chip.append(icon(item.kind === 'image' ? 'image' : item.source === 'cad' ? 'cube' : 'drawing'), el('span', '', item.name));
      list.append(chip);
    }
    return list;
  }

  function toolbar(items) {
    const bar = el('div', 'chat-actions');
    for (const [label, glyph, handler] of items) {
      const b = button('', 'icon-button chat-action', handler, glyph);
      b.title = label;
      b.setAttribute('aria-label', label);
      bar.append(b);
    }
    return bar;
  }

  function messageNode(job, message, index, pending) {
    const isUser = message.role === 'user';
    const row = el('article', `chat-message ${isUser ? 'chat-user' : 'chat-assistant'}`);
    row.dataset.index = String(index);
    row.append(el('h2', isUser ? 'sr-only' : 'chat-speaker', isUser ? '你' : 'Mechanical Agent'));
    if (!isUser && message.reasoning) row.append(reasoningBlock(message.reasoning));
    if (!isUser && message.steps?.length) row.append(stepList(job, message.steps, false));
    const body = el('div', `chat-message-body${isUser ? ' plain' : ' md'}`);
    if (isUser) body.textContent = message.content; else body.append(markdown(message.content));
    row.append(body);
    if (message.attachments?.length) row.append(attachmentList(job, message.attachments));
    if (pending) return row;
    const editable = !job.summary || index >= job.summary.upto;
    if (isUser) {
      row.append(toolbar([['复制', 'copy', () => actions.copy(message.content)],
        ...(editable && !job.archived ? [['编辑并重新发送', 'compose', () => actions.edit(job, index, message)]] : [])]));
    } else {
      const last = index === job.messages.length - 1;
      const footer = el('div', 'chat-footer');
      footer.append(toolbar([['复制', 'copy', () => actions.copy(message.content)],
        ...(last && editable && !job.archived ? [['重新生成', 'refresh', () => actions.regenerate(job, index - 1)]] : []),
        ['从这里创建分支', 'branch', () => actions.fork(job, index + 1)]]));
      const meta = metaLine(message.meta);
      if (meta) { const small = el('small', 'chat-meta', meta); small.title = meta; footer.append(small); }
      row.append(footer);
    }
    return row;
  }

  function streamingNode(job) {
    const part = live.get(job.id) || job.streaming || { content: '', reasoning: '' };
    const row = el('article', 'chat-message chat-assistant chat-live');
    row.append(el('h2', 'chat-speaker', 'Mechanical Agent'));
    if (part.reasoning) row.append(reasoningBlock(part.reasoning, !part.content));
    if (part.steps?.length) row.append(stepList(job, part.steps, true));
    const body = el('div', 'chat-message-body md');
    if (part.content) body.append(markdown(part.content));
    else body.append(el('span', 'chat-typing', part.status || (part.reasoning ? '正在思考…' : '正在等待模型回复…')));
    row.append(body);
    return row;
  }

  function summaryNode(job) {
    const box = el('details', 'chat-summary');
    const summary = el('summary');
    summary.append(icon('layers'), el('span', '', `较早的 ${job.summary.upto} 条消息已压缩为摘要，回复时使用摘要作为上下文`));
    const body = el('div', 'chat-reasoning-body');
    body.append(markdown(job.summary.content));
    box.append(summary, body);
    return box;
  }

  function render(visible, job, force = false) {
    $('chat-view').hidden = !visible;
    selectDraft(visible ? job?.id || 'new' : '');
    current = visible ? job : null;
    if (!visible) return;
    $('chat-welcome').hidden = !!job;
    $('chat-transcript').hidden = !job;
    const files = job ? job.messages.flatMap(item => item.attachments || []).map(item => `${item.name}${item.deleted ? '-' : ''}`).join('|') : '';
    const nextKey = job ? `${job.id}/${job.updated}/${job.status}/${job.messages.length}/${job.title}/${job.archived}/${files}` : '';
    if (!force && renderedKey === nextKey) return;
    renderedKey = nextKey;
    const scroll = $('chat-scroll');
    const follow = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 60;
    const nodes = [];
    if (job?.summary) nodes.push(summaryNode(job));
    for (const [index, message] of (job?.messages || []).entries()) nodes.push(messageNode(job, message, index, false));
    if (job?.pendingMessage) nodes.push(messageNode(job, job.pendingMessage, job.messages.length, true));
    if (job?.status === 'running') nodes.push(streamingNode(job));
    $('chat-messages').replaceChildren(...nodes);
    const status = $('chat-status');
    status.textContent = job?.status === 'running' ? '' : job?.error || '';
    status.hidden = !status.textContent;
    status.dataset.state = job?.status || '';
    $('retry-chat').hidden = $('resend-chat').hidden = !job?.error || !job.pendingMessage || !!job.archived;
    $('archived-banner').hidden = !job?.archived;
    if (follow || job?.status !== 'running') scroll.scrollTop = scroll.scrollHeight;
  }

  function receive(item) {
    const part = live.get(item.id) || { content: '', reasoning: '', status: '', steps: [] };
    if (item.status) part.status = item.status;
    if (item.step) {
      part.steps ||= [];
      const index = part.steps.findIndex(step => step.id === item.step.id);
      if (index >= 0) part.steps[index] = item.step; else part.steps.push(item.step);
      part.status = item.step.status === 'waiting' ? '等待你的批准…' : item.step.status === 'running' ? `正在${STEP_NAMES[item.step.name] || '调用工具'}…` : '';
    }
    part.content += item.content || '';
    part.reasoning += item.reasoning || '';
    live.set(item.id, part);
    if (current?.id !== item.id || current.status !== 'running') return;
    const scroll = $('chat-scroll');
    const follow = scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 60;
    $('chat-messages').querySelector('.chat-live')?.replaceWith(streamingNode(current));
    if (follow) scroll.scrollTop = scroll.scrollHeight;
  }

  function done(id) { live.delete(id); }

  return { render, clearDraft, receive, done, metaLine };
}
