// Chat attachments from drag and drop, paste and the file button.
export function clipboardFiles(data) {
  const files = [...(data?.files || [])];
  return files.length ? files : [...(data?.items || [])]
    .filter(item => item.kind === 'file').map(item => item.getAsFile()).filter(Boolean);
}
const TEXT_LIMIT = 200_000;
const PAGE_LIMIT = 300;
const SCAN_PAGES = 3;
const size = value => value >= 1_048_576 ? `${(value / 1_048_576).toFixed(1)} MB` : `${Math.max(1, Math.round(value / 1024))} KB`;
let pdfLibrary;

async function pdfjs() {
  if (!pdfLibrary) {
    pdfLibrary = import('./vendor/pdf.mjs').then(library => {
      library.GlobalWorkerOptions.workerSrc = new URL('./vendor/pdf.worker.mjs', import.meta.url).href;
      return library;
    });
  }
  return pdfLibrary;
}

async function renderPage(page) {
  const base = page.getViewport({ scale: 1 });
  const viewport = page.getViewport({ scale: Math.min(2.5, 1600 / Math.max(base.width, base.height)) });
  const canvas = document.createElement('canvas');
  canvas.width = Math.ceil(viewport.width);
  canvas.height = Math.ceil(viewport.height);
  const context = canvas.getContext('2d');
  context.fillStyle = '#fff';
  context.fillRect(0, 0, canvas.width, canvas.height);
  await page.render({ canvasContext: context, viewport }).promise;
  const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
  return new Uint8Array(await blob.arrayBuffer());
}

