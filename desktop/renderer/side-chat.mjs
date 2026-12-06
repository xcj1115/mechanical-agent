import { renderMarkdown } from './markdown.mjs';
import { effortLabels } from './inference-picker.mjs';

const STEP_NAMES = {
  list_files: '列出文件', read_file: '读取文件', cad_status: '检查 CAD 环境',
  split_pdf_sheets: '拆分图纸 PDF', inspect_pdf_sheets: '并行视觉识页',
  run_parallel_part_agents: '并行子智能体建模', run_cad_task: '运行 CAD 任务',
  inspect_part_plan: '读取零件基准', inspect_all_part_plans: '批量汇总零件基准',
  validate_assembly_manifest: '校验装配清单', build_assembly: '构建原生装配体',
  run_staged_assembly: '分阶段总装配', write_file: '写入文件'
};
const STEP_STATE = { running: '进行中', waiting: '等待批准', done: '完成', failed: '失败', denied: '已拒绝' };
const STEP_ICON = { running: 'activity', waiting: 'shield', done: 'check', failed: 'close', denied: 'close' };

function compactMainContext(mainJob) {
  if (!mainJob) return '';
  if (mainJob.mode === 'chat') {
    const recent = (mainJob.messages || []).slice(-4).map(m => {
      const role = m.role === 'user' ? '用户' : '助手';
      const body = String(m.content || '').replace(/\s+/g, ' ').trim().slice(0, 320);
      return `${role}：${body}`;
    }).join('\n');
    return recent ? `【关联主对话「${mainJob.title}」最近上下文】\n${recent}` : '';
  }
  const parts = [`【关联主任务「${mainJob.title}」上下文】`, `- 状态：${mainJob.status}（${mainJob.label || mainJob.module || 'CAD任务'}）`];
  if (mainJob.output) parts.push(`- 输出目录：${mainJob.output}`);
  if (Array.isArray(mainJob.results) && mainJob.results.length) {
    const ok = mainJob.results.filter(r => r.ok).length;
    const failed = mainJob.results.filter(r => !r.ok).slice(0, 6).map(r => `${r.source}（${r.error || '未完成'}）`);
    parts.push(`- 建模统计：成功 ${ok}/${mainJob.results.length} 件`);
    if (failed.length) parts.push(`- 未完成项：${failed.join('；')}`);
  }
  return parts.join('\n');
}

