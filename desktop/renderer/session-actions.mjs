// Rename, pin, archive, export, fork and delete for chats and CAD task records.
export function createSessionActions({ $, el, icon, api, wrap, showToast, errorText, history, onChange, onRemoved, onOpen }) {
  const menu = $('session-menu');
  const renameDialog = $('rename-dialog');
  const renameInput = $('rename-input');
  const deleteDialog = $('session-delete-dialog');
  let target = null, trigger = null, pendingDelete = [];

  const find = id => history().find(job => job.id === id);
  const running = job => job.status === 'running' || job.status === 'stopping';

  function items(job) {
    const chat = job.mode === 'chat';
    const list = [];
    if (!job.archived) list.push(['rename', '重命名', 'compose'], [job.pinned ? 'unpin' : 'pin', job.pinned ? '取消置顶' : '置顶', 'pin']);
    if (chat && job.messages?.length >= 2) list.push(['fork', '创建分支副本', 'branch']);
    list.push(['export-md', '导出 Markdown', 'download'], ['export-json', '导出 JSON', 'download']);
    list.push(job.archived ? ['unarchive', '取消归档', 'archive'] : ['archive', '归档', 'archive']);
    list.push(['delete', '删除', 'trash']);
    return list;
  }

  function close(restore = true) {
    if (menu.hidden) return;
    menu.hidden = true;
    if (restore && trigger?.isConnected) trigger.focus({ preventScroll: true });
    trigger?.setAttribute('aria-expanded', 'false');
  }

  function open(job, from) {
    if (!menu.hidden && target?.id === job.id && trigger === from) { close(); return; }
    target = job; trigger = from;
    from.setAttribute('aria-expanded', 'true');
    menu.replaceChildren(...items(job).map(([action, label, glyph]) => {
      const b = el('button', `session-menu-item${action === 'delete' ? ' danger' : ''}`);
      b.type = 'button';
      b.setAttribute('role', 'menuitem');
      b.dataset.sessionAction = action;
      b.append(icon(glyph), el('span', '', label));
      b.addEventListener('click', wrap(() => { close(false); return run(action, job.id); }));
      return b;
    }));
    menu.hidden = false;
    const box = from.getBoundingClientRect();
    const width = menu.offsetWidth, height = menu.offsetHeight;
    menu.style.left = `${Math.max(6, Math.min(innerWidth - width - 6, box.right - width))}px`;
    menu.style.top = `${box.bottom + height + 6 > innerHeight ? Math.max(6, box.top - height - 4) : box.bottom + 4}px`;
    menu.querySelector('button')?.focus({ preventScroll: true });
  }

  function moreButton(job) {
    const b = el('button', 'icon-button session-more');
    b.type = 'button';
    b.append(icon('more'));
    b.setAttribute('aria-label', '更多操作');
    b.setAttribute('aria-haspopup', 'menu');
    b.setAttribute('aria-expanded', 'false');
    b.title = `更多操作：${job.title}`;
    b.addEventListener('click', event => { event.stopPropagation(); open(find(job.id) || job, b); });
    return b;
  }

  async function update(id, patch) {
    const result = await api.invoke('job-update', { id, ...patch });
    onChange(result.job, result.warning);
    return result.job;
  }

  async function run(action, id) {
    const job = find(id);
    if (!job) return;
    if (action === 'rename') return rename(job);
    if (action === 'pin' || action === 'unpin') {
      await update(id, { pinned: action === 'pin' });
      return showToast(action === 'pin' ? '已置顶。' : '已取消置顶。');
    }
    if (action === 'archive' || action === 'unarchive') {
      if (action === 'archive' && running(job)) throw new Error('请先停止正在运行的任务或回复，再归档。');
      await update(id, { archived: action === 'archive' });
      if (action === 'archive') showToast(`已归档「${job.title}」。`, false, { label: '撤销', run: () => update(id, { archived: false }) });
      else showToast('已取消归档。');
      return;
    }
    if (action === 'fork') {
      const copy = await api.invoke('chat-fork', { id });
      onChange(copy);
      onOpen(copy.id);
      return showToast('已创建分支副本。');
    }
    if (action.startsWith('export-')) {
      const result = await api.invoke('job-export', { id, format: action.slice(7) });
      if (result) showToast(`已导出到 ${result.file}`);
      return;
    }
    if (action === 'delete') return confirmDelete([job]);
  }

  function rename(job) {
    target = job;
    renameInput.value = job.title;
    $('rename-note').textContent = '';
    renameDialog.showModal();
    renameInput.select();
  }

  function confirmDelete(jobs) {
    if (!jobs.length) return;
    if (jobs.some(running)) throw new Error('请先停止正在运行的任务或回复，再删除。');
    pendingDelete = jobs.map(job => job.id);
    const one = jobs.length === 1 ? jobs[0] : null;
    $('session-delete-heading').textContent = one ? `删除「${one.title}」` : `删除 ${jobs.length} 条已归档记录`;
    $('session-delete-text').textContent = jobs.some(job => job.mode !== 'chat')
      ? '只删除工作台中的记录，已经生成的图纸、模型和报告仍保留在输出目录。此操作无法撤销。'
      : '对话内容会从本机删除，此操作无法撤销。';
    deleteDialog.returnValue = '';
    deleteDialog.showModal();
  }

  function bind() {
    $('rename-form').addEventListener('submit', wrap(async event => {
      event.preventDefault();
      try {
        await update(target.id, { title: renameInput.value });
        renameDialog.close();
        showToast('已重命名。');
      } catch (error) { $('rename-note').textContent = errorText(error); }
    }));
    $('rename-cancel').addEventListener('click', () => renameDialog.close());
    deleteDialog.addEventListener('close', wrap(async () => {
      const ids = pendingDelete;
      pendingDelete = [];
      if (deleteDialog.returnValue !== 'delete' || !ids.length) return;
      const result = await api.invoke('job-delete', ids);
      onRemoved(ids, result.warning);
      showToast(ids.length > 1 ? `已删除 ${result.removed} 条记录。` : '已删除。');
    }));
    document.addEventListener('pointerdown', event => {
      if (!menu.hidden && !menu.contains(event.target) && event.target !== trigger && !trigger?.contains(event.target)) close(false);
    });
    menu.addEventListener('keydown', event => {
      const buttons = [...menu.querySelectorAll('button')];
      const index = buttons.indexOf(document.activeElement);
      if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); close(); }
      else if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        event.preventDefault();
        buttons[(index + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length]?.focus();
      } else if (event.key === 'Tab') close(false);
    });
    addEventListener('resize', () => close(false));
  }

  return { bind, moreButton, open, run, rename: id => { const job = find(id); if (job) rename(job); },
    confirmDelete, close, isOpen: () => !menu.hidden };
}
