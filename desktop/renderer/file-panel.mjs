import { createSourceRow, fileExtension, fileIcon, jobArtifacts, jobSources, previewable } from './task-summary.mjs';

const paneIds = { files: 'files-pane', details: 'details-pane', pdf: 'pdf-pane', text: 'text-pane', sidechat: 'side-chat-pane' };

function decodeText(bytes) {
  const data = new Uint8Array(bytes);
  try { return new TextDecoder('utf-8', { fatal: true }).decode(data); } catch { return new TextDecoder('gbk').decode(data); }
}

export function createFilePanel({ $, api, el, icon, button, basename, emptyResult, wrap, history, selectedJob, openRail, onTabChange }) {
  const tabs = [{ id: 'files', kind: 'files', label: '文件', query: '' }];
  let active = tabs[0];
  let next = 0;
  let pdf;
  let resizeTimer;
  const MAX_TABS = 12;
  const maxTabMessage = '已打开 12 个标签页。请先关闭一个。';
  const activeButton = () => $(`rail-tab-${active.id}`);
  const tabGlyph = { files: 'folder', details: 'activity', pdf: 'drawing', text: 'drawing', sidechat: 'chat' };
  let currentText;

  function renderTabs() {
    const strip = $('file-tabs');
    const left = strip.scrollLeft;
    const boxes = tabs.map(tab => {
      const box = el('div', 'tab-wrap');
      const control = button('', 'tab-button', () => activate(tab, true), tabGlyph[tab.kind]);
      control.id = `rail-tab-${tab.id}`;
      control.setAttribute('role', 'tab');
      control.setAttribute('aria-selected', String(tab === active));
      control.setAttribute('aria-controls', paneIds[tab.kind]);
      control.tabIndex = tab === active ? 0 : -1;
      control.title = tab.label;
      control.append(el('span', '', tab.label));
      box.append(control);
      if (tab.id !== 'files') {
        const close = button('', 'icon-button tab-close', () => closeTab(tab), 'close');
        close.setAttribute('aria-label', `关闭标签页 ${tab.label}`);
        close.title = '关闭标签页';
        close.tabIndex = -1;
        box.append(close);
      }
      return box;
    });
    strip.replaceChildren(...boxes);
    strip.scrollLeft = left;
    $('tab-add').disabled = tabs.length >= MAX_TABS;
    $('tab-add').title = $('tab-add').disabled ? maxTabMessage : '新建标签页';
    for (const [kind, id] of Object.entries(paneIds)) $(id).hidden = active.kind !== kind;
    $(paneIds[active.kind]).setAttribute('aria-labelledby', activeButton().id);
    $('rail')?.classList.toggle('rail-viewing-doc', active.kind === 'pdf' || active.kind === 'text' || active.kind === 'sidechat');
    onTabChange?.(active);
  }

  function focusActive() { activeButton()?.focus({ preventScroll: true }); }
  function revealTab() { activeButton()?.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
  function releasePdf() {
    const previous = pdf;
    pdf = null;
    clearTimeout(resizeTimer);
    previous?.render?.cancel();
    if (previous?.loading) void previous.loading.destroy().catch(() => {});
  }

  function activate(tab, focus = false) {
    if (tab !== active && active.kind === 'pdf') releasePdf();
    if (tab !== active && active.kind === 'text') currentText = null;
    active = tab;
    renderTabs();
    if (tab.kind === 'files') { $('file-search').value = tab.query; renderFiles(); }
    if (tab.kind === 'pdf' && pdf?.tab !== tab) void loadPdf(tab);
    if (tab.kind === 'text' && currentText?.tab !== tab) void loadText(tab);
    revealTab();
    if (focus) focusActive();
  }

  function createTab(kind, fields) {
    if (tabs.length >= MAX_TABS) throw new Error(maxTabMessage);
    const tab = { id: String(++next), kind, ...fields };
    tabs.push(tab);
    return tab;
  }

  function closeTab(tab) {
    if (tab.id === 'files') return;
    const index = tabs.indexOf(tab);
    if (index < 0) return;
    tabs.splice(index, 1);
    activate(tab === active ? tabs[Math.min(index, tabs.length - 1)] : active, true);
  }

  function openDetails(section, trigger) {
    const tab = tabs.find(t => t.kind === 'details') || createTab('details', { label: '任务详情' });
    openRail(trigger);
    activate(tab, true);
    if (section === 'environment' || section === 'progress') $(section).scrollIntoView({ block: 'nearest' });
  }

  function openFiles(job, trigger) {
    const tab = tabs.find(t => t.kind === 'files' && t.jobId === job.id)
      || createTab('files', { label: '任务文件', query: '', jobId: job.id });
    openRail(trigger);
    activate(tab, true);
  }

  const CHAT_TEXT = /^(txt|md|markdown|csv|tsv|json|xml|ya?ml|toml|ini|cfg|log|html?|py|m?js|cjs|ts|c|h|cpp|hpp|cs|java|m|vb|bas|swp|lsp|scr|bat|ps1|sql|tex|gcode|nc|dxf)$/;
  const external = arg => arg.chat ? api.invoke('chat-file-action', { id: arg.id, file: arg.file, action: 'open' }) : api.invoke('open-result', arg);
  function openArtifact(arg, trigger) {
    const ext = fileExtension(arg.file);
    if (arg.chat ? !(ext === 'pdf' || CHAT_TEXT.test(ext)) : !previewable(ext)) return external(arg);
    const kind = ext === 'pdf' ? 'pdf' : 'text';
    const existing = tabs.find(t => t.kind === kind && t.arg.id === arg.id && t.arg.index === arg.index && t.arg.file === arg.file);
    const tab = existing || createTab(kind, { label: basename(arg.file), arg, page: 1, fit: true });
    openRail(trigger);
    activate(tab, true);
  }

  function renderFiles() {
    if (active.kind !== 'files') return;
    const jobs = history();
    const scoped = active.jobId ? jobs.find(j => j.id === active.jobId) : null;
    const job = active.jobId ? scoped : selectedJob();
    const relevant = active.jobId ? (scoped ? [scoped] : []) : jobs;
    const output = (job ? [job] : relevant).flatMap(j => (j.results || []).flatMap((row, index) => row.folder ? [{ id: j.id, index }] : [])).at(0);
    $('browse-output').disabled = false;
    $('browse-output').title = output ? '打开最近任务的输出目录' : '打开默认任务输出目录';
    $('browse-output').onclick = output
      ? wrap(() => api.invoke('open-result', output))
      : wrap(() => api.invoke('open-output-root'));
    $('files-pane').classList.toggle('scoped-files', !!active.jobId);
    const query = active.query.trim().toLowerCase();
    const matchesQuery = (...values) => !query || values.some(value => String(value).toLowerCase().includes(query));
    const sources = scoped ? jobSources(scoped).filter(item => matchesQuery(basename(item.path))) : [];
    $('browser-sources').hidden = !sources.length;
    $('browser-source-list').replaceChildren(...sources.map(source => createSourceRow({ api, el, icon, button, basename, wrap }, source)));
    const seen = new Set();
    const matches = relevant.flatMap(jobArtifacts).filter(item => {
      const key = `${item.folder}\0${item.file}`;
      if (seen.has(key) || !matchesQuery(basename(item.file), item.source, item.ext)) return false;
      seen.add(key);
      return true;
    });
    matches.sort((a, b) => Number(b.ext === 'pdf') - Number(a.ext === 'pdf') || Number(b.id === job?.id) - Number(a.id === job?.id));
    const visible = active.jobId ? matches : matches.slice(0, query ? 48 : 9);
    $('browser-heading').textContent = active.jobId ? '输出内容' : query ? '搜索结果' : '最近产物';
    $('browse-count').textContent = (query || active.jobId) ? `${visible.length < matches.length ? `${visible.length} / ` : ''}${matches.length} 个` : '';
    const tiles = visible.map(({ id, index, file, ext, source }) => {
      const item = button('', 'file-tile', wrap(event => openArtifact({ id, index, file }, event.currentTarget)));
      item.dataset.ext = ext;
      item.title = `${basename(file)} · ${source}`;
      item.setAttribute('aria-label', `${previewable(ext) ? '预览' : '打开'} ${basename(file)}（${source}）`);
      const cover = el('span', 'file-tile-cover');
      const sheet = el('span', 'file-tile-sheet');
      sheet.append(icon(fileIcon(ext)), el('small', '', ext.toUpperCase()));
      cover.append(sheet);
      item.append(cover, el('span', 'file-tile-name', basename(file)), el('span', 'file-tile-source', source));
      return item;
    });
    const empty = query ? '没有找到匹配的产物。' : active.jobId ? '此任务暂无产物。' : '完成任务后，生成的零件、装配与工程图会自动归档在这里。';
    if (tiles.length) {
      $('browser-files').replaceChildren(...tiles);
    } else {
      const box = emptyResult(empty);
      if (!query && !active.jobId) {
        const tags = el('div', 'empty-format-tags');
        for (const ext of ['SLDPRT', 'SLDASM', 'DWG', 'PDF']) tags.append(el('span', 'empty-format-tag', ext));
        box.append(tags);
      }
      $('browser-files').replaceChildren(box);
    }
  }

  async function loadText(tab) {
    const marker = { tab };
    currentText = marker;
    $('text-title').textContent = $('text-title').title = tab.label;
    $('text-message').textContent = tab.arg.chat ? '正在打开文件…' : '正在打开执行报告…';
    $('text-message').hidden = false;
    $('text-data').hidden = true;
    try {
      const text = tab.arg.chat ? decodeText(await api.invoke('chat-file-bytes', { id: tab.arg.id, file: tab.arg.file }))
        : await api.invoke('artifact-text', tab.arg);
      if (currentText !== marker) return;
      $('text-data').textContent = text;
      $('text-data').hidden = false;
      $('text-message').hidden = true;
      $('text-data').parentElement.scrollTop = 0;
    } catch { if (currentText === marker) $('text-message').textContent = '无法预览此文件，可以在系统中打开原件。'; }
  }

  async function loadPdf(tab) {
    const marker = { tab, revision: 0 };
    pdf = marker;
    $('pdf-title').textContent = $('pdf-title').title = tab.label;
    $('pdf-count').textContent = '';
    $('pdf-prev').disabled = $('pdf-next').disabled = $('pdf-fit').disabled = true;
    updateFit(tab);
    showPdfMessage('正在打开 PDF…');
    try {
      const library = await import('./vendor/pdf.mjs');
      if (pdf !== marker) return;
      library.GlobalWorkerOptions.workerSrc = new URL('./vendor/pdf.worker.mjs', import.meta.url).href;
      const data = tab.arg.chat ? await api.invoke('chat-file-bytes', { id: tab.arg.id, file: tab.arg.file }) : await api.invoke('pdf-bytes', tab.arg);
      if (pdf !== marker) return;
      marker.loading = library.getDocument({ data: new Uint8Array(data), cMapUrl: new URL('./vendor/cmaps/', import.meta.url).href,
        standardFontDataUrl: new URL('./vendor/standard_fonts/', import.meta.url).href,
        cMapPacked: true, isEvalSupported: false, useWasm: false, useSystemFonts: true });
      marker.doc = await marker.loading.promise;
      if (pdf === marker) await drawPdf(marker);
    } catch { if (pdf === marker) previewUnavailable(); }
  }

  function showPdfMessage(message) {
    $('pdf-message').textContent = message;
    $('pdf-message').hidden = false;
    $('pdf-canvas').hidden = true;
  }

  function previewUnavailable() { showPdfMessage('无法预览此文件。可以在系统中打开原件。'); }

  function updateFit(tab) {
    $('pdf-body').dataset.fit = String(tab.fit);
    $('pdf-fit').textContent = tab.fit ? '适合宽度' : '显示整页';
  }

  async function drawPdf(marker) {
    const body = $('pdf-body');
    if (!marker?.doc || pdf !== marker || !body.clientWidth || !body.clientHeight) return;
    const { tab } = marker;
    const key = `${body.clientWidth}/${body.clientHeight}/${tab.page}/${tab.fit}/${window.devicePixelRatio}`;
    if (key === marker.sizeKey) return;
    marker.sizeKey = key;
    const revision = ++marker.revision;
    const current = () => pdf === marker && revision === marker.revision;
    try {
      if (marker.render) { marker.render.cancel(); await marker.render.promise.catch(() => {}); }
      if (!current()) return;
      const page = await marker.doc.getPage(tab.page);
      if (!current()) return;
      const model = page.getViewport({ scale: 1 });
      const width = Math.max(1, body.clientWidth - 26);
      const height = Math.max(1, body.clientHeight - 26);
      const scale = Math.min(width / model.width, tab.fit ? height / model.height : Infinity);
      const pixels = Math.min(2, Math.max(1.55, window.devicePixelRatio || 1));
      const viewport = page.getViewport({ scale: scale * pixels });
      const canvas = $('pdf-canvas');
      canvas.style.width = `${Math.floor(model.width * scale)}px`;
      canvas.width = Math.ceil(viewport.width);
      canvas.height = Math.ceil(viewport.height);
      $('pdf-prev').disabled = $('pdf-next').disabled = true;
      marker.render = page.render({ canvas, viewport, background: 'white' });
      await marker.render.promise;
      if (!current()) return;
      $('pdf-message').hidden = true;
      canvas.hidden = false;
      $('pdf-fit').disabled = false;
      $('pdf-count').textContent = `${tab.page} / ${marker.doc.numPages}`;
      $('pdf-prev').disabled = tab.page <= 1;
      $('pdf-next').disabled = tab.page >= marker.doc.numPages;
      body.scrollTop = 0;
    } catch {
      if (current()) { marker.sizeKey = null; previewUnavailable(); }
    }
  }

  function movePage(add) {
    const marker = pdf;
    if (!marker?.doc) return;
    const page = marker.tab.page + add;
    if (page < 1 || page > marker.doc.numPages) return;
    marker.tab.page = page;
    void drawPdf(marker);
  }

  function bind() {
    $('tab-add').addEventListener('click', wrap(() => {
      activate(createTab('files', { label: '新标签页', query: '' }));
      $('file-search').focus({ preventScroll: true });
    }));
    $('file-tabs').addEventListener('wheel', event => {
      const strip = event.currentTarget;
      if (event.ctrlKey || event.deltaX || !event.deltaY || strip.scrollWidth <= strip.clientWidth) return;
      strip.scrollLeft += event.deltaY * (event.deltaMode === 1 ? 14 : 1);
      event.preventDefault();
    }, { passive: false });
    $('file-tabs').addEventListener('keydown', event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.target.getAttribute('role') !== 'tab') return;
      const index = tabs.indexOf(active);
      const keys = { ArrowLeft: (index - 1 + tabs.length) % tabs.length, ArrowRight: (index + 1) % tabs.length, Home: 0, End: tabs.length - 1 };
      if (Object.hasOwn(keys, event.key)) { event.preventDefault(); activate(tabs[keys[event.key]], true); }
      if (event.key === 'Delete' && active.id !== 'files') { event.preventDefault(); closeTab(active); }
    });
    $('file-search').addEventListener('input', event => { active.query = event.target.value; renderFiles(); });
    $('browse-details').addEventListener('click', wrap(e => openDetails('progress', e.currentTarget)));
    $('browse-environment').addEventListener('click', wrap(e => openDetails('environment', e.currentTarget)));
    $('pdf-prev').addEventListener('click', () => movePage(-1));
    $('pdf-next').addEventListener('click', () => movePage(1));
    $('pdf-fit').addEventListener('click', () => {
      if (!pdf?.doc) return;
      pdf.tab.fit = !pdf.tab.fit;
      updateFit(pdf.tab);
      void drawPdf(pdf);
    });
    $('text-external').addEventListener('click', wrap(() => active.kind === 'text' && external(active.arg)));
    $('pdf-external').addEventListener('click', wrap(() => pdf && external(pdf.tab.arg)));
    new ResizeObserver(() => {
      if (!pdf) return;
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => void drawPdf(pdf), 100);
    }).observe($('pdf-body'));
    activate(active);
  }

  // Close previews of a conversation file that was deleted or renamed.
  function forget(file) {
    for (const tab of tabs.filter(item => item.arg?.chat && item.arg.file === file)) closeTab(tab);
  }
  function openChatFiles(trigger) {
    const tab = tabs.find(item => item.id === 'files') || tabs[0];
    openRail(trigger);
    activate(tab, true);
  }
  function openSideChat(trigger) {
    const tab = tabs.find(item => item.kind === 'sidechat') || createTab('sidechat', { label: '侧边子对话' });
    openRail(trigger);
    activate(tab, false);
  }
  function closeSideChat() {
    const tab = tabs.find(item => item.kind === 'sidechat');
    if (tab) closeTab(tab);
  }
  function isSideChatActive() {
    return active.kind === 'sidechat';
  }
  return { bind, openDetails, openFiles, openArtifact, renderFiles, focusActive, forget, openChatFiles, openSideChat, closeSideChat, isSideChatActive };
}
