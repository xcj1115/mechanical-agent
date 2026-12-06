const order = ['pdf', 'dwg', 'sldprt', 'slddrw', 'dxf', 'json'];
export const fileExtension = file => file.split('.').at(-1).toLowerCase();
export const fileIcon = ext => ['sldprt', 'sldasm'].includes(ext) ? 'cube' : ['png', 'jpg', 'jpeg', 'webp', 'bmp', 'tif', 'tiff'].includes(ext) ? 'image' : 'drawing';
export const previewable = ext => ext === 'pdf' || ext === 'json';

export function jobArtifacts(job) {
  const rows = (job?.results || []).flatMap((row, index) => row.folder ? (row.files || []).flatMap(file => {
    const ext = fileExtension(file);
    return order.includes(ext) ? [{ id: job.id, index, file, ext, source: row.source || job.title, folder: row.folder }] : [];
  }) : []);
  return rows.sort((a, b) => order.indexOf(a.ext) - order.indexOf(b.ext));
}

export function jobSources(job) {
  const sources = job.sources.map((path, index) => ({ path, arg: { id: job.id, index } }));
  if (job.attachment?.path) sources.push({ path: job.attachment.path, arg: { id: job.id, attachment: true } });
  return sources;
}

export function createSourceRow({ api, el, icon, button, basename, wrap }, { path, arg }) {
  const name = basename(path);
  const ext = fileExtension(name);
  const glyph = fileIcon(ext);
  const row = arg ? button('', 'summary-row', wrap(() => api.invoke('open-source', arg)), glyph) : el('div', 'summary-row');
  row.title = path;
  if (arg) row.setAttribute('aria-label', `打开来源 ${name}`);
  else row.append(icon(glyph));
  row.append(el('span', '', name));
  if (arg) row.append(icon('external'));
  return row;
}

export function createTaskSummary({ $, api, el, icon, button, basename, wrap, selectedJob, draft, openArtifact, openFiles, openLog }) {
  const summary = $('task-summary');
  const toggle = $('summary-toggle');
  let scope;
  function setOpen(value, focus = false) {
    summary.hidden = !value;
    toggle.setAttribute('aria-expanded', String(value));
    if (value) render();
    if (focus) toggle.focus({ preventScroll: true });
  }

  function render() {
    if (summary.hidden) return;
    const job = selectedJob();
    const id = job?.id || 'draft';
    if (id !== scope) {
      $('summary-plan').open = false;
      $('summary-outputs').open = false;
      scope = id;
    }
    const steps = [...new Set((job?.log || []).map(item => item.label).filter(label => label && !['开始处理', '任务记录'].includes(label)))];
    $('summary-plan').hidden = !steps.length;
    $('summary-steps').replaceChildren(...steps.slice(0, 10).map(label => el('li', '', label)));
    const outputs = jobArtifacts(job);
    $('summary-output-label').textContent = `输出内容 · ${outputs.length}`;
    const outputRows = outputs.slice(0, 5).map(({ id, index, file, ext, source }) => {
      const name = basename(file);
      const action = button('', 'summary-row', wrap(event => {
        const opened = openArtifact({ id, index, file }, event.currentTarget);
        setOpen(false);
        return opened;
      }), fileIcon(ext));
      action.title = `${name} · ${source}`;
      action.setAttribute('aria-label', `${previewable(ext) ? '预览' : '打开'} ${name}`);
      action.dataset.ext = ext;
      action.append(el('span', '', name), icon(previewable(ext) ? 'right' : 'external'));
      return action;
    });
    if (outputs.length > outputRows.length) outputRows.push(el('p', 'summary-empty', `另有 ${outputs.length - outputRows.length} 个文件`));
    $('summary-output-list').replaceChildren(...(outputs.length ? outputRows : [el('p', 'summary-empty', '暂无输出文件。')]));
    const sources = job ? jobSources(job) : draft().map(path => ({ path }));
    const sourceRows = sources.slice(0, 4).map(source => createSourceRow({ api, el, icon, button, basename, wrap }, source));
    if (sources.length > sourceRows.length) sourceRows.push(el('p', 'summary-empty', `另有 ${sources.length - sourceRows.length} 个来源`));
    $('summary-source-label').textContent = sources.length ? `来源 · ${sources.length}` : '来源';
    $('summary-source-list').replaceChildren(...(sources.length ? sourceRows : [el('p', 'summary-empty', '暂无源图纸或模型。')]));
    $('summary-add').hidden = !!job;
    $('summary-actions').hidden = !job;
  }

  function bind() {
    toggle.addEventListener('click', () => setOpen(summary.hidden));
    $('summary-add').addEventListener('click', () => $('drop').click());
    $('summary-all').addEventListener('click', wrap(event => {
      const job = selectedJob();
      if (!job) return;
      openFiles(job, toggle);
      setOpen(false);
    }));
    $('summary-log').addEventListener('click', wrap(() => {
      openLog(toggle);
      setOpen(false);
    }));
    document.addEventListener('pointerdown', event => {
      if (!summary.hidden && !summary.contains(event.target) && !toggle.contains(event.target)) setOpen(false);
    });
  }
  function dismiss(focus = false) {
    if (summary.hidden) return false;
    setOpen(false, focus);
    return true;
  }
  return { bind, dismiss, render };
}