export function createSideChat({
  $, el, icon, button, api,
  getState, getMainJob, getInference, getModelMeta,
  openSideTab, closeSideTab, isSideVisible,
  onJobCreated, onPromoteToMain, actions, showToast, errorText
}) {
  const subLaunchBtn = $('side-chat-sub-btn');
  const browseSubBtn = $('browse-side-sub');
  const subSelect = $('side-sub-select');
  const subNewBtn = $('side-sub-new');
  const carryContextBox = $('side-carry-context');
  const carryContextWrap = $('side-carry-context-wrap');
  const promoteBtn = $('side-chat-promote');
  const closeBtn = $('side-chat-close');
  const subtitle = $('side-chat-subtitle');
  const scroll = $('side-chat-scroll');
  const messagesEl = $('side-chat-messages');
  const emptyEl = $('side-chat-empty');
  const emptyTitle = $('side-chat-empty-title');
  const emptyDesc = $('side-chat-empty-desc');
  const statusEl = $('side-chat-status');
  const form = $('side-chat-form');
  const input = $('side-chat-input');
  const modelBadge = $('side-chat-model-badge');
  const sendBtn = $('side-chat-send');
  const stopBtn = $('side-chat-stop');

  let subIdsByParent = new Map(); // parentKey -> active sub chat jobId ('' means fresh unsent draft)
  let sending = false;
  let lastRenderedKey = '';
  const live = new Map(); // jobId -> { content, reasoning, status, steps }

  const isRunning = job => !!job && (job.status === 'running' || job.status === 'stopping');
  const parentKey = () => getMainJob()?.id || '__draft__';

  function link(label, href) {
    const a = el('a', 'md-link', label);
    a.href = href;
    a.title = href;
    a.addEventListener('click', e => { e.preventDefault(); actions.openLink(href); });
    return a;
  }

  function codeBlock(code, language) {
    const box = el('div', 'md-code');
    const bar = el('div', 'md-code-bar');
    bar.append(el('span', '', language || '代码'), button('复制', 'md-copy', () => actions.copy(code, '代码已复制。'), 'copy'));
    const pre = el('pre');
    pre.append(el('code', '', code));
    box.append(bar, pre);
    return box;
  }

  const md = text => renderMarkdown(text, { link, codeBlock });

  function findJob(id) {
    return id ? (getState().history || []).find(j => j.id === id) || null : null;
  }

  function subChatsFor(mainJob) {
    const pid = mainJob?.id || '';
    return (getState().history || []).filter(j =>
      j.mode === 'chat' && !j.archived && j.sideKind === 'sub' && (pid ? j.parentJobId === pid : !j.parentJobId)
    );
  }

  function activeSideJob() {
    const mainJob = getMainJob();
    const key = parentKey();
    const chosenId = subIdsByParent.get(key);
    if (chosenId === '') return null;
    const existing = findJob(chosenId);
    if (existing && !existing.archived) return existing;
    const subs = subChatsFor(mainJob);
    if (subs.length) {
      subIdsByParent.set(key, subs[0].id);
      return subs[0];
    }
    return null;
  }

  function renderStepNode(job, step, isLive) {
    const row = el('li', 'agent-step');
    row.dataset.state = step.status;
    const head = el('div', 'agent-step-head');
    head.append(
      icon(STEP_ICON[step.status] || 'activity'),
      el('strong', '', STEP_NAMES[step.name] || step.name),
      el('span', 'agent-step-summary', step.summary || ''),
      el('small', '', STEP_STATE[step.status] || step.status)
    );
    row.append(head);
    if (isLive && step.status === 'waiting') {
      const bar = el('div', 'agent-approval');
      bar.append(el('span', '', '智能体请求执行本地文件或 CAD 操作：'));
      for (const [label, answer, style] of [['允许', 'allow', 'primary'], ['始终允许', 'always', 'secondary'], ['拒绝', 'deny', 'danger']]) {
        bar.append(button(label, `button ${style} compact`, () => actions.approve(job, step, answer)));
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

  function renderMessage(job, msg, isLive = false) {
    const article = el('article', `side-msg ${msg.role}${isLive ? ' live' : ''}`);
    if (msg.role === 'user') {
      article.append(el('div', 'side-msg-bubble', msg.content || ''));
      return article;
    }
    const body = el('div', 'side-msg-body');
    if (msg.reasoning) {
      const det = el('details', 'chat-reasoning');
      const sum = el('summary');
      sum.append(icon('bolt'), el('span', '', `思考过程 · ${[...msg.reasoning].length} 字`));
      const rBody = el('div', 'chat-reasoning-body');
      rBody.append(md(msg.reasoning));
      det.append(sum, rBody);
      body.append(det);
    }
    if (msg.steps?.length) {
      const box = el('details', 'agent-steps');
      box.open = isLive;
      const sum = el('summary');
      sum.append(icon('terminal'), el('span', '', `调用了 ${msg.steps.length} 个工具`));
      const ol = el('ol', 'agent-step-list');
      ol.append(...msg.steps.map(step => renderStepNode(job, step, isLive)));
      box.append(sum, ol);
      body.append(box);
    }
    if (msg.content) {
      const text = el('div', 'chat-markdown');
      text.append(md(msg.content));
      body.append(text);
    } else if (isLive && !msg.reasoning && !msg.steps?.length) {
      body.append(el('p', 'muted', '正在回复…'));
    }
    article.append(body);
    return article;
  }

  function syncLaunchButtons() {
    const visible = isSideVisible();
    if (subLaunchBtn) {
      subLaunchBtn.classList.toggle('is-active', visible);
      subLaunchBtn.setAttribute('aria-pressed', String(visible));
    }
  }

  function openSubChat(trigger) {
    openSideTab(trigger);
    lastRenderedKey = '';
    render(true);
    input.focus({ preventScroll: true });
  }

  function startNewSubChat() {
    subIdsByParent.set(parentKey(), '');
    lastRenderedKey = '';
    render(true);
    if (isSideVisible()) input.focus({ preventScroll: true });
  }

  function render(force = false) {
    syncLaunchButtons();
    if (!isSideVisible()) return;
    const mainJob = getMainJob();
    const sideJob = activeSideJob();
    const subs = subChatsFor(mainJob);

    const selectedVal = sideJob ? sideJob.id : '';
    const opts = [
      el('option', '', '+ 新建侧边子对话'),
      ...subs.map((j, idx) => {
        const opt = el('option', '', j.title || `子对话 ${idx + 1}`);
        opt.value = j.id;
        return opt;
      })
    ];
    opts[0].value = '';
    subSelect.replaceChildren(...opts);
    subSelect.value = selectedVal;
    carryContextWrap.hidden = !!sideJob || !mainJob;

    subtitle.textContent = sideJob
      ? `独立子对话：${sideJob.title}`
      : (mainJob ? `基于「${mainJob.title}」开启独立侧边子对话` : '开启新的独立侧边子对话');

    promoteBtn.hidden = !sideJob || sideJob.id === mainJob?.id;

    const inf = getInference();
    const meta = getModelMeta(inf.modelId);
    const effLabel = inf.effort && inf.effort !== 'default' ? ` · ${effortLabels[inf.effort] || inf.effort}` : '';
    modelBadge.textContent = meta?.label ? `${meta.label}${effLabel}` : '未选择模型';

    const busy = isRunning(sideJob);
    sendBtn.hidden = busy;
    stopBtn.hidden = !busy;
    sendBtn.disabled = sending;

    const stream = sideJob ? live.get(sideJob.id) : null;
    const renderKey = sideJob
      ? `${sideJob.id}|${sideJob.status}|${sideJob.messages?.length || 0}|${!!sideJob.pendingMessage}|${stream?.content?.length || 0}|${stream?.reasoning?.length || 0}|${stream?.steps?.length || 0}|${sideJob.error || ''}`
      : `empty|sub|${mainJob?.id || ''}`;
    if (!force && renderKey === lastRenderedKey) return;
    lastRenderedKey = renderKey;

    const nearBottom = scroll.scrollHeight - scroll.scrollTop - scroll.clientHeight < 90;
    const nodes = [];
    if (sideJob) {
      for (const m of sideJob.messages || []) nodes.push(renderMessage(sideJob, m, false));
      if (sideJob.pendingMessage) {
        nodes.push(renderMessage(sideJob, sideJob.pendingMessage, false));
        if (busy) {
          const cur = stream || sideJob.streaming || { content: '', reasoning: '', steps: [] };
          nodes.push(renderMessage(sideJob, { role: 'assistant', ...cur }, true));
        }
      }
    }

    emptyEl.hidden = nodes.length > 0;
    if (!nodes.length) {
      emptyTitle.textContent = '侧边子对话';
      emptyDesc.textContent = '这里继续提问，不会打断主对话或主建模任务。';
    }
    messagesEl.replaceChildren(...nodes);

    if (stream?.status && busy) {
      statusEl.textContent = stream.status;
      statusEl.hidden = false;
    } else if (sideJob?.error && !busy) {
      statusEl.textContent = sideJob.error;
      statusEl.hidden = false;
    } else {
      statusEl.hidden = true;
    }

    if (nearBottom || busy) scroll.scrollTop = scroll.scrollHeight;
  }

  async function submit() {
    if (sending) return;
    const rawText = input.value.trim();
    if (!rawText) return;
    const inf = getInference();
    if (!inf.modelId) {
      showToast('请先在主输入框或设置中选择一个对话模型。', true);
      return;
    }
    const mainJob = getMainJob();
    const existing = activeSideJob();
    if (isRunning(existing)) {
      showToast('当前侧边子对话正在回复中，请稍候或先点击停止。', true);
      return;
    }

    let finalMessage = rawText;
    const meta = getModelMeta(inf.modelId);
    const payload = {
      inference: inf,
      modelName: meta?.label || '',
      providerName: meta?.provider || ''
    };

    if (existing) {
      payload.id = existing.id;
    } else {
      if (mainJob?.projectId) payload.projectId = mainJob.projectId;
      if (mainJob?.id) payload.parentJobId = mainJob.id;
      payload.sideKind = 'sub';
      const subs = subChatsFor(mainJob);
      payload.title = mainJob ? `${mainJob.title.slice(0, 18)} · 子对话 ${subs.length + 1}` : `侧边子对话 ${subs.length + 1}`;
      if (mainJob && carryContextBox.checked) {
        const ctx = compactMainContext(mainJob);
        if (ctx) finalMessage = `${ctx}\n\n【侧边子对话问题】\n${rawText}`;
      }
    }
    payload.message = finalMessage;

    sending = true;
    render(true);
    try {
      const job = await api.invoke('chat-start', payload);
      input.value = '';
      subIdsByParent.set(parentKey(), job.id);
      onJobCreated(job);
      lastRenderedKey = '';
      render(true);
    } catch (err) {
      showToast(errorText(err), true);
    } finally {
      sending = false;
      render(true);
    }
  }

  function receiveDelta(item) {
    if (!item?.id) return;
    const cur = live.get(item.id) || { content: '', reasoning: '', status: '', steps: [] };
    if (item.content) cur.content += item.content;
    if (item.reasoning) cur.reasoning += item.reasoning;
    if (item.status !== undefined) cur.status = item.status;
    if (item.step) {
      const idx = cur.steps.findIndex(s => s.id === item.step.id);
      if (idx >= 0) cur.steps[idx] = { ...cur.steps[idx], ...item.step };
      else cur.steps.push({ ...item.step });
    }
    live.set(item.id, cur);
    if (isSideVisible() && activeSideJob()?.id === item.id) render(true);
  }

  function onFinished(job) {
    if (job?.id) live.delete(job.id);
    if (isSideVisible()) {
      lastRenderedKey = '';
      render(true);
    }
  }

  function bind() {
    subLaunchBtn?.addEventListener('click', e => {
      if (isSideVisible()) closeSideTab();
      else openSubChat(e.currentTarget);
    });
    browseSubBtn?.addEventListener('click', e => openSubChat(e.currentTarget));
    closeBtn?.addEventListener('click', () => closeSideTab());
    subNewBtn?.addEventListener('click', () => startNewSubChat());
    subSelect?.addEventListener('change', () => {
      subIdsByParent.set(parentKey(), subSelect.value);
      lastRenderedKey = '';
      render(true);
    });
    promoteBtn?.addEventListener('click', () => {
      const sideJob = activeSideJob();
      if (sideJob) onPromoteToMain(sideJob.id);
    });
    form?.addEventListener('submit', e => { e.preventDefault(); void submit(); });
    input?.addEventListener('keydown', e => {
      if ((e.ctrlKey || e.metaKey) && e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        void submit();
      }
    });
    stopBtn?.addEventListener('click', async () => {
      const sideJob = activeSideJob();
      if (isRunning(sideJob)) await api.invoke('chat-stop', sideJob.id);
    });
  }

  return {
    bind,
    render,
    openSubChat,
    isOpen: () => isSideVisible(),
    activeId: () => activeSideJob()?.id || '',
    receiveDelta,
    onFinished
  };
}
