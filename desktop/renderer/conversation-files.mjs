// Files of the current conversation: listed in the right panel, previewable, renamable and deletable.
const IMAGE = /\.(png|jpe?g|webp|gif)$/i;
const MIME = { png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif' };
const size = value => value >= 1_048_576 ? `${(value / 1_048_576).toFixed(1)} MB` : `${Math.max(1, Math.round(value / 1024))} KB`;
const kindName = item => item.kind === 'image' ? '图片' : ({ pdf: 'PDF', cad: 'CAD', docx: 'Word', xlsx: 'Excel', pptx: 'PowerPoint' })[item.source] || '文本';

export async function imageUrl(api, id, file) {
  const bytes = new Uint8Array(await api.invoke('chat-file-bytes', { id, file }));
  let binary = '';
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return `data:${MIME[file.split('.').at(-1).toLowerCase()] || 'image/png'};base64,${btoa(binary)}`;
}

export function createConversationFiles({ $, el, icon, button, api, wrap, showToast, errorText, selectedJob, isChat, filePanel, onChanged }) {
  const list = $('chat-file-list');
  const lightbox = $('image-preview-dialog');
  const renameDialog = $('file-rename-dialog');
  const deleteDialog = $('file-delete-dialog');
  let files = [], loadedFor = '', target = null, sequence = 0;

  function current() { const job = selectedJob(); return isChat() && job?.mode === 'chat' ? job : null; }

  async function preview(job, item, trigger) {
    if (item.deleted) return showToast(`${item.name} 已删除。`, true);
    if (IMAGE.test(item.path)) {
      $('image-preview-name').textContent = item.name;
      $('image-preview-img').removeAttribute('src');
      $('image-preview-img').alt = item.name;
      lightbox.dataset.file = item.path;
      lightbox.dataset.job = job.id;
      lightbox.showModal();
      try { $('image-preview-img').src = await imageUrl(api, job.id, item.path); }
      catch (error) { lightbox.close(); showToast(errorText(error), true); }
      return;
    }
    filePanel.openArtifact({ chat: true, id: job.id, file: item.path }, trigger);
  }

  async function act(job, item, action, name) {
    const result = await api.invoke('chat-file-action', { id: job.id, file: item.path, action, name });
    if (result === true) return;
    filePanel.forget(item.path);
    files = result.files.files;
    onChanged(result.job);
    paint(job);
    return result;
  }

  function row(job, item) {
    const line = el('div', 'chat-file-row');
    line.setAttribute('role', 'listitem');
    if (item.missing) line.dataset.missing = 'true';
    const main = button('', 'chat-file-main', wrap(event => preview(job, item, event.currentTarget)));
    main.title = `${item.name}\n${item.path}`;
    const label = el('span', 'chat-file-label');
    const meta = [kindName(item), item.size ? size(item.size) : '', `第 ${Math.floor(item.message / 2) + 1} 条消息`, item.missing ? '文件已丢失' : ''].filter(Boolean).join(' · ');
    label.append(el('strong', '', item.name), el('small', '', meta));
    main.append(icon(item.kind === 'image' ? 'image' : item.source === 'cad' ? 'cube' : 'drawing'), label);
    const tools = el('span', 'chat-file-tools');
    for (const [title, glyph, run] of [
      ['用系统应用打开', 'external', () => act(job, item, 'open')],
      ['在文件夹中显示', 'folder', () => act(job, item, 'reveal')],
      ['重命名', 'compose', () => openRename(job, item)],
      ['删除', 'trash', () => openDelete(job, item)]]) {
      const b = button('', 'icon-button chat-file-tool', wrap(run), glyph);
      b.title = `${title}：${item.name}`;
      b.setAttribute('aria-label', b.title);
      b.dataset.fileAction = glyph;
      if (item.missing && glyph !== 'trash') b.disabled = true;
      tools.append(b);
    }
    line.append(main, tools);
    return line;
  }

  function paint(job) {
    const count = files.length;
    $('chat-files-count').textContent = count ? `${count} 个` : '';
    $('chat-files-toggle-count').textContent = count ? String(count) : '';
    list.replaceChildren(...(count ? files.map(item => row(job, item))
      : [el('p', 'empty-result chat-files-empty', '还没有文件。把文件拖进输入框，或点回形针添加，发送后会保存在这里。')]));
  }

  async function render(force = false) {
    const job = current();
    $('chat-files-section').hidden = !job;
    $('chat-files-toggle').hidden = !job;
    if (!job) { loadedFor = ''; return; }
    const key = `${job.id}/${job.updated}/${job.messages.length}`;
    if (!force && key === loadedFor) return;
    loadedFor = key;
    const turn = ++sequence;
    try {
      const result = await api.invoke('chat-files', job.id);
      if (turn !== sequence) return;
      files = result.files;
      paint(job);
    } catch (error) { if (turn === sequence) list.replaceChildren(el('p', 'notice error', errorText(error))); }
  }

  function openRename(job, item) {
    target = { job, item };
    $('file-rename-input').value = item.name;
    $('file-rename-note').textContent = '';
    renameDialog.showModal();
    const dot = item.name.lastIndexOf('.');
    $('file-rename-input').setSelectionRange(0, dot > 0 ? dot : item.name.length);
  }

  function openDelete(job, item) {
    target = { job, item };
    $('file-delete-heading').textContent = `删除「${item.name}」？`;
    $('file-delete-text').textContent = '将从这个对话的文件夹中永久删除此文件，模型之后也不会再看到它。原始文件（如果来自电脑上的其他位置）不受影响。此操作不可撤销。';
    deleteDialog.returnValue = '';
    deleteDialog.showModal();
  }

  function bind() {
    $('chat-files-toggle').addEventListener('click', event => { filePanel.openChatFiles(event.currentTarget); void render(true); });
    $('chat-folder-open').addEventListener('click', wrap(() => { const job = current(); if (job) return api.invoke('chat-folder-open', job.id); }));
    $('file-rename-form').addEventListener('submit', wrap(async event => {
      event.preventDefault();
      try {
        await act(target.job, target.item, 'rename', $('file-rename-input').value.trim());
        renameDialog.close();
        showToast('已重命名。');
      } catch (error) { $('file-rename-note').textContent = errorText(error); }
    }));
    $('file-rename-cancel').addEventListener('click', () => renameDialog.close());
    deleteDialog.addEventListener('close', wrap(async () => {
      if (deleteDialog.returnValue !== 'delete' || !target) return;
      const { job, item } = target;
      target = null;
      await act(job, item, 'delete');
      showToast(`已删除 ${item.name}。`);
    }));
    $('image-preview-close').addEventListener('click', () => lightbox.close());
    $('image-preview-open').addEventListener('click', wrap(() => api.invoke('chat-file-action', { id: lightbox.dataset.job, file: lightbox.dataset.file, action: 'open' })));
    lightbox.addEventListener('click', event => { if (event.target === lightbox) lightbox.close(); });
  }

  return { bind, render, preview };
}