// Text from the PDF text layer; drawings exported as vectors or scans have none, so render pages as images.
async function readPdf(file, api) {
  const library = await pdfjs();
  const task = library.getDocument({ data: file.bytes, cMapUrl: new URL('./vendor/cmaps/', import.meta.url).href,
    cMapPacked: true, standardFontDataUrl: new URL('./vendor/standard_fonts/', import.meta.url).href });
  const document_ = await task.promise;
  try {
    const parts = [];
    let length = 0;
    const pages = Math.min(document_.numPages, PAGE_LIMIT);
    for (let index = 1; index <= pages && length < TEXT_LIMIT; index++) {
      const content = await (await document_.getPage(index)).getTextContent();
      const text = content.items.map(item => `${item.str || ''}${item.hasEOL ? '\n' : ''}`).join('').trim();
      if (text) { parts.push(`## 第 ${index} 页\n${text}`); length += text.length; }
    }
    const text = parts.join('\n\n');
    if (text.replace(/## 第 \d+ 页/g, '').trim().length >= 20) {
      const truncated = text.length > TEXT_LIMIT || document_.numPages > PAGE_LIMIT;
      return { files: [{ kind: 'text', name: file.name, path: file.path, size: file.size, text: text.slice(0, TEXT_LIMIT),
        source: 'pdf', note: `共 ${document_.numPages} 页`, ...(truncated ? { truncated: true } : {}) }], notice: '' };
    }
    const images = [];
    for (let index = 1; index <= Math.min(document_.numPages, SCAN_PAGES); index++)
      images.push({ name: `${file.name.replace(/\.pdf$/i, '')}-第${index}页.png`, bytes: await renderPage(await document_.getPage(index)) });
    const result = await api.invoke('chat-attach-bytes', images);
    const more = document_.numPages > SCAN_PAGES ? `，只转换了前 ${SCAN_PAGES} 页` : '';
    return { files: result.files, errors: result.errors,
      notice: `${file.name} 没有文字层（常见于扫描件或 CAD 导出的图纸），已转成图片${more}，需要支持图片的模型。` };
  } finally { void task.destroy(); }
}

export function createChatAttachments({ $, api, state, showToast, errorText, render, visionModel, active }) {
  const LIMIT = 8;

  async function accept(result) {
    const notices = [...(result.errors || [])];
    const added = [];
    for (const file of result.files || []) {
      if (file.kind !== 'pdf') { added.push(file); continue; }
      try {
        const pdf = await readPdf(file, api);
        added.push(...pdf.files);
        notices.push(...(pdf.errors || []));
        if (pdf.notice) notices.push(pdf.notice);
      } catch (error) { notices.push(`${file.name} 无法读取：${errorText(error)}`); }
    }
    const room = LIMIT - state.chatFiles.length;
    if (added.length > room) notices.push(`每条消息最多 ${LIMIT} 个附件，已忽略 ${added.length - Math.max(0, room)} 个。`);
    state.chatFiles = [...state.chatFiles, ...added.slice(0, Math.max(0, room))];
    if (added.some(file => file.kind === 'image') && !visionModel())
      notices.push('当前模型未标记为支持图片。请换用视觉模型，或在「模型与 API → 详情」中开启图片输入。');
    if (notices.length) showToast(notices.join(' '), !added.length);
    return added.length;
  }

  async function run(task) {
    state.chatReading++;
    render();
    try { return await accept(await task()); }
    catch (error) { showToast(errorText(error), true); return 0; }
    finally { state.chatReading--; render(); $('chat-notes').focus({ preventScroll: true }); }
  }

  // Files dragged from Explorer carry a path; screenshots and browser drags only carry bytes.
  async function fromFiles(list) {
    const files = [...list];
    if (!files.length) return 0;
    const paths = [], copies = [];
    for (const file of files) {
      const where = api.filePath(file);
      if (where) paths.push(where);
      else copies.push(file);
    }
    return run(async () => {
      const results = [];
      if (paths.length) results.push(await api.invoke('chat-attach-paths', paths));
      if (copies.length) {
        const tooLarge = copies.filter(file => file.size > 25_000_000);
        const bytes = await Promise.all(copies.filter(file => file.size <= 25_000_000)
          .map(async file => ({ name: file.name || '粘贴的图片.png', bytes: new Uint8Array(await file.arrayBuffer()) })));
        if (bytes.length) results.push(await api.invoke('chat-attach-bytes', bytes));
        if (tooLarge.length) results.push({ files: [], errors: tooLarge.map(file => `${file.name} 超过 25 MB。`) });
      }
      return { files: results.flatMap(item => item.files), errors: results.flatMap(item => item.errors) };
    });
  }

  function hasFiles(event) { return [...(event.dataTransfer?.types || [])].includes('Files'); }

  function bind() {
    const zone = $('work-page');
    const composer = $('composer');
    let depth = 0;
    const clear = () => { depth = 0; zone.classList.remove('chat-dragging'); composer.classList.remove('dragging'); };
    zone.addEventListener('dragenter', event => {
      if (!active() || !hasFiles(event)) return;
      event.preventDefault();
      depth++;
      zone.classList.add('chat-dragging');
      composer.classList.add('dragging');
    });
    zone.addEventListener('dragover', event => {
      if (!active() || !hasFiles(event)) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'copy';
    });
    zone.addEventListener('dragleave', event => {
      if (!active() || !hasFiles(event)) return;
      if (--depth <= 0 || !zone.contains(event.relatedTarget)) clear();
    });
    zone.addEventListener('drop', event => {
      if (!active()) return;
      event.preventDefault();
      event.stopPropagation();
      clear();
      void fromFiles(event.dataTransfer.files);
    }, true);
    $('chat-notes').addEventListener('paste', event => {
      if (!active()) return;
      const files = clipboardFiles(event.clipboardData);
      if (files.length) {
        event.preventDefault();
        void fromFiles(files);
      } else if (!event.clipboardData?.getData('text/plain')) {
        event.preventDefault();
        void run(async () => {
          const paths = await api.invoke('clipboard-files');
          return paths.length ? api.invoke('chat-attach-paths', paths) : { files: [], errors: [] };
        });
      }
    });
    window.addEventListener('blur', clear);
  }

  return { bind, pick: () => run(() => api.invoke('chat-attach')), fromFiles, describe: file =>
    [file.kind === 'image' ? '图片' : ({ pdf: 'PDF', cad: 'CAD 摘要', docx: 'Word', xlsx: 'Excel', pptx: 'PowerPoint' })[file.source] || '文本',
      file.note, file.size ? size(file.size) : '', file.truncated ? '已截断' : ''].filter(Boolean).join(' · ') };
}
