import { createFilePanel } from './file-panel.mjs';
import { createChatView } from './chat-view.mjs';
import { createProjectSidebar } from './project-sidebar.mjs';
import { createPaneLayout } from './pane-layout.mjs';
import { createInferencePicker, effortLabels, modelSummary, routeSelection } from './inference-picker.mjs';
import { createSessionActions } from './session-actions.mjs';
import { createSlashCommands } from './slash-commands.mjs';
import { clipboardFiles, createChatAttachments } from './chat-attachments.mjs';
import { createConversationFiles, imageUrl } from './conversation-files.mjs';
import { tokens } from './chat-view.mjs';
import { readPreferences, bindPreferences } from './preferences.mjs';
import { createProviderManager, createSettingsNavigation } from './provider-manager.mjs';
import { createTaskSummary, fileExtension, fileIcon, previewable } from './task-summary.mjs';
import { createCadPreview } from './cad-preview.mjs';
import { createSideChat } from './side-chat.mjs';

const api = window.desktop;
const $ = id => document.getElementById(id);
const all = selector => [...document.querySelectorAll(selector)];
const cadPreview = createCadPreview($, api);
const basename = value => String(value ?? '').split(/[/\\]/).at(-1);
const errorText = error => String(error?.message || error).replace(/^Error invoking remote method '[^']+': (?:Error: )?/, '');
const allowed = { sw_to_cad: /\.(sldprt|sldasm)$/i, cad_to_sw: /\.(dwg|dxf|pdf|jpe?g|png|webp|bmp|tiff?)$/i };
const pdfFile = file => /\.pdf$/i.test(file || '');
const photoFile = file => /\.(jpe?g|png|webp|bmp|tiff?)$/i.test(file || '');
const visualDrawing = file => pdfFile(file) || photoFile(file);
const labels = { running: '运行中', stopping: '停止中', complete: '已完成', partial: '部分完成',
  failed: '未完成', cancelled: '已停止', interrupted: '已中断' };
const moduleNames = { sw_to_cad: '模型出图', cad_to_sw: '图纸建模' };
const modeNames = { local: '本地执行', models: '模型协作' };
const roles = { interpret: '输入理解', plan: '方案规划', review: '结果复核' };
const paths = {
  'arrow-back': '<path d="M19 12H5m6 6-6-6 6-6"/>',
  chip: '<rect x="5" y="5" width="14" height="14" rx="3"/><rect x="9" y="9" width="6" height="6" rx="1"/><path d="M9 2v3m6-3v3M9 19v3m6-3v3M2 9h3m-3 6h3m14-6h3m-3 6h3"/>',
  left: '<path d="m15 6-6 6 6 6"/>', right: '<path d="m9 6 6 6-6 6"/>',
  expand: '<path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5"/>',
  shrink: '<path d="M4 9h5V4m11 5h-5V4M9 20v-5H4m11 5v-5h5"/>',
  home: '<path d="m3 10 9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/>',
  settings: '<path d="m10 3-.6 2.4-1.7.9-2.3-.7-2 3.4L5 10.7v2.6l-1.6 1.7 2 3.4 2.3-.7 1.7.9.6 2.4h4l.6-2.4 1.7-.9 2.3.7 2-3.4-1.6-1.7v-2.6l1.6-1.7-2-3.4-2.3.7-1.7-.9L14 3z"/><circle cx="12" cy="12" r="2.7"/>',
  sidebar: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M9 4v16"/>',
  panel: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M15 4v16"/>',
  compose: '<path d="M11 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-5M10 14l1-4 7-7a2 2 0 1 1 3 3l-7 7z"/>',
  search: '<circle cx="10.5" cy="10.5" r="5.5"/><path d="m15 15 5 5"/>',
  monitor: '<rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8m-4-4v4"/>',
  terminal: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m7 9 3 3-3 3m6 0h4"/>',
  chat: '<path d="M20 11.6A7.6 7.6 0 0 1 12 19a8 8 0 0 1-3.2-.6L4 20l1.5-4.3A7 7 0 0 1 4 11.6 7.6 7.6 0 0 1 12 4a7.6 7.6 0 0 1 8 7.6Z"/>',
  down: '<path d="m6 9 6 6 6-6"/>', up: '<path d="M12 19V5m-6 6 6-6 6 6"/>',
  activity: '<circle cx="12" cy="12" r="7"/><path d="M12 8v4l2 2"/>',
  plus: '<path d="M12 5v14M5 12h14"/>', grid: '<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><rect x="14" y="14" width="7" height="7" rx="1"/>',
  history: '<path d="M3 12a9 9 0 1 0 2.5-6M3 4v5h5m4-2v5l3 2"/>', sliders: '<path d="M4 7h8m4 0h4M4 17h4m4 0h8"/><circle cx="14" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
  drawing: '<path d="M14 2H5a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V9Zm0 0v7h7M7 13h10m-10 4h6"/>',
  cube: '<path d="m12 3 9 5v8l-9 5-9-5V8Zm0 9 9-4M3 8l9 4v9"/>', check: '<path d="m4 12 5 5L20 6"/>',
  bolt: '<path d="m13 2-9 12h7l-1 8 10-12h-7z"/>', layers: '<path d="m12 3 9 5-9 5-9-5zm9 9-9 5-9-5m18 4-9 5-9-5"/>',

  paperclip: '<path d="m8 13 5-5a2.6 2.6 0 0 1 4 4l-7 7a4.5 4.5 0 0 1-6.4-6.4l8-8a5.5 5.5 0 0 1 7.8 7.8l-7.5 7.5"/>',
  upload: '<path d="M4 16v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3M12 16V3L7 8m5-5 5 5"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  folder: '<path d="M3 7a2 2 0 0 1 2-2h5l2 2h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>',
  chevron: '<path d="m9 5 7 7-7 7"/>', arrow: '<path d="M4 12h15m-6-6 6 6-6 6"/>',
  shield: '<path d="m12 2 8 4v5c0 5.5-4.5 8.7-8 11-3.5-2.3-8-5.5-8-11V6z"/><path d="m8 12 3 3 5-5"/>',
  refresh: '<path d="M20 7v5h-5M4 17v-5h5m-3 6a8 8 0 1 0 0-12"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>', close: '<path d="m6 6 12 12M18 6 6 18"/>',
  external: '<path d="M13 4h7v7m0-7-9 9m1-9H5a1 1 0 0 0-1 1v14a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-7"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9" r="1.5"/><path d="m4 17 5-4 3 2 3-4 5 6"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
  moon: '<path d="M20.5 15A8.6 8.6 0 0 1 9 3.5 9 9 0 1 0 20.5 15Z"/>',
  keyboard: '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10h1m3.5 0h1m3.5 0h1M7 14h1m3 0h6"/>',
  inbox: '<path d="m3 13 4-8h10l4 8v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zm0 0h5l2 3h4l2-3h5"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  branch: '<circle cx="6" cy="5" r="2"/><circle cx="6" cy="19" r="2"/><circle cx="18" cy="8" r="2"/><path d="M6 7v10m12-7c0 4-6 3-11 8"/>',
  pin: '<path d="M9 4h6l-1 6 4 3v2H6v-2l4-3zM12 15v6"/>',
  archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v10a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1V9m-9 4h4"/>',
  trash: '<path d="M4 7h16m-10 4v6m4-6v6M6 7l1 13h10l1-13M9 7V4h6v3"/>',
  download: '<path d="M12 4v11m-5-5 5 5 5-5M5 20h14"/>'
};
const preferences = readPreferences();
let fallbackOutput = '';
let routeSaving = false;
let pdfScanToken = 0;
let pdfPreviewToken = 0;
function emptyPdfScan() {
  return {
    token: 0, file: '', phase: 'idle', splitDir: '',
    splitResult: null, indexResult: null,
    selectedFiles: new Set(), progressText: '', error: ''
  };
}
const state = {
  module: preferences.module, mode: preferences.mode, page: 'work', sources: [], output: preferences.output, spec: '', image: '',
  taskInference: null, pdfScan: emptyPdfScan(), autoAssemble: false,
  history: [], projects: [], draftKind: 'cad', draftProject: '', selected: '', active: '', pending: false,
  chatPending: false, chatFiles: [], chatReading: 0, editing: null, queued: {}, historyFilter: 'all', agentPrefs: {},
  profiles: [], providers: [], routes: {}, workflowStages: {}, acceptanceRules: {}, routeDrafts: {}, routeModule: 'sw_to_cad',
  sidebarOpen: true, railOpen: preferences.panel === 'open', railExpanded: false
};

function el(name, klass, text) {
  const node = document.createElement(name);
  if (klass) node.className = klass;
  if (text !== undefined) node.textContent = text;
  return node;
}
function icon(name) {
  const container = el('i');
  container.dataset.icon = name;
  attachIcon(container);
  return container;
}
function attachIcon(node) {
  node.setAttribute('aria-hidden', 'true');
  node.innerHTML = `<svg viewBox="0 0 24 24" class="icon" xmlns="http://www.w3.org/2000/svg">${paths[node.dataset.icon] || ''}</svg>`;
}
function button(text, css, action, glyph) {
  const b = el('button', css);
  b.type = 'button';
  if (glyph) b.append(icon(glyph));
  if (text) b.append(document.createTextNode(text));
  b.addEventListener('click', action);
  return b;
}
function allowPress(selector, value, attribute) {
  all(selector).forEach(b => b.setAttribute('aria-pressed', String(b.dataset[attribute] === value)));
}
function dot(status) { const d = el('span', 'status-dot'); d.dataset.state = status; return d; }
function badge(status, text = labels[status] || '等待任务') { const b = el('span', 'status-badge', text); b.dataset.state = status || ''; return b; }
function showToast(message, isError = false, action = null) {
  const node = $('toast');
  const control = $('toast-action');
  clearTimeout(showToast.timer);
  node.hidden = false;
  $('toast-text').textContent = message;
  node.dataset.error = String(isError);
  control.hidden = !action;
  control.textContent = action?.label || '';
  control.onclick = action ? () => { node.hidden = true; Promise.resolve(action.run()).catch(error => showToast(errorText(error), true)); } : null;
  showToast.timer = setTimeout(() => { node.hidden = true; }, action ? 8000 : 5500);
}
function showError(message = '', focus = false) {
  const node = $('task-error');
  node.textContent = message;
  node.hidden = !message;
  if (focus && message) node.focus();
}
function formNotice(id, text = '', fault = false) {
  const node = $(id); node.textContent = text; node.dataset.error = String(fault);
}
function wrap(action) {
  const report = error => showToast(errorText(error), true);
  return (...args) => {
    try { return Promise.resolve(action(...args)).catch(report); }
    catch (error) { report(error); }
  };
}

const filePanel = createFilePanel({ $, api, el, icon, button, basename, emptyResult, wrap, history: () => state.history,
  selectedJob, openRail: trigger => setRail(true, trigger), onTabChange: () => sideChat?.render(true) });
const taskSummary = createTaskSummary({ $, api, el, icon, button, basename, wrap, selectedJob,
  draft: () => [...state.sources, (state.mode === 'models' ? state.image : state.module === 'cad_to_sw' ? state.spec : '')].filter(Boolean),
  openArtifact: filePanel.openArtifact, openFiles: filePanel.openFiles, openLog: trigger => filePanel.openDetails('progress', trigger) });
const isChatView = () => state.selected ? selectedJob()?.mode === 'chat' : state.draftKind === 'chat';
const projectFor = id => state.projects.find(project => project.id === id);
const currentProject = () => projectFor(state.selected ? selectedJob()?.projectId : state.draftProject);
const chatView = createChatView({ $, el, icon, button, actions: {
  copy: wrap(async (text, note = '已复制。') => { await api.invoke('copy-text', text); showToast(note); }),
  openLink: wrap(url => api.invoke('open-external', url)),
  edit: (job, index, message) => startEdit(job, index, message),
  regenerate: wrap((job, index) => sendChat({ rewind: index, message: job.messages[index].content, attachments: job.messages[index].attachments })),
  openFile: (job, item, trigger) => conversationFiles.preview(job, item, trigger),
  approve: wrap(async (job, step, answer) => {
    await api.invoke('chat-approve', { id: job.id, step: step.id, answer });
    if (answer === 'always') showToast('本对话中这类操作将不再询问。');
  }),
  fork: wrap(async (job, upto) => {
    const copy = await api.invoke('chat-fork', { id: job.id, upto });
    rememberJob(copy); selectThread(copy.id); showToast('已创建分支，可以从这里换个方向继续。');
  })
} });
const sessionActions = createSessionActions({ $, el, icon, api, wrap, showToast, errorText, history: () => state.history,
  onChange(job, warn) { if (job) replaceJob(job); renderAll(); if (warn) warning(warn); },
  onRemoved(ids, warn) {
    state.history = state.history.filter(job => !ids.includes(job.id));
    if (ids.includes(state.selected)) setSelection('');
    renderAll(); warning(warn);
  },
  onOpen: id => selectThread(id) });
const projectSidebar = createProjectSidebar({ $, el, icon, button, taskRow: historyRow, wrap,
  onAdd: addProject, onRemove: removeProject, onStart: id => newTask(null, id), onChat: id => newChat(id) });
const navigation = [{ page: 'work', selected: '', kind: 'cad', project: '' }];
let navIndex = 0;
let railTrigger;
const templateNames = { a3: 'A3 横向', a4: 'A4 纵向' };
let templateBusy = false;
const shell = $('shell');
let lastAppPage = 'work';
let lastSettingsPanel = 'general';
const providerManager = createProviderManager({ $, all, api, el, icon, button, formNotice, errorText, acceptSettings,
  routes: () => state.routes });
const settingsNavigation = createSettingsNavigation({ $, all, onBack: () => page(lastAppPage),
  onSelect: panel => {
    lastSettingsPanel = panel;
    if (panel === 'routes') renderRoutes();
    if (panel === 'templates') void drawingTemplates();
    if (panel === 'cad') void refreshCAD();
  } });
function openSettings(panel) {
  const alreadyOpen = state.page === 'settings';
  lastSettingsPanel = panel;
  if (!alreadyOpen) page('settings');
  else { settingsNavigation.reset(); settingsNavigation.show(panel); }
}
const inferencePicker = createInferencePicker({ $, el, icon, button, state, isChat: isChatView, openSettings, onSelect: () => {
  if (isChatView()) { showError(); renderForm(); return; }
  state.mode = 'models';
  showError(state.sources.length > limit() ? '模型协作只接受一个文件。请移除多余文件。' : '');
  renderForm(); renderRail();
} });
function sideInference() {
  const chatInf = inferencePicker.selection('chat');
  if (chatInf.modelId) return chatInf;
  const curInf = inferencePicker.selection();
  if (curInf.modelId) return curInf;
  const first = state.profiles[0];
  return first ? { modelId: first.id, effort: 'default' } : { modelId: '', effort: 'default' };
}
function sideModelMeta(id) {
  const profile = state.profiles.find(row => row.id === id);
  if (!profile) return null;
  const provider = state.providers.find(group => (group.models || []).some(row => row.id === id) || (group.members || []).includes(id));
  return { label: profile.details?.label || profile.model || '', provider: provider?.name || '' };
}
const sideChat = createSideChat({
  $, el, icon, button, api,
  getState: () => state,
  getMainJob: selectedJob,
  getInference: sideInference,
  getModelMeta: sideModelMeta,
  openSideTab: trigger => filePanel.openSideChat(trigger),
  closeSideTab: () => filePanel.closeSideChat(),
  isSideVisible: () => state.page === 'work' && state.railOpen && filePanel.isSideChatActive(),
  onJobCreated: job => { replaceJob(job); renderHistory(); renderThread(); renderForm(); },
  onPromoteToMain: id => { state.draftKind = 'chat'; page('work'); selectThread(id); },
  actions: {
    copy: wrap(async (text, note = '已复制。') => { await api.invoke('copy-text', text); showToast(note); }),
    openLink: wrap(url => api.invoke('open-external', url)),
    approve: wrap(async (job, step, answer) => {
      await api.invoke('chat-approve', { id: job.id, step: step.id, answer });
      if (answer === 'always') showToast('本对话中这类操作将不再询问。');
    })
  },
  showToast,
  errorText
});
const panes = createPaneLayout(shell, { sidebar: $('sidebar-divider'), rail: $('rail-divider') }, applyRail);
function renderCadPreview() {
  const job = state.history.find(item => item.id === state.active);
  const native = job?.mode === 'local' || job?.module === 'sw_to_cad' || visualDrawing(job?.sources[0]);
  cadPreview.update(native ? job.id : '', !$('rail').hidden);
}
function applyRail() {
  const wasOverlay = shell.classList.contains('rail-overlay');
  // Settings temporarily uses the whole workspace without changing its pane state.
  const layout = state.page === 'settings' ? { sidebarOpen: false, railOpen: false, railExpanded: false } : state;
  const overlay = panes.update(layout);
  shell.classList.toggle('rail-overlay', overlay);
  $('sidebar').hidden = !layout.sidebarOpen;
  $('rail').hidden = !layout.railOpen;
  $('panel-scrim').hidden = !overlay;
  const expanded = layout.railOpen && layout.railExpanded;
  if (overlay || expanded) taskSummary.dismiss();
  shell.classList.toggle('rail-expanded', expanded);
  $('content').inert = overlay || expanded;
  renderCadPreview();
  for (const node of [$('sidebar'), document.querySelector('.activity-bar'), document.querySelector('.titlebar'), document.querySelector('.skip')]) node.inert = overlay;
  const expand = $('rail-expand');
  const label = expanded ? '恢复分栏' : '放大右侧面板';
  expand.setAttribute('aria-label', label);
  expand.setAttribute('aria-pressed', String(expanded));
  expand.title = label;
  const expandIcon = expand.querySelector('i');
  expandIcon.dataset.icon = expanded ? 'shrink' : 'expand';
  attachIcon(expandIcon);
  const toggle = $('rail-toggle');
  toggle.title = layout.railOpen ? '收起右侧面板' : '打开右侧面板';
  toggle.setAttribute('aria-label', toggle.title);
  for (const id of ['rail-toggle', 'cad-open']) $(id).setAttribute('aria-expanded', String(layout.railOpen));
  sideChat.render();
  if (overlay && !wasOverlay && !$('rail').contains(document.activeElement)) filePanel.focusActive();
}
function setRail(open, trigger) {
  const restoreFocus = !open && ($('rail').contains(document.activeElement) || ['rail-divider', 'panel-scrim'].includes(document.activeElement?.id));
  if (open && trigger && !$('rail').contains(trigger)) railTrigger = trigger;
  state.railOpen = open;
  if (!open) state.railExpanded = false;
  applyRail();
  if (restoreFocus) (railTrigger?.getClientRects().length ? railTrigger : $('rail-toggle')).focus({ preventScroll: true });
}
function setRailExpanded(value) {
  state.railExpanded = value;
  applyRail();
}
function setSidebar(open) {
  state.sidebarOpen = open;
  $('compact-new').hidden = $('compact-chat').hidden = open;
  const toggle = $('sidebar-toggle');
  toggle.title = open ? '收起侧栏' : '展开侧栏';
  toggle.setAttribute('aria-label', toggle.title);
  toggle.setAttribute('aria-expanded', String(open));
  shell.classList.toggle('sidebar-open', open);
  applyRail();
}
function updateNavigation() {
  $('nav-back').disabled = navIndex === 0;
  $('nav-forward').disabled = navIndex >= navigation.length - 1;
}
function page(value, track = true) {
  taskSummary.dismiss();
  const previousPage = state.page;
  const changed = previousPage !== value;
  const settings = value === 'settings';
  const leavingSettings = changed && previousPage === 'settings';
  const focusWasInSettings = leavingSettings && $('settings-page').contains(document.activeElement);
  if (settings && changed) lastAppPage = previousPage;
  if (!settings && !leavingSettings) {
    if (value !== 'work' && shell.classList.contains('rail-overlay')) setRail(false);
    else if (state.railExpanded) setRailExpanded(false);
  }
  state.page = value;
  shell.dataset.page = value;
  const snapshot = { page: value, selected: state.selected, kind: state.draftKind, project: state.draftProject };
  const previous = navigation[navIndex];
  if (track && Object.keys(snapshot).some(key => previous[key] !== snapshot[key])) {
    navigation.splice(navIndex + 1, navigation.length, snapshot);
    if (navigation.length > 70) navigation.shift();
    navIndex = navigation.length - 1;
  }
  updateNavigation();
  all('button[data-page]').forEach(b => {
    if (b.dataset.page === value) b.setAttribute('aria-current', 'page');
    else b.removeAttribute('aria-current');
  });
  for (const key of ['work', 'history', 'settings']) $(`${key}-page`).hidden = key !== value;
  if (changed && value !== 'work') $(`${value}-page`).scrollTop = 0;
  $('sidebar-toggle').disabled = settings;
  if (changed && (settings || leavingSettings)) applyRail();
  renderThread(); renderHistory(); renderForm(); renderRail(); filePanel.renderFiles();
  if (changed && settings) {
    settingsNavigation.reset();
    settingsNavigation.show(lastSettingsPanel);
  }
  if (leavingSettings) providerManager.close(false);
  if (value === 'history' && !$('content').inert) $('history-search').focus({ preventScroll: true });
  else if (leavingSettings && $('content').inert) filePanel.focusActive();
  else if (focusWasInSettings) $('settings-open').focus({ preventScroll: true });
}
function stepNav(add) {
  const snapshot = navigation[navIndex + add];
  if (!snapshot) return;
  navIndex += add;
  setSelection(state.history.some(job => job.id === snapshot.selected) ? snapshot.selected : '');
  state.draftKind = snapshot.kind;
  state.draftProject = projectFor(snapshot.project)?.id || '';
  showError(); page(snapshot.page, false);
}
function selectThread(id, focus = true) {
  setSelection(id);
  if (state.editing && state.editing.id !== id) state.editing = null;
  sessionActions.close(false);
  projectSidebar.reveal(currentProject()?.id);
  showError(); page('work');
  if (focus && !$('content').inert) $(isChatView() ? 'chat-scroll' : 'thread-scroll').focus({ preventScroll: true });
}
function resetDraft() {
  state.sources = []; state.image = ''; state.spec = ''; $('notes').value = '';
  resetPdfPage();
  $('review-drawing').checked = false;
  state.taskInference = null;
  $('extras').open = false;
}
function setSelection(id) {
  if (id === state.selected) return;
  resetDraft();
  state.selected = id;
  const job = selectedJob();
  state.module = allowed[job?.module] ? job.module : preferences.module;
  state.mode = modeNames[job?.mode] ? job.mode : preferences.mode;
  state.output = job?.output || preferences.output || fallbackOutput;
  if (!job || job.mode === 'chat') return;
  state.sources = job.sources.filter(file => allowed[state.module].test(file));
  if (job.pdfPage) $('pdf-source-page').value = String(job.pdfPage);
  $('review-drawing').checked = job.reviewDrawing === true;
  if (job.attachment?.kind === 'image') state.image = job.attachment.path;
  if (job.attachment?.kind === 'spec') state.spec = job.attachment.path;
  state.taskInference = [job, ...earlierRuns(job)].find(run => run.inference)?.inference || null;
}
function newTask(module, projectId = currentProject()?.id || '') {
  if (state.active) { selectThread(state.active); return; }
  if (state.pending) return;
  const sameDraft = !state.selected && !isChatView() && state.page === 'work' && projectId === state.draftProject;
  if (!module || !sameDraft) resetDraft();
  state.selected = '';
  state.draftKind = 'cad';
  state.draftProject = projectId;
  state.module = module || preferences.module;
  if (module) state.sources = state.sources.filter(f => allowed[module].test(f));
  if (!module || !sameDraft) { state.mode = preferences.mode; state.output = preferences.output || fallbackOutput; }
  setRail(false);
  showError(); page('work');
  $(state.sources.length ? 'notes' : 'drop').focus({ preventScroll: true });
}

function newChat(projectId = '') {
  state.selected = '';
  state.draftKind = 'chat';
  state.draftProject = typeof projectId === 'string' && projectFor(projectId) ? projectId : '';
  cancelEdit(); state.chatFiles = [];
  setRail(false);
  showError(); page('work');
  $('chat-notes').focus({ preventScroll: true });
}

function replaceJob(job) {
  const index = state.history.findIndex(row => row.id === job.id);
  if (index >= 0) state.history[index] = job; else rememberJob(job);
}
function renderAll() { renderForm(); renderHistory(); renderThread(); renderRail(); filePanel.renderFiles(); renderDataSettings(); void conversationFiles.render(); }
function startEdit(job, index, message) {
  if (running(job.status)) return;
  state.editing = { id: job.id, index };
  state.chatFiles = [...(message.attachments || [])];
  $('chat-notes').value = message.content;
  renderForm();
  $('chat-notes').focus();
}
function cancelEdit() {
  if (!state.editing) return;
  state.editing = null;
  renderForm();
}

async function addProject() {
  const result = await api.invoke('project-add');
  if (!result) return '';
  state.projects = result.projects;
  renderHistory(); warning(result.warning);
  showToast(result.warning || (result.added ? `已添加项目：${result.project.name}` : '此文件夹已在项目列表中。'), !!result.warning);
  return result.project.id;
}

async function removeProject(id) {
  const result = await api.invoke('project-remove', id);
  state.projects = result.projects;
  state.history = state.history.map(job => job.projectId === id ? { ...job, projectId: undefined } : job);
  if (state.draftProject === id) state.draftProject = '';
  renderHistory(); renderThread(); renderForm(); warning(result.warning);
  showToast(result.warning || '已移除项目，任务保留在「无项目记录」。', !!result.warning);
}

function selectedJob() { return state.history.find(x => x.id === state.selected); }
function earlierRuns(job) {
  const runs = [];
  const seen = new Set([job.id]);
  for (let id = job.continuedFrom; id && !seen.has(id); ) {
    const run = state.history.find(item => item.id === id);
    if (!run) break;
    seen.add(id);
    runs.push(run);
    id = run.continuedFrom;
  }
  return runs;
}
function continuation() {
  const job = selectedJob();
  return job?.module === state.module && job.sources.length > 0 && job.sources.length === state.sources.length
    && job.sources.every((file, index) => file === state.sources[index])
    && (!pdfFile(state.sources[0]) || job.pdfPage === Number($('pdf-source-page').value)) ? job : null;
}
function running(status) { return status === 'running' || status === 'stopping'; }
function limit() { return state.mode === 'local' && state.module === 'sw_to_cad' ? 12 : 1; }

function renderForm() {
  const chat = isChatView();
  $('work-page').dataset.chat = String(chat);
  $('notes').hidden = chat;
  $('chat-notes').hidden = !chat;
  $('chat-hint').hidden = !chat;
  $('composer-legend').textContent = chat ? '发送对话消息' : '提交 CAD 任务';
  all('.project-tool').forEach(b => b.setAttribute('aria-pressed',
    String(!chat && state.page === 'work' && !state.selected && b.dataset.quickModule === state.module)));
  const send = $('run-task');
  $('run-label').classList.toggle('sr-only', chat);
  $('chat-attach').hidden = $('chat-files').hidden = !chat;
  $('chat-stop').hidden = true;
  $('edit-banner').hidden = !chat || !state.editing;
  if (chat) {
    const job = selectedJob();
    const live = job && running(job.status);
    const busy = live || state.chatPending;
    const archived = !!job?.archived;
    $('job-fields').disabled = false;
    $('chat-notes').readOnly = state.chatPending || archived;
    $('chat-notes').placeholder = archived ? '已归档的对话为只读。' : '输入消息，拖入文件，或输入 / 查看命令…';
    $('chat-hint').textContent = state.queued[job?.id] ? '已排队，回复完成后发送' : live ? '正在回复' : state.chatFiles.length ? `${state.chatFiles.length} 个附件` : job?.projectId || state.draftProject ? '项目对话' : '';
    $('chat-hint').hidden = !$('chat-hint').textContent;
    $('run-label').textContent = send.title = busy ? '等待模型回复' : state.editing ? '发送修改后的消息' : '发送消息';
    send.disabled = busy || archived;
    send.hidden = !!live;
    $('chat-stop').hidden = !live;
    $('chat-attach').disabled = archived || state.chatPending;
    if (state.chatReading) send.disabled = true;
    if (state.editing) $('edit-banner-text').textContent = `正在编辑第 ${state.editing.index / 2 + 1} 条消息，发送后会替换之后的回复`;
    const chips = state.chatFiles.map((file, index) => {
      const chip = el('div', 'chip attachment-chip');
      const about = chatAttachments.describe(file);
      chip.title = `${file.path || file.name}\n${about}`;
      const remove = button('', 'icon-button', () => { state.chatFiles.splice(index, 1); renderForm(); }, 'close');
      remove.setAttribute('aria-label', `移除 ${file.name}`);
      const label = el('span', 'attachment-label');
      label.append(el('span', 'attachment-name', file.name), el('small', '', about));
      let glyph = icon(file.kind === 'image' ? 'image' : file.source === 'cad' ? 'cube' : 'drawing');
      if (file.kind === 'image') {
        const thumb = el('img', 'attachment-thumb');
        thumb.alt = '';
        if (file.thumb) thumb.src = file.thumb;
        else void imageUrl(api, '', file.path).then(url => { file.thumb = url; thumb.src = url; }).catch(() => {});
        glyph = thumb;
      }
      chip.addEventListener('click', event => {
        if (event.target.closest('button')) return;
        void conversationFiles.preview({ id: '' }, file, chip);
      });
      chip.append(glyph, label, remove);
      return chip;
    });
    if (state.chatReading) {
      const reading = el('div', 'chip attachment-chip reading');
      reading.setAttribute('role', 'status');
      reading.append(icon('activity'), el('span', 'attachment-name', '正在读取附件…'));
      chips.push(reading);
    }
    $('chat-files').replaceChildren(...chips);
    $('chat-files').hidden = !chips.length;
    renderContext(job);
    inferencePicker.render();
    sideChat.render();
    return;
  }
  send.hidden = false;
  $('context-meter').hidden = true;
  send.disabled = false;
  const assembly = state.module === 'sw_to_cad';
  const local = state.mode === 'local';
  const pdf = !assembly && pdfFile(state.sources[0]);
  const visual = !assembly && visualDrawing(state.sources[0]);
  const canReviewDrawing = assembly && !local && state.sources.length === 1 && /\.sldprt$/i.test(state.sources[0]);
  $('review-drawing-option').hidden = !canReviewDrawing;
  $('pdf-source').hidden = !visual;
  $('pdf-auto-bar').hidden = !pdf;
  $('pdf-page-label').hidden = $('pdf-source-page').hidden = !pdf;
  $('visual-source-title').textContent = pdf ? 'PDF 自动读取、分类与分割' : '图纸照片预览';
  $('pdf-source-preview').textContent = pdf ? '预览该页' : '预览照片';
  if (!pdf) $('pdf-sheet-results').hidden = true;
  else renderPdfScan();
  $('job-fields').disabled = !!state.active || state.pending;
  allowPress('.direction', state.module, 'module');
  allowPress('[data-start-module]', state.module, 'startModule');
  allowPress('[data-mode]', state.mode, 'mode');
  $('source-tip').textContent = (assembly ? 'SLDPRT / SLDASM' : 'DWG / DXF / PDF / 图片') + ' · 支持拖入或粘贴';
  $('drop-label').textContent = state.sources.length ? '更换文件' : assembly ? '选择模型文件' : '选择图纸文件';
  $('drop').title = assembly ? `SLDPRT / SLDASM · 最多 ${limit()} 个文件` : 'DWG / DXF / PDF / JPG / PNG / WebP / BMP / TIFF · 一个文件';
  const continuing = continuation();
  const curJob = selectedJob();
  const stagedAsm = !!curJob && curJob.mode !== 'chat' && (
    !!curJob.assemblyPartsDir
    || curJob.label === '并行零件建模'
    || curJob.label === '并行建模与自动装配'
    || curJob.label === '分阶段分批次总装配'
  );
  const modelChoice = document.querySelector('[data-mode="models"] small');
  modelChoice.textContent = assembly ? '模型分阶段分析，调用 CAD 生成图纸'
    : continuing ? '向所选模型发送任务证据和上文摘要' : '向所选模型发送任务证据，生成候选方案';
  $('notes').placeholder = stagedAsm
    ? '输入“继续”断点续跑，或补充装配要求（如微调某件坐标）…'
    : continuing ? (local ? '沿用上次的文件执行，可添加备注…' : '输入后续要求，或直接继续分析…') : local
      ? '任务备注（可选）'
      : '补充分析要求（可选）';
  for (const [kind, value, iconName, label] of [
    ['module', moduleNames[state.module], assembly ? 'drawing' : 'cube', '任务方向'],
    ['mode', modeNames[state.mode], local ? 'terminal' : 'layers', '执行方式']
  ]) {
    $(`${kind}-label`).textContent = value;
    $(`${kind}-icon`).dataset.icon = iconName;
    attachIcon($(`${kind}-icon`));
    $(`${kind}-picker`).querySelector('summary').setAttribute('aria-label', `${label}：${value}`);
  }
  const collapsedSources = state.sources.length > 3 && !state.sourcesExpanded;
  const shownSources = collapsedSources ? state.sources.slice(0, 2) : state.sources;
  const chips = shownSources.map((f, index) => {
    const chip = el('div', 'chip');
    chip.title = f;
    const remove = button('', 'icon-button', () => { state.sources.splice(index, 1); clearTaskAttachments(); resetPdfPage(); showError(); renderForm(); renderRail(); }, 'close');
    remove.setAttribute('aria-label', `移除 ${basename(f)}`);
    chip.append(icon(assembly ? 'cube' : photoFile(f) ? 'image' : 'drawing'), el('span', '', basename(f)), remove);
    return chip;
  });
  if (collapsedSources) {
    chips.push(button(`其余 ${state.sources.length - 2} 个文件 · 展开`, 'button ghost compact', () => { state.sourcesExpanded = true; renderForm(); }));
  } else if (state.sources.length > 3) {
    chips.push(button('收起文件列表', 'button ghost compact', () => { state.sourcesExpanded = false; renderForm(); }));
  }
  $('source-list').replaceChildren(...chips);
  $('output-name').textContent = basename(state.output) || '任务';
  $('output-name').title = state.output;
  $('pick-output').title = state.output ? `更改输出目录：${state.output}` : '更改任务输出目录';
  const quickAutoWrap = $('quick-auto-assemble-wrap');
  const quickAutoBox = $('quick-auto-assemble');
  if (quickAutoWrap && quickAutoBox) {
    quickAutoWrap.hidden = state.module !== 'cad_to_sw' || isChatView();
    quickAutoBox.checked = !!state.autoAssemble;
    quickAutoBox.disabled = !!state.active || !!state.pending;
  }
  $('task-models').hidden = local;
  $('extras').hidden = visual || (local && assembly);
  $('optional-title').textContent = local ? '使用已核对的建模方案（可选）' : '参考图片（可选）';
  const attachment = local ? state.spec : state.image;
  $('attachment-name').textContent = attachment ? basename(attachment) : local ? '仅在需要依据核对过的 JSON 建模时添加。' : 'PNG / JPG，5 MB 以内';
  $('attachment-name').title = attachment;
  $('clear-attachment').hidden = !attachment;
  const multiPdfReady = visual && pdfFile(state.sources[0]) && state.pdfScan.file === state.sources[0]
    && (state.pdfScan.phase === 'done' || state.pdfScan.phase === 'split_only') && state.pdfScan.selectedFiles.size > 1;
  $('run-label').textContent = state.active || state.pending ? '任务运行中'
    : stagedAsm ? '继续分阶段总装配'
    : (multiPdfReady && state.autoAssemble) ? '识图建模并自动装配'
    : visual ? '识图并建模'
    : canReviewDrawing && $('review-drawing').checked ? '出图并核验'
    : assembly ? '开始出图' : local ? '开始建模' : '开始图纸建模';
  $('run-task').title = $('run-label').textContent;
  inferencePicker.render();
  sideChat.render();
  renderRoleChips();
  taskSummary.render();
}
function renderRoleChips() {
  const area = $('task-models');
  if (state.mode === 'local') return;
  const { modelId, effort } = inferencePicker.selection();
  const current = state.profiles.find(profile => profile.id === modelId);
  const route = state.routes[state.module] || {};
  const phases = state.workflowStages[state.module] || [];
  const fullyAssigned = phases.length > 0 && phases.every(({ id }) => routeSelection(route[id]).modelId);
  const inherited = current ? `默认模型：${current.model} · ${effortLabels[effort]}`
    : fullyAssigned ? '各环节使用任务分工' : '请为未指定的环节选择默认模型。';
  const overrides = phases.filter(({ id }) => {
    const choice = routeSelection(route[id]);
    return choice.modelId || choice.effort;
  }).length;
  const copy = overrides ? `${inherited} · 已自定义 ${overrides} 个环节` : inherited;
  area.replaceChildren(el('small', '', copy), button('任务分工', 'button ghost compact', () => {
    state.routeModule = state.module;
    openSettings('routes');
  }));
}
function clearTaskAttachments() { state.image = ''; state.spec = ''; $('extras').open = false; }
function resetPdfPage() {
  pdfScanToken++;
  pdfPreviewToken++;
  state.pdfScan = emptyPdfScan();
  $('pdf-source-page').value = '1';
  $('pdf-source-count').textContent = '';
  $('pdf-source-image').hidden = true;
  $('pdf-source-image').removeAttribute('src');
  $('pdf-sheet-results').replaceChildren();
  $('pdf-sheet-results').hidden = true;
  $('pdf-open-split').hidden = true;
  $('pdf-split-status').textContent = '选择 PDF 后将自动分割并识别分类';
  $('pdf-split-status').dataset.error = 'false';
  $('pdf-source').open = false;
}

async function previewSplitSheet(file, page = 1, label = '') {
  const token = ++pdfPreviewToken;
  showError();
  $('pdf-source-count').textContent = `正在预览 ${label || basename(file)}…`;
  try {
    const preview = await api.invoke('pdf-page-preview', { file, page });
    if (token !== pdfPreviewToken) return;
    $('pdf-source-count').textContent = label
      ? `${label}（第 ${preview.page}/${preview.pageCount} 页）`
      : `${basename(file)}（第 ${preview.page}/${preview.pageCount} 页）`;
    $('pdf-source-image').src = preview.image;
    $('pdf-source-image').hidden = false;
  } catch (error) {
    if (token === pdfPreviewToken) {
      $('pdf-source-count').textContent = '';
      showError(errorText(error), true);
    }
  }
}

function pdfSheetLabel(row) {
  const parts = [];
  if (row.item_no) parts.push(`#${row.item_no}`);
  parts.push(row.title || basename(row.file).replace(/\.pdf$/i, ''));
  return parts.join(' ');
}

function pdfSheetMeta(row) {
  const pieces = [basename(row.file)];
  if (row.scale) pieces.push(`比例 ${row.scale}`);
  if (row.drawing_no) pieces.push(row.drawing_no);
  return pieces.join(' · ');
}

function buildPdfSheetRow(row, { checkable = false, badgeText = '', badgeClass = '' } = {}) {
  const item = el('div', checkable ? 'pdf-sheet-row' : 'pdf-sheet-row no-check');
  if (checkable) {
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.checked = state.pdfScan.selectedFiles.has(row.file);
    box.setAttribute('aria-label', `勾选 ${pdfSheetLabel(row)}`);
    box.addEventListener('change', () => {
      if (box.checked) state.pdfScan.selectedFiles.add(row.file);
      else state.pdfScan.selectedFiles.delete(row.file);
      updateParallelBar();
    });
    item.append(box);
  }
  const main = el('div', 'pdf-sheet-main');
  if (badgeText) main.append(el('span', `pdf-sheet-badge ${badgeClass}`.trim(), badgeText));
  const displayTitle = row.title || basename(row.file).replace(/\.pdf$/i, '');
  const titleNode = el('span', 'pdf-sheet-title', displayTitle);
  titleNode.title = row.summary || row.file;
  main.append(titleNode, el('span', 'pdf-sheet-meta', pdfSheetMeta(row)));
  const btns = el('div', 'pdf-sheet-btns');
  btns.append(button('预览', 'button ghost compact', () => void previewSplitSheet(row.file, row.page || 1, pdfSheetLabel(row))));
  if (checkable) {
    btns.append(button('单件', 'button secondary compact', () => {
      handleSources([row.file], false, { skipAutoSplit: true });
      void previewSplitSheet(row.file, 1, pdfSheetLabel(row));
    }));
  }
  item.append(main, btns);
  return item;
}

function setAutoAssemble(checked) {
  state.autoAssemble = !!checked;
  const quick = $('quick-auto-assemble');
  if (quick) quick.checked = state.autoAssemble;
  const pdfBox = $('pdf-auto-assemble');
  if (pdfBox) pdfBox.checked = state.autoAssemble;
  updateParallelBar();
  renderForm();
}

function updateParallelBar() {
  const count = state.pdfScan.selectedFiles.size;
  const runBtn = $('pdf-run-parallel');
  const note = $('pdf-parallel-count');
  const pdfBox = $('pdf-auto-assemble');
  const classifying = state.pdfScan.phase === 'splitting' || state.pdfScan.phase === 'classifying';
  if (pdfBox) {
    pdfBox.checked = !!state.autoAssemble;
    pdfBox.disabled = !!state.active || state.pending;
  }
  if (note) {
    note.textContent = classifying
      ? '正在自动分类识别（将自动过滤题面与总装配图，识别标准件）…'
      : count
        ? (state.autoAssemble
            ? `已勾选 ${count} 件单件图纸，全部建模完成后将自动启动 SolidWorks 总装配`
            : `已勾选 ${count} 件单件图纸，可启动并行子智能体同步建模`)
        : '请勾选至少 1 件单件图纸';
  }
  if (runBtn) {
    runBtn.textContent = classifying
      ? '正在分类识别…'
      : (count ? (state.autoAssemble ? `并行建模并自动装配（${count} 件）` : `并行子智能体建模（${count} 件）`) : '并行子智能体建模');
    runBtn.disabled = !count || !!state.active || state.pending || classifying;
  }
}

function renderPdfScan() {
  const scan = state.pdfScan;
  const statusEl = $('pdf-split-status');
  const openBtn = $('pdf-open-split');
  const rescanBtn = $('pdf-auto-rescan');
  const box = $('pdf-sheet-results');
  if (!statusEl || !box) return;

  const busy = scan.phase === 'splitting' || scan.phase === 'classifying';
  rescanBtn.disabled = busy || !!state.active || state.pending;
  openBtn.hidden = !scan.splitDir;
  statusEl.dataset.error = String(scan.phase === 'error');

  if (scan.phase === 'idle') {
    statusEl.textContent = '选择 PDF 后将自动分割并识别分类';
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  if (scan.phase === 'single_split') {
    statusEl.textContent = scan.progressText || '当前为已拆分的单件图纸，可直接点击「识图并建模」或「预览该页」。';
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  if (scan.phase === 'splitting') {
    statusEl.textContent = scan.progressText || '正在矢量分割多页/多图幅 PDF…';
    box.hidden = true;
    box.replaceChildren();
    return;
  }
  if (scan.phase === 'error') {
    statusEl.textContent = scan.error || 'PDF 自动读取分类分割失败。';
    box.hidden = true;
    box.replaceChildren();
    return;
  }

  const split = scan.splitResult;
  const indexed = scan.indexResult;
  if (scan.phase === 'classifying') {
    statusEl.textContent = scan.progressText || `已分割为 ${split?.total_sheets || 0} 张单图（共 ${split?.page_count || 0} 页），正在并行 AI 分类与识读 BOM…`;
  } else if (scan.phase === 'split_only') {
    statusEl.textContent = scan.progressText || `已自动分割为 ${split?.total_sheets || 0} 张单图（共 ${split?.page_count || 0} 页）· 可直接预览或勾选并行建模`;
  } else if (scan.phase === 'done' && indexed) {
    const c = indexed.cover_sheets?.length || 0;
    const a = indexed.assembly_sheets?.length || 0;
    const p = indexed.part_sheets?.length || 0;
    const bomCount = (indexed.assembly_sheets || []).reduce((sum, s) => sum + (s.bom?.length || 0), 0);
    const bomSuffix = bomCount ? ` · BOM ${bomCount} 项` : '';
    const cs = indexed.cache_stats;
    const cacheSuffix = cs?.local_hits && !cs?.calls
      ? ` · 本地缓存命中 ${cs.local_hits} 页`
      : (cs?.input_tokens ? ` · 缓存命中 ${cs.hit_rate_pct}%` : '');
    statusEl.textContent = `已分割 ${split?.total_sheets || indexed.total_sheets} 张（${split?.page_count || '?'} 页）· 题面 ${c} / 装配 ${a} / 零件 ${p}${bomSuffix}${cacheSuffix}`;
  }

  const scroll = el('div', 'pdf-sheet-scroll');
  const checkableFiles = [];

  if (indexed && scan.phase === 'done') {
    if (indexed.cover_sheets?.length) {
      const group = el('div', 'pdf-sheet-group');
      group.append(el('div', 'pdf-sheet-group-head', `题面说明（${indexed.cover_sheets.length}）`));
      const list = el('div', 'pdf-sheet-list');
      for (const row of indexed.cover_sheets) {
        list.append(buildPdfSheetRow(row, { checkable: false, badgeText: '题面', badgeClass: 'kind-cover' }));
      }
      group.append(list);
      scroll.append(group);
    }
    if (indexed.assembly_sheets?.length) {
      const group = el('div', 'pdf-sheet-group');
      group.append(el('div', 'pdf-sheet-group-head', `总装配图与 BOM（${indexed.assembly_sheets.length}）`));
      const list = el('div', 'pdf-sheet-list');
      for (const row of indexed.assembly_sheets) {
        const bom = Array.isArray(row.bom) ? row.bom : [];
        const nonStd = bom.filter(b => !b.is_standard).length;
        list.append(buildPdfSheetRow(row, {
          checkable: false,
          badgeText: bom.length ? `总装 · ${bom.length}项` : '总装',
          badgeClass: 'kind-assembly'
        }));
        if (bom.length || row.assembly_relations?.length) {
          const det = el('details', 'pdf-bom-details');
          det.append(el('summary', '', `展开明细表（共 ${bom.length} 项，非标件 ${nonStd} 项${row.assembly_relations?.length ? ` · ${row.assembly_relations.length} 条装配关系` : ''}）`));
          if (bom.length) {
            const table = el('table', 'pdf-bom-table');
            const thead = document.createElement('thead');
            const hr = document.createElement('tr');
            for (const h of ['序号', '名称', '数量', '类型']) hr.append(el('th', '', h));
            thead.append(hr);
            const tbody = document.createElement('tbody');
            for (const b of bom) {
              const tr = document.createElement('tr');
              tr.append(
                el('td', '', String(b.item ?? b.item_no ?? '')),
                el('td', '', String(b.name ?? '')),
                el('td', '', String(b.qty ?? 1)),
                el('td', '', b.is_standard ? '标准件' : '非标件')
              );
              tbody.append(tr);
            }
            table.append(thead, tbody);
            det.append(table);
          }
          if (row.assembly_relations?.length) {
            const ul = el('ul', 'pdf-bom-relations');
            for (const rel of row.assembly_relations) ul.append(el('li', '', rel));
            det.append(ul);
          }
          list.append(det);
        }
      }
      group.append(list);
      scroll.append(group);
    }
    if (indexed.part_sheets?.length) {
      const group = el('div', 'pdf-sheet-group');
      const head = el('div', 'pdf-sheet-group-head');
      head.append(el('span', '', `单件零件图（${indexed.part_sheets.length}）`));
      const partFiles = indexed.part_sheets.map(r => r.file);
      checkableFiles.push(...partFiles);
      head.append(button('全选 / 反选', 'button ghost compact', () => {
        const allChecked = partFiles.every(f => scan.selectedFiles.has(f));
        for (const f of partFiles) {
          if (allChecked) scan.selectedFiles.delete(f);
          else scan.selectedFiles.add(f);
        }
        renderPdfScan();
      }));
      group.append(head);
      const list = el('div', 'pdf-sheet-list');
      for (const row of indexed.part_sheets) {
        list.append(buildPdfSheetRow(row, {
          checkable: true,
          badgeText: row.item_no ? `#${row.item_no}` : '零件'
        }));
      }
      group.append(list);
      scroll.append(group);
    }
    if (indexed.other_sheets?.length) {
      const group = el('div', 'pdf-sheet-group');
      group.append(el('div', 'pdf-sheet-group-head', `其他图纸（${indexed.other_sheets.length}）`));
      const list = el('div', 'pdf-sheet-list');
      for (const row of indexed.other_sheets) {
        checkableFiles.push(row.file);
        list.append(buildPdfSheetRow(row, {
          checkable: true,
          badgeText: row.ok ? '其他' : '未识别',
          badgeClass: 'kind-other'
        }));
      }
      group.append(list);
      scroll.append(group);
    }
  } else if (split?.files?.length) {
    const group = el('div', 'pdf-sheet-group');
    const head = el('div', 'pdf-sheet-group-head');
    head.append(el('span', '', `已拆分单图（${split.files.length} 张）`));
    checkableFiles.push(...split.files);
    head.append(button('全选 / 反选', 'button ghost compact', () => {
      const allChecked = split.files.every(f => scan.selectedFiles.has(f));
      for (const f of split.files) {
        if (allChecked) scan.selectedFiles.delete(f);
        else scan.selectedFiles.add(f);
      }
      renderPdfScan();
    }));
    group.append(head);
    const list = el('div', 'pdf-sheet-list');
    split.files.forEach((f, idx) => {
      list.append(buildPdfSheetRow({ file: f, page: 1, title: basename(f).replace(/\.pdf$/i, '') }, {
        checkable: true,
        badgeText: `#${idx + 1}`
      }));
    });
    group.append(list);
    scroll.append(group);
  }

  if (!scroll.childElementCount) {
    box.hidden = true;
    box.replaceChildren();
    return;
  }

  const bar = el('div', 'pdf-parallel-bar');
  const countNote = el('small', '', '');
  countNote.id = 'pdf-parallel-count';
  const actions = el('div', 'batch-bar-actions');
  const autoWrap = el('label', 'auto-assemble-toggle');
  autoWrap.title = '勾选后：全部零件并行建模完成，将自动结合已识别的总装配图与 BOM 执行 SolidWorks 原生总装配与干涉检测';
  const autoBox = document.createElement('input');
  autoBox.type = 'checkbox';
  autoBox.id = 'pdf-auto-assemble';
  autoBox.checked = !!state.autoAssemble;
  autoBox.addEventListener('change', () => setAutoAssemble(autoBox.checked));
  autoWrap.append(autoBox, el('span', '', '完成建模后自动装配'));
  const runBtn = button('并行子智能体建模', 'button primary compact', () => void runParallelFromScan());
  runBtn.id = 'pdf-run-parallel';
  actions.append(autoWrap, runBtn);
  bar.append(countNote, actions);

  box.replaceChildren(scroll, bar);
  box.hidden = false;
  updateParallelBar();
}

async function autoAnalyzePdf(file, { force = false } = {}) {
  if (!pdfFile(file)) return;
  if (!force && /[/\\]PDF自动拆分[/\\]/i.test(file)) {
    state.pdfScan = {
      ...emptyPdfScan(),
      file,
      phase: 'single_split',
      progressText: '当前为已拆分的单件图纸，可直接点击「识图并建模」，或点「重新读取分割」再次检测。'
    };
    renderPdfScan();
    return;
  }
  const wasSkippedLarge = !!state.pdfScan.splitResult?.skipped_large;
  const prevPageCount = state.pdfScan.splitResult?.page_count || 24;
  const token = ++pdfScanToken;
  state.pdfScan = {
    token,
    file,
    phase: 'splitting',
    splitDir: '',
    splitResult: null,
    indexResult: null,
    selectedFiles: new Set(),
    progressText: '正在矢量分割多页/多图幅 PDF…',
    error: ''
  };
  renderPdfScan();

  let split;
  try {
    split = await api.invoke('pdf-split-all', {
      file,
      output: state.output,
      ...(force ? {} : { maxAutoPages: 24 }),
      ...(force && wasSkippedLarge ? { pages: Array.from({ length: Math.min(24, prevPageCount) }, (_, i) => i + 1) } : {})
    });
  } catch (error) {
    if (token !== pdfScanToken || state.sources[0] !== file) return;
    state.pdfScan.phase = 'error';
    state.pdfScan.error = `PDF 自动分割失败：${errorText(error)}`;
    renderPdfScan();
    return;
  }
  if (token !== pdfScanToken || state.sources[0] !== file) return;

  if (split?.skipped_large) {
    state.pdfScan.splitResult = split;
    state.pdfScan.phase = 'single_split';
    state.pdfScan.progressText = `共 ${split.page_count} 页（超出自动拆分上限 ${split.max_auto_pages || 24} 页），可点击「重新读取分割」拆分前 24 页，或在下方输入物理页码预览单页。`;
    renderPdfScan();
    return;
  }

  const files = Array.isArray(split?.files) ? split.files : [];
  state.pdfScan.splitResult = split;
  state.pdfScan.splitDir = split?.output_dir || '';
  state.pdfScan.selectedFiles = new Set(files);
  if (!files.length) {
    state.pdfScan.phase = 'error';
    state.pdfScan.error = '未在 PDF 中检测到可拆分的图纸页。';
    renderPdfScan();
    return;
  }

  if (!force && split.page_count === 1 && files.length === 1) {
    state.pdfScan.phase = 'single_split';
    state.pdfScan.progressText = '已检测到单页单图（无需分割），可直接点击「识图并建模」，或点「重新读取分割」执行 AI 识别分类。';
    renderPdfScan();
    return;
  }

  // If settings are loaded and no model profiles exist at all, skip vision classification cleanly.
  if (state.settingsReady && !state.profiles.length) {
    state.pdfScan.phase = 'split_only';
    state.pdfScan.progressText = `已自动分割为 ${split.total_sheets} 张单图（共 ${split.page_count} 页）· 未配置视觉模型，暂未自动分类`;
    renderPdfScan();
    return;
  }

  state.pdfScan.phase = 'classifying';
  state.pdfScan.progressText = `已分割为 ${split.total_sheets} 张单图（共 ${split.page_count} 页），正在并行 AI 分类与识读 BOM…`;
  renderPdfScan();

  try {
    const indexed = await api.invoke('pdf-inspect-sheets', {
      files,
      dir: split.output_dir,
      inference: inferencePicker.selection(),
      token,
      force: !!force,
      maxWorkers: 4
    });
    if (token !== pdfScanToken || state.sources[0] !== file) return;
    state.pdfScan.indexResult = indexed;
    state.pdfScan.phase = 'done';
    const partFiles = (indexed.part_sheets || []).map(s => s.file);
    state.pdfScan.selectedFiles = new Set(partFiles.length ? partFiles : (indexed.other_sheets || []).map(s => s.file));
    renderPdfScan();
    renderForm();
  } catch (error) {
    if (token !== pdfScanToken || state.sources[0] !== file) return;
    const msg = errorText(error);
    state.pdfScan.phase = 'split_only';
    state.pdfScan.progressText = `已自动分割为 ${split.total_sheets} 张单图（${split.page_count} 页）· AI 自动分类未完成（${msg}），仍可直接预览或勾选并行建模`;
    renderPdfScan();
    renderForm();
  }
}

async function runParallelFromScan() {
  if (state.active || state.pending) return;
  const scan = state.pdfScan;
  const selected = [...scan.selectedFiles];
  if (!selected.length) return showError('请至少勾选 1 件单件图纸进行并行建模。', true);
  const inference = inferencePicker.selection();
  if (!state.settingsReady) return showError('正在读取模型设置，请稍候再提交。', true);
  if (!inference.modelId && (!state.workflowStages.cad_to_sw?.length
      || !state.workflowStages.cad_to_sw.every(({ id }) => routeSelection(state.routes.cad_to_sw?.[id]).modelId))) {
    return showError('请在输入框选择当前视觉模型，或在任务分工中指定模型。', true);
  }
  const bomByItem = new Map();
  for (const asm of scan.indexResult?.assembly_sheets || []) {
    for (const b of asm.bom || []) {
      const k = String(b.item ?? b.item_no ?? '').trim();
      if (k && !bomByItem.has(k)) bomByItem.set(k, b);
    }
  }
  const byFile = new Map((scan.indexResult?.sheets || []).map(s => [s.file, s]));
  const tasks = selected.map(file => {
    const meta = byFile.get(file);
    const bom = meta?.item_no ? bomByItem.get(String(meta.item_no).trim()) : null;
    const title = meta?.title || bom?.name || '';
    return {
      source: file,
      page: meta?.page || 1,
      ...(meta?.item_no ? { item_no: meta.item_no } : {}),
      ...(title ? { title } : {}),
      ...(bom?.drawing_or_std ? { drawing_or_std: bom.drawing_or_std } : {}),
      ...(typeof bom?.is_standard === 'boolean' ? { is_standard: bom.is_standard } : {}),
      label: meta ? pdfSheetLabel(meta) : basename(file).replace(/\.pdf$/i, '')
    };
  });
  const selectedThread = state.selected;
  state.pending = true;
  showError();
  renderForm();
  try {
    const batchName = basename(scan.file || selected[0]).replace(/\.pdf$/i, '') || '并行零件建模';
    const job = await api.invoke('start-parallel-parts', {
      tasks,
      output: state.output,
      batchName,
      inference,
      autoAssemble: !!state.autoAssemble,
      assemblySheets: scan.indexResult?.assembly_sheets || [],
      projectId: currentProject()?.id,
      notes: $('notes').value
    });
    if (!state.history.some(item => item.id === job.id && !running(item.status))) {
      state.active = job.id;
      rememberJob(job);
    }
    if (state.page === 'work' && !isChatView() && state.selected === selectedThread) selectThread(job.id);
    else renderHistory();
  } catch (error) {
    showError(errorText(error), true);
  } finally {
    state.pending = false;
    renderForm();
  }
}

async function launchAssemblyAgent(payload) {
  if (state.pending) return;
  const inference = inferencePicker.selection();
  const profile = state.profiles.find(row => row.id === inference.modelId);
  const provider = profile
    ? state.providers.find(row => (row.models || []).some(m => m.id === profile.id) || (row.members || []).includes(profile.id))
    : null;
  state.pending = true;
  showError();
  renderForm();
  try {
    const asmJob = await api.invoke('start-assembly-agent', {
      ...payload,
      ...(inference.modelId ? { inference } : {}),
      modelName: profile?.details?.label || profile?.model || '',
      providerName: provider?.name || '',
      projectId: payload.projectId || currentProject()?.id || undefined
    });
    const received = state.history.find(item => item.id === asmJob.id);
    if (!received || (received.updated || '') <= (asmJob.updated || '')) rememberJob(asmJob);
    if (asmJob.mode !== 'chat' && running(asmJob.status)) state.active = asmJob.id;
    state.draftKind = asmJob.mode === 'chat' ? 'chat' : 'cad';
    page('work');
    selectThread(asmJob.id, false);
  } catch (error) {
    showError(errorText(error), true);
  } finally {
    state.pending = false;
    renderForm();
  }
}

async function startAssemblyFromJob(job) {
  if (!job?.id) return;
  await launchAssemblyAgent({
    jobId: job.id,
    projectId: job.projectId
  });
}

async function retryFailedPartsFromJob(job) {
  if (!job?.id || state.pending) return;
  const inference = inferencePicker.selection();
  state.pending = true;
  showError();
  renderForm();
  try {
    const updated = await api.invoke('retry-failed-parts', {
      jobId: job.id,
      ...(inference.modelId ? { inference } : {})
    });
    rememberJob(updated);
    if (running(updated.status)) state.active = updated.id;
    selectThread(updated.id, false);
  } catch (error) {
    showError(errorText(error), true);
  } finally {
    state.pending = false;
    renderForm();
  }
}

async function startAssemblyFromScan() {
  const partsDir = await api.invoke('pick-output');
  if (!partsDir) return;
  const scan = state.pdfScan;
  const sheets = scan?.indexResult?.assembly_sheets || [];
  const baseName = scan?.file ? basename(scan.file).replace(/\.pdf$/i, '') : basename(partsDir);
  await launchAssemblyAgent({
    partsDir,
    assemblySheets: sheets,
    title: `${baseName || '零件批次'} · 智能体总装配`
  });
}

function handleSources(paths, infer = false, opts = {}) {
  if (!paths.length) return;
  paths = [...new Set(paths)];
  const types = Object.keys(allowed).filter(key => paths.every(f => allowed[key].test(f)));
  const module = infer && types.length === 1 ? types[0] : state.module;
  const cap = module === 'sw_to_cad' && state.mode === 'local' ? 12 : 1;
  if (!paths.every(f => allowed[module].test(f))) { showError('请选择同一任务方向支持的文件。', true); return; }
  if (paths.length > cap) { showError(`当前方式最多选择 ${cap} 个文件。`, true); return; }
  if (state.module !== module) state.taskInference = null;
  showError();
  const changed = paths.length !== state.sources.length || paths.some((file, index) => file !== state.sources[index]);
  if (changed) {
    clearTaskAttachments();
    resetPdfPage();
    $('review-drawing').checked = false;
  }
  state.module = module;
  state.sources = paths;
  if (visualDrawing(paths[0])) {
    state.mode = 'models';
    $('pdf-source').open = true;
  }
  if (pdfFile(paths[0])) {
    if (opts.skipAutoSplit) {
      state.pdfScan = {
        ...emptyPdfScan(),
        file: paths[0],
        phase: 'single_split',
        progressText: '已切换为单件图纸，可直接点击「识图并建模」或「预览该页」。'
      };
    } else if (changed || state.pdfScan.file !== paths[0]) {
      void autoAnalyzePdf(paths[0]);
    }
  }
  renderForm(); renderRail();
}

async function handleTransferredSources(files) {
  const paths = [], copies = [];
  for (const file of files) {
    const filePath = api.filePath(file);
    if (filePath) paths.push(filePath);
    else copies.push(file);
  }
  if (copies.length) {
    if (files.length > 12 || copies.some(file => file.size > 25_000_000))
      throw new Error('无法添加粘贴的文件。每个文件最多 25 MB。');
    const bytes = await Promise.all(copies.map(async file => ({
      name: file.name || '粘贴的图纸.png', bytes: new Uint8Array(await file.arrayBuffer())
    })));
    paths.push(...await api.invoke('source-bytes', bytes));
  }
  return paths;
}

function historyRow(job, small) {
  const isChat = job.mode === 'chat';
  const wrapRow = el('div', small ? 'session-row' : 'session-row history-row');
  if (job.archived) wrapRow.dataset.archived = 'true';
  const row = button('', small ? 'recent-item' : 'history-entry', () => selectThread(job.id));
  row.title = `${job.title} · ${labels[job.status] || job.label}${job.archived ? ' · 已归档' : ''}`;
  row.addEventListener('dblclick', event => { event.preventDefault(); sessionActions.rename(job.id); });
  if (state.page === 'work' && job.id === state.selected) row.setAttribute('aria-current', 'page');
  if (small) row.append(icon(job.pinned ? 'pin' : isChat ? 'chat' : job.module === 'sw_to_cad' ? 'drawing' : 'cube'),
    el('span', '', job.title), dot(job.status));
  else {
    const copy = el('span', 'history-body');
    const time = new Date(job.updated || job.created).toLocaleString(undefined,
      { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' });
    const detail = [projectFor(job.projectId)?.name, job.label, modeNames[job.mode], job.pinned ? '置顶' : '', job.archived ? '已归档' : '', time]
      .filter(Boolean).join(' · ');
    copy.append(el('strong', '', job.title), el('small', '', detail));
    if (job.snippet) copy.append(el('small', 'history-snippet', job.snippet));
    row.append(icon(isChat ? 'chat' : 'history'), copy, badge(job.status));
  }
  wrapRow.append(row, sessionActions.moreButton(job));
  return wrapRow;
}

function searchText(job, query) {
  if (!query) return '';
  for (const message of job.messages || []) {
    const text = String(message.content || '');
    const at = text.toLowerCase().indexOf(query);
    if (at >= 0) return `${at > 24 ? '…' : ''}${text.slice(Math.max(0, at - 24), at + query.length + 48).replace(/\s+/g, ' ')}${text.length > at + query.length + 48 ? '…' : ''}`;
  }
  return '';
}

function renderHistory() {
  const list = $('history-list');
  const recent = $('recent-list');
  const blank = state.page === 'work' && !state.selected;
  $('new-task').toggleAttribute('data-draft', blank && !isChatView());
  if (blank && isChatView() && !state.draftProject) $('new-chat').setAttribute('aria-current', 'page');
  else $('new-chat').removeAttribute('aria-current');
  const visible = state.history.filter(job => !job.archived);
  projectSidebar.render({ projects: state.projects, history: visible.filter(job => !job.pinned), current: state.page === 'work' ? currentProject()?.id : '' });
  const pinned = visible.filter(job => job.pinned);
  $('pinned-section').hidden = !pinned.length;
  $('pinned-list').replaceChildren(...pinned.map(job => historyRow(job, true)));
  const query = $('history-search').value.trim().toLowerCase();
  const filter = state.historyFilter;
  allowPress('[data-filter]', filter, 'filter');
  const inFilter = job => filter === 'archived' ? job.archived : filter === 'pinned' ? job.pinned && !job.archived
    : job.archived ? false : filter === 'chat' ? job.mode === 'chat' : filter === 'task' ? job.mode !== 'chat' : true;
  const matches = state.history.filter(inFilter).flatMap(job => {
    const meta = [job.title, job.label, projectFor(job.projectId)?.name, ...job.sources.map(basename)]
      .some(field => String(field || '').toLowerCase().includes(query));
    const snippet = meta ? '' : searchText(job, query);
    return meta || snippet ? [{ ...job, snippet }] : [];
  });
  const archivedCount = state.history.filter(job => job.archived).length;
  $('history-clear-archived').hidden = filter !== 'archived' || !archivedCount;
  const empty = filter === 'archived' ? '暂无已归档的记录。' : state.history.length ? '没有匹配的任务或对话。' : '还没有任务或对话记录。';
  list.replaceChildren(...(matches.length ? matches.map(job => historyRow(job, false)) : [el('p', 'empty-result', empty)]));
  const unassigned = visible.filter(job => !job.pinned && !projectFor(job.projectId)).slice(0, 30);
  recent.replaceChildren(...(unassigned.length ? unassigned.map(job => historyRow(job, true)) : [el('p', 'recent-empty', '暂无记录')]));
}

function renderContext(job) {
  const meter = $('context-meter');
  const profile = inferencePicker.selectedProfile();
  const windowSize = job?.context?.window || profile?.details?.context;
  if (!job || !windowSize) { meter.hidden = true; return; }
  const estimate = Math.round(JSON.stringify(job.messages.slice(job.summary?.upto || 0).map(item => item.content)).length * 1.1);
  const used = job.context?.used || estimate;
  const ratio = Math.min(1, used / windowSize);
  meter.hidden = false;
  meter.dataset.level = ratio > 0.85 ? 'high' : ratio > 0.6 ? 'mid' : 'low';
  $('context-ring').style.strokeDasharray = `${(ratio * 47.12).toFixed(2)} 47.12`;
  $('context-text').textContent = `${Math.round(ratio * 100)}%`;
  const label = `上下文约 ${tokens(used)} / ${tokens(windowSize)} token${job.summary ? '，较早内容已压缩为摘要' : ''}。输入 /compact 可手动压缩。`;
  meter.title = label;
  meter.setAttribute('aria-label', label);
}

function planOnly(job) {
  return job?.mode === 'models' && job.results?.length && job.results.every(row => row.state === 'planning_complete');
}

function threadMessage(job) {
  if (job.error) return job.error;
  if (running(job.status)) return job.status === 'stopping' ? '正在停止，等待当前操作结束。' : `正在处理 ${job.sources.length} 个任务文件。`;
  if (job.status === 'complete' && planOnly(job))
    return '候选方案已保存。请查看验收清单；模型分析不代替实际 CAD 验收。';
  if (job.status === 'complete' && job.module === 'sw_to_cad') return '已保存出图审阅件。工程验收尚未通过，请查看缺项。';
  if (job.status === 'complete') return job.results?.some(row => row.acceptance?.verdict === 'partial_scope' || row.coverage === 'partial_base_only')
    ? '已保存局部 SolidWorks 模型，仅验证本次已建范围。' : '可编辑的 SolidWorks 模型已生成并保存。';
  if (job.status === 'partial') return `已完成 ${job.completed} / ${job.total} 项。未完成的原因列在对应文件下。`;
  return job.status === 'cancelled' ? '任务已停止。' : '未能完成此任务，可查看下方原因和任务详情。';
}
function renderThread() {
  renderCadPreview();
  void conversationFiles.render();
  const job = selectedJob();
  const chat = isChatView();
  const project = currentProject();
  const jobTitle = job?.title || (chat ? (project ? '项目对话' : '无项目对话') : '新建任务');
  const title = state.page === 'work' ? (project ? `${project.name} / ${jobTitle}` : jobTitle)
    : state.page === 'history' ? '任务历史' : '设置';
  const more = $('session-more');
  more.hidden = state.page !== 'work' || !job;
  more.onclick = job ? event => sessionActions.open(selectedJob(), event.currentTarget) : null;
  const chip = $('chat-model-chip');
  const meta = chat && job ? [...job.messages].reverse().find(item => item.meta)?.meta : null;
  const profile = chat ? inferencePicker.selectedProfile() : null;
  chip.hidden = state.page !== 'work' || !chat || !(profile || meta);
  if (!chip.hidden) {
    const name = profile?.details?.label || profile?.model || meta?.name || meta?.model;
    chip.textContent = name;
    chip.title = profile ? `当前模型：${name}\n${modelSummary(profile)}` : `上次回复：${name}`;
  }
  const draft = state.page === 'work' && !job;
  $('content').dataset.draft = String(draft && !chat && !project);
  $('workspace-heading').hidden = draft && !chat && !project;
  const glyph = $('workspace-heading').querySelector('i');
  glyph.dataset.icon = chat && state.page === 'work' ? 'chat' : 'folder';
  attachIcon(glyph);
  $('workspace-title').textContent = $('workspace-title').title = title;
  const tag = $('workspace-badge');
  tag.hidden = state.page !== 'work' || !job;
  tag.textContent = labels[job?.status] || '';
  tag.dataset.state = job?.status || '';
  $('side-chat-sub-btn').hidden = state.page !== 'work';
  $('summary-toggle').hidden = state.page !== 'work' || chat;
  $('draft').hidden = !!job || chat;
  $('thread').hidden = !job || chat;
  chatView.render(chat, job);
  sideChat.render();
  const activeJob = state.history.find(item => item.id === state.active);
  $('active-footer').hidden = !activeJob || chat;
  $('task-form').hidden = !!activeJob && !chat;
  $('thread-stop').disabled = activeJob?.status === 'stopping';
  $('active-message').textContent = activeJob?.status === 'stopping' ? '任务正在停止' : '任务正在执行';
  if (!job || chat) { $('thread-request').dataset.id = ''; return; }
  const scroll = $('thread-scroll');
  const request = $('thread-request');
  const fresh = request.dataset.id !== job.id;
  const follow = !fresh && scroll.scrollHeight - scroll.clientHeight - scroll.scrollTop < 44;
  if (fresh) {
    request.dataset.id = job.id;
    const sources = el('div', 'thread-source-list');
    for (const source of job.sources) {
      const attachment = el('span', 'thread-source');
      attachment.title = source;
      attachment.append(icon(job.module === 'sw_to_cad' ? 'cube' : 'drawing'), el('span', '', basename(source)));
      sources.append(attachment);
    }
    const inference = job.inference;
    const detail = inference ? ` · ${inference.modelId ? '指定模型' : '按阶段分工'} · 思考${effortLabels[inference.effort] || '默认'}` : '';
    request.replaceChildren(el('h2', '', job.label || moduleNames[job.module]),
      el('p', 'request-meta', `${modeNames[job.mode]}${detail}`), sources);
    if (job.notes) request.append(el('p', 'request-note', job.notes));
  }
  const previous = $('thread-previous');
  const earlier = earlierRuns(job);
  const signature = [job.id, ...earlier.map(run => run.id + run.title)].join('/');
  if (previous.dataset.signature !== signature) {
    previous.dataset.signature = signature;
    if (fresh) previous.open = false;
    $('thread-previous-label').textContent = `前文记录 · ${earlier.length} 次执行`;
    $('thread-previous-list').replaceChildren(...earlier.reverse().map(run => {
      const row = el('li');
      const link = button(`${run.title} · ${modeNames[run.mode]} · ${labels[run.status]}`, 'button ghost compact', () => selectThread(run.id), 'history');
      row.append(link);
      const detail = run.error || run.results?.find(result => result.error)?.error;
      if (run.notes || detail) row.append(el('p', 'step-detail', [run.notes, detail].filter(Boolean).join(' · ')));
      return row;
    }));
  }
  previous.hidden = !earlier.length;
  const status = $('thread-status');
  const message = threadMessage(job);
  if (status.textContent !== message) status.textContent = message;
  status.dataset.state = job.status;
  const pending = running(job.status);
  const entries = (job.log || []).filter(x => !['开始处理', '任务记录'].includes(x.label));
  const log = $('thread-log');
  log.hidden = !entries.length;
  if (fresh || log.dataset.running !== String(pending)) log.open = pending;
  log.dataset.running = String(pending);
  $('thread-log-label').textContent = pending ? `执行中 · ${entries.length} 个步骤` : `执行记录 · ${entries.length} 个步骤`;
  $('thread-activity').replaceChildren(...entries.map((entry, index) => {
    const last = pending && index === entries.length - 1;
    const li = el('li', last ? 'doing' : '');
    const step = el('div', 'step-copy');
    step.append(el('span', '', entry.total > 1 ? `${entry.label} · ${entry.source}` : entry.label));
    if (entry.detail && !['输入理解完成', '方案规划完成', '复核完成'].includes(entry.label))
      step.append(el('small', 'step-detail', entry.detail));
    li.append(icon(last ? 'activity' : 'check'), step);
    return li;
  }));
  const target = $('thread-results');
  all('[data-jump]').forEach(button => {
    const jump = button.dataset.jump;
    button.hidden = jump === 'thread-log' ? !entries.length : jump === 'thread-results' ? !job.results?.length : false;
  });
  taskSummary.render();
  const rendered = `${job.id}/${job.status}/${job.results?.length || 0}/${job.updated || ''}`;
  if (target.dataset.job !== rendered) {
    target.dataset.job = rendered;
    const nodes = [];
    if (job.assemblyPartsDir && job.mode !== 'chat') {
      const bar = el('div', 'thread-batch-bar');
      const actions = el('div', 'batch-bar-actions');
      actions.append(button('打开总输出目录', 'button secondary compact', wrap(() => api.invoke('open-job-output', job.id)), 'folder'));
      if (!running(job.status)) {
        const resumeBtn = button('继续 / 重跑分阶段总装配', 'button primary compact', wrap(() => launchAssemblyAgent({
          jobId: job.id,
          partsDir: job.assemblyPartsDir,
          assemblySheets: job.assemblySheets || [],
          projectId: job.projectId,
          title: job.title,
          notes: $('notes').value,
          resume: true
        })), 'cube');
        resumeBtn.id = 'job-resume-assembly';
        actions.append(resumeBtn);
      }
      bar.append(el('span', 'muted', `输出目录：${job.output}`), actions);
      nodes.push(bar);
    } else if (job.output && (job.results?.length > 1 || job.label === '并行零件建模' || job.label === '并行建模与自动装配')) {
      const bar = el('div', 'thread-batch-bar');
      const actions = el('div', 'batch-bar-actions');
      const openBtn = button('打开总输出目录', 'button secondary compact', wrap(() => api.invoke('open-job-output', job.id)), 'folder');
      actions.append(openBtn);
      const failedCount = (job.results || []).filter(r => r && !r.ok && r.kind !== 'staged_assembly').length;
      if (!running(job.status) && failedCount > 0 && (job.taskSpecs?.length || job.sources?.length)) {
        const retryBtn = button(`补跑失败件（${failedCount} 件）`, 'button primary compact', wrap(() => retryFailedPartsFromJob(job)), 'refresh');
        retryBtn.id = 'job-retry-failed';
        retryBtn.title = '仅重跑未完成的零件并合并到当前输出目录，全部完成后自动衔接总装配';
        actions.append(retryBtn);
      }
      if (!running(job.status) && (job.completed > 0 || (job.results || []).some(r => r.ok))) {
        const asmBtn = button('一键分阶段总装配', `button ${failedCount > 0 ? 'secondary' : 'primary'} compact`, wrap(() => startAssemblyFromJob(job)), 'cube');
        asmBtn.id = 'job-run-assembly';
        asmBtn.title = failedCount > 0
          ? '尚有未完成零件，建议先点击「补跑失败件」再执行总装配'
          : '自动按「架构分批 → 逐批 3~5 件定位 → 清单预检 → SolidWorks 原生装配与干涉微调」完成总装配';
        actions.append(asmBtn);
      }
      bar.append(el('span', 'muted', `输出目录：${job.output}`), actions);
      nodes.push(bar);
    }
    nodes.push(...(job.results || []).map((row, index) => threadResult(job, row, index)));
    target.replaceChildren(...nodes);
  }
  if (fresh) scroll.scrollTop = 0;
  else if (follow && pending) scroll.scrollTop = scroll.scrollHeight;
}
function stageTitle(stage) {
  return [stage.label || roles[stage.role] || stage.role, stage.model || stage.connection,
    effortLabels[stage.effort] || effortLabels.default].filter(Boolean).join(' · ');
}
function threadResult(job, row, index) {
  const item = el('section', 'thread-result');
  if (job.results.length > 1 || row.error) item.append(el('h3', '', row.source));
  if (row.error) item.append(el('p', 'error-text', row.error));
  if (row.acceptance?.checks?.length) {
    const verdicts = { blocked: '有阻塞项', needs_cad_verification: '待 CAD 实测', not_evaluated: '未执行',
      review_only: '仅供审阅', verified_scope_only: '已验证本次范围', partial_scope: '仅验证局部范围' };
    const statuses = { verified: '已核验', not_verified: '尚未核验', missing_evidence: '缺证据', conflict: '有冲突',
      requires_cad_check: '待实测', not_applicable: '不适用', not_run: '未执行' };
    const details = el('details', 'thread-log');
    details.append(el('summary', '', '最终验收 · ' + (verdicts[row.acceptance.verdict] || '待复核')));
    const checks = el('ul', 'route-acceptance-list');
    for (const check of row.acceptance.checks) {
      const line = el('li');
      line.append(el('strong', '', (statuses[check.status] || '待复核') + ' · '), document.createTextNode(check.criterion));
      if (check.detail) line.append(el('p', 'step-detail', check.detail));
      if (check.evidence_ids?.length) line.append(el('p', 'step-detail', '证据：' + check.evidence_ids.join('、')));
      checks.append(line);
    }
    details.append(checks);
    item.append(details);
  }
  for (const stage of row.stages || []) {
    const box = el('div', 'thread-stage');
    box.append(el('h4', '', stageTitle(stage)), el('p', '', stage.summary));
    item.append(box);
  }
  const files = row.files || [];
  if (!files.length) return item;
  const primary = files.filter(f => /\.(pdf|sldprt|dwg)$/i.test(f));
  const selected = (primary.length ? primary : files).sort((a, b) => Number(!a.toLowerCase().endsWith('.pdf')) - Number(!b.toLowerCase().endsWith('.pdf')));
  const group = el('div', 'thread-file-list');
  group.append(...selected.map(file => artifactButton({ id: job.id, index }, file)));
  item.append(group);
  return item;
}

const stageBriefs = {
  cad_to_sw: {
    intake_review: '检查页码、图幅、单位与有效视图',
    interpret: '提取关键尺寸、孔位、键槽与配合特征',
    classify_views: '对齐多视图投影、剖视与闭合实体轮廓',
    plan: '规划建模基准面、坐标系与特征次序',
    feature_checks: '核对草图完全约束、孔深与终止条件',
    review: '重开实体核验体积、包络与特征树'
  },
  sw_to_cad: {
    interpret: '读取三维实体、孔特征与装配结构',
    plan: '确定主视图、剖视与必要移出断面',
    layout: '匹配国标图框、标准比例与视图排布',
    annotation: '生成规范尺寸标注、序号与技术要求',
    exchange: '核对 DWG / DXF / PDF 图页完整性',
    review: '独立复查图面排版、漏标与重标'
  }
};
function idleTimeline() {
  if (state.mode === 'models') {
    const briefs = stageBriefs[state.module] || {};
    return (state.workflowStages[state.module] || []).map(stage => {
      const firstSentence = String(stage.description || '').split(/[。！？]/)[0].slice(0, 32);
      return { label: stage.label, detail: briefs[stage.id] || firstSentence, idle: true };
    });
  }
  return [
    { label: '读取本地文件', detail: '核对输入图纸与 CAD 连接环境', idle: true },
    { label: '原生 CAD 执行', detail: '调用 SolidWorks / AutoCAD 生成产物', idle: true },
    { label: '回读与保存', detail: '复核实体与图面后归档结果', idle: true }
  ];
}
function emptyResult(text) {
  const box = el('div', 'empty-result');
  box.append(icon('inbox'), el('p', '', text));
  return box;
}
function renderRail() {
  const job = selectedJob();
  const current = $('current-state');
  current.textContent = job?.status === 'complete' && planOnly(job)
    ? '方案已保存' : labels[job?.status] || '等待任务';
  current.dataset.state = job?.status || '';
  $('stop-task').hidden = !job || state.active !== job.id;
  $('stop-task').disabled = job?.status === 'stopping';
  const context = $('task-context');
  context.replaceChildren();
  if (job) {
    const summary = job.mode === 'chat' ? `${job.messages.length + Number(!!job.pendingMessage)} 条消息`
      : job.total ? `${job.completed} / ${job.total} 项完成` : `${job.sources.length} 个输入文件`;
    context.append(el('strong', '', job.title), el('p', '', `${job.label} · ${summary}`));
    if (job.error) context.append(el('p', 'notice', job.error));
  }
  const timeline = $('timeline');
  const entries = job ? job.log || [] : isChatView() ? [] : idleTimeline();
  timeline.replaceChildren(...entries.map((entry, index) => {
    const status = job ? (running(job.status) && index === entries.length - 1 ? 'doing' : 'done') : '';
    const li = el('li', status);
    const detail = entry.total > 1 ? `${entry.index}/${entry.total} · ${entry.source} · ${entry.detail || ''}` : entry.detail;
    li.append(el('strong', '', entry.label));
    if (detail) li.append(el('small', 'step-detail', detail));
    return li;
  }));
  if (job && running(job.status)) timeline.scrollTop = timeline.scrollHeight;
  const count = (job?.results || []).reduce((sum, row) => sum + (row.files?.length || 0), 0);
  $('file-count').textContent = String(count);
  $('results').replaceChildren(...(job?.results?.length ? job.results.map((row, index) => resultCard(job, row, index))
    : [emptyResult(job && running(job.status) ? '正在执行。通过验证的文件会出现在这里。' : '完成任务后，这里显示文件与核验记录。')]));
}
function resultCard(job, row, index) {
  const group = el('article', 'result-group');
  const head = el('div', 'result-head');
  const source = el('strong', '', row.source); source.title = row.source;
  head.append(source);
  const arg = { id: job.id, index };
  if (row.folder) head.append(button('打开目录', 'button ghost compact', wrap(() => api.invoke('open-result', arg)), 'folder'));
  group.append(head);
  if (row.error) group.append(el('p', 'error-text', row.error));
  if (row.dwg === 'NOT_EVALUATED') group.append(el('p', '', 'DWG 已导出，尚未用 AutoCAD 回读。'));
  if (row.state === 'planning_complete' && row.ok) group.append(el('p', '', '这是候选方案，尚未生成 CAD 文件。'));
  for (const stage of row.stages || []) {
    const details = el('details');
    details.append(el('summary', '', stageTitle(stage)), el('p', '', stage.summary));
    const ul = el('ul');
    for (const item of stage.rows || []) ul.append(el('li', '', item.text || item.action));
    details.append(ul);
    group.append(details);
  }
  if (row.questions?.length) {
    const details = el('details');
    details.append(el('summary', '', `待确认 ${row.questions.length} 项`));
    const list = el('ul');
    for (const q of row.questions) list.append(el('li', '', q));
    details.append(list); group.append(details);
  }
  const files = el('div', 'result-files');
  files.append(...(row.files || []).map(file => artifactButton(arg, file)));
  group.append(files);
  return group;
}
function artifactButton(arg, file) {
  const ext = fileExtension(file);
  const preview = previewable(ext);
  const label = `${preview ? '预览' : '打开'} ${basename(file)}`;
  const b = button('', 'file-row', wrap(event => filePanel.openArtifact({ ...arg, file }, event.currentTarget)));
  b.setAttribute('aria-label', label);
  b.title = label;
  b.dataset.ext = ext;
  const type = el('span', 'file-type');
  type.append(icon(fileIcon(ext)));
  const name = el('span', 'file-label');
  name.append(el('span', 'file-name', basename(file)), el('span', 'file-format', ext.toUpperCase()));
  const action = el('span', 'file-action', preview ? '预览' : '打开');
  action.append(icon(preview ? 'chevron' : 'external'));
  b.append(type, name, action);
  return b;
}

async function refreshCAD() {
  const refreshers = [$('refresh'), $('prefs-refresh')];
  if (refreshers[0].disabled) return;
  refreshers.forEach(b => { b.disabled = true; });
  const setIndicator = (status, label) => {
    for (const [id, buttonId] of [['cad-indicator', 'cad-open'], ['start-cad-indicator', 'start-environment']]) {
      $(id).dataset.state = status;
      const control = $(buttonId);
      control.title = `CAD 环境 · ${label}`;
      control.setAttribute('aria-label', `CAD 环境：${label}`);
    }
  };
  try {
    const statuses = await api.invoke('cad-status');
    const rows = showVersions => ['SolidWorks','AutoCAD'].map((name, index) => {
      const info = statuses[name] || { state: 'missing' };
      const { state: availability, version, release, detail, installations = [] } = info;
      const row = el('div', 'cad-app');
      if (detail) row.title = detail;
      const text = el('span', 'cad-name');
      const statusLabel = {
        connected: `已连接${version ? ` · ${version.split(' ')[0]}` : ''}`,
        idle: '已安装，待连接',
        permission_mismatch: info.self_elevated ? '权限不一致（工作台为管理员）' : '权限不一致（CAD 为管理员）',
        multi_instance: '检测到多个实例',
        starting: '已启动，等待就绪…',
        missing: '未检测到安装'
      };
      text.append(el('strong', '', release ? `${name} ${release}` : name), el('small', '', statusLabel[availability] || '无法检查'));
      if (showVersions && availability !== 'idle' && installations.length > 1) {
        text.append(el('small', '', `已安装：${installations.map(item => item.label).join('、')}`));
      }
      row.append(el('span', 'cad-symbol', index ? 'DWG' : 'SW'), text);
      if (availability === 'idle') {
        const select = document.createElement('select');
        select.className = 'cad-version-select';
        select.setAttribute('aria-label', `选择 ${name} 版本`);
        if (showVersions && installations.length) {
          for (const item of installations) select.add(new Option(item.label, item.id));
          if (installations.length > 1) text.append(select);
          else text.append(el('small', '', installations[0].label));
        }
        row.append(button('打开', 'button ghost compact', wrap(async () => {
          const request = select.value ? { name, installationId: select.value } : name;
          const result = await api.invoke('cad-launch', request); showToast(result.message);
          setTimeout(() => void refreshCAD(), 4300);
        })));
      }
      else if (availability === 'permission_mismatch' || availability === 'multi_instance') {
        row.append(button('原因', 'button ghost compact', () => showToast(detail || statusLabel[availability], true)));
        row.append(dot(availability));
      } else row.append(dot(availability));
      return row;
    });
    $('cad-list').replaceChildren(...rows(false));
    $('prefs-cad-list').replaceChildren(...rows(true));
    const connectedNames = ['SolidWorks', 'AutoCAD'].filter(name => statuses[name]?.state === 'connected');
    const mismatchNames = ['SolidWorks', 'AutoCAD'].filter(name => statuses[name]?.state === 'permission_mismatch');
    const multiNames = ['SolidWorks', 'AutoCAD'].filter(name => statuses[name]?.state === 'multi_instance');
    const count = connectedNames.length;
    const status = count ? 'connected'
      : (mismatchNames.length || multiNames.length) ? 'permission_mismatch'
      : Object.values(statuses).some(x => x.state === 'idle' || x.state === 'starting') ? 'idle' : 'missing';
    const summaryLabel = count === 2 ? 'SW & AutoCAD 已就绪'
      : count === 1 ? `${connectedNames[0]} 已连接`
      : mismatchNames.length ? 'CAD 权限不一致（需同权限运行）'
      : multiNames.length ? '检测到多个 CAD 进程'
      : status === 'idle' ? 'CAD 待连接' : '未检测到 CAD';
    const summaryEl = $('start-cad-summary');
    if (summaryEl) summaryEl.textContent = summaryLabel;
    const browseDot = $('browse-cad-dot');
    if (browseDot) browseDot.dataset.state = status;
    setIndicator(status, count ? `${count} 个 CAD 软件已连接` : mismatchNames.length ? 'CAD 与工作台权限不一致' : '暂未连接 CAD 软件');
    cadPreview.refresh();
  } catch (e) {
    for (const id of ['cad-list', 'prefs-cad-list'])
      $(id).replaceChildren(el('p', 'muted', '未能检查 CAD 状态。请刷新或检查安装。'));
    const summaryEl = $('start-cad-summary');
    if (summaryEl) summaryEl.textContent = '检查 CAD 状态';
    const browseDot = $('browse-cad-dot');
    if (browseDot) browseDot.dataset.state = 'idle';
    setIndicator('idle', '未能检查 CAD 状态');
  } finally { refreshers.forEach(b => { b.disabled = false; }); }
}

function modelLabel(profile) {
  const group = state.providers.find(provider => provider.models.some(model => model.id === profile.id));
  return `${profile.model} · ${group?.name || profile.name}`;
}
function renderRoutes() {
  const module = state.routeModule;
  allowPress('[data-route]', module, 'route');
  const draft = state.routeDrafts[module] ??= Object.fromEntries((state.workflowStages[module] || [])
    .map(({ id }) => [id, routeSelection(state.routes[module]?.[id])]));
  const current = inferencePicker.selection(module);
  const currentProfile = state.profiles.find(profile => profile.id === current.modelId);
  $('route-defaults-value').textContent =
    `${currentProfile ? modelLabel(currentProfile) : '未选择当前模型'} · 思考强度：${effortLabels[current.effort]}`;
  const fields = (state.workflowStages[module] || []).map(({ id, label, description, checks = [] }, index) => {
    const choice = draft[id] ??= routeSelection(state.routes[module]?.[id]);
    if (choice.modelId && !state.profiles.some(profile => profile.id === choice.modelId)) {
      choice.modelId = '';
      choice.effort = '';
    }
    const row = el('li', 'route-stage');
    const title = el('h2');
    title.id = 'route-title-' + id;
    title.append(el('b', '', String(index + 1).padStart(2, '0')), el('span', '', label));
    const controls = el('div', 'route-fields');
    controls.setAttribute('role', 'group');
    controls.setAttribute('aria-labelledby', title.id);
    const model = el('select');
    model.id = 'route-' + id;
    model.replaceChildren(new Option('使用当前模型', ''),
      ...state.profiles.map(profile => new Option(modelLabel(profile), profile.id)));
    model.value = choice.modelId;
    model.title = model.selectedOptions[0]?.text || '';
    model.disabled = routeSaving;
    const effort = el('select');
    effort.id = 'route-effort-' + id;
    effort.disabled = routeSaving;

    function fillEfforts() {
      const profile = choice.modelId ? state.profiles.find(p => p.id === choice.modelId) : currentProfile;
      const levels = profile?.reasoningOptions ?? [...new Set(state.profiles.flatMap(p => p.reasoningOptions || []))];
      const inherited = levels.includes(current.effort) ? current.effort : 'default';
      const keys = ['default', ...levels];
      effort.replaceChildren(new Option('继承 · ' + effortLabels[inherited], ''),
        ...keys.map(level => new Option(level === 'default' ? '模型默认' : effortLabels[level], level)));
      if (choice.effort && !keys.includes(choice.effort)) {
        const unavailable = new Option((effortLabels[choice.effort] || choice.effort) + '（不可用，请重选）', choice.effort);
        unavailable.disabled = true;
        effort.add(unavailable);
      }
      effort.value = choice.effort;
    }
    model.addEventListener('change', () => {
      choice.modelId = model.value;
      model.title = model.selectedOptions[0]?.text || '';
      const profile = state.profiles.find(p => p.id === choice.modelId) || currentProfile;
      if (profile && choice.effort && choice.effort !== 'default' && !profile.reasoningOptions?.includes(choice.effort))
        choice.effort = '';
      fillEfforts();
      formNotice('route-note');
    });
    effort.addEventListener('change', () => { choice.effort = effort.value; formNotice('route-note'); });
    fillEfforts();
    for (const [input, text] of [[model, '模型'], [effort, '思考强度']]) {
      const field = el('label', '', text);
      field.htmlFor = input.id;
      field.append(input);
      controls.append(field);
    }
    row.append(title, el('p', '', description), controls);
    if (checks.length) {
      const review = el('details');
      const list = el('ul');
      list.append(...checks.map(check => el('li', '', check)));
      review.append(el('summary', '', '阶段核验标准'), list);
      row.append(review);
    }
    return row;
  });
  $('route-stages').replaceChildren(...fields);
  $('route-acceptance').replaceChildren(...Object.values(state.acceptanceRules[module] || {}).map(rule => el('li', '', rule)));
  $('save-route').disabled = routeSaving || !fields.length;
  formNotice('route-note');
}
function acceptSettings(snapshot) {
  state.settingsReady = true;
  state.routes = snapshot.routes || {};
  state.workflowStages = snapshot.workflowStages || {};
  state.acceptanceRules = snapshot.acceptanceRules || {};
  state.profiles = snapshot.profiles || [];
  state.providers = snapshot.providers || [];
  providerManager.receive(snapshot); renderRoutes(); inferencePicker.render(); renderRoleChips(); renderRail();
}
function warning(message) { $('history-warning').hidden = !message; $('history-warning').textContent = message || ''; }

async function drawingTemplates(operation = 'read', slot) {
  if (templateBusy) return;
  const controls = all('[data-template-clear], [data-template-import]');
  templateBusy = true;
  controls.forEach(b => { b.disabled = true; });
  if (operation === 'import') formNotice('template-note', '选择 DWG 后，AutoCAD 将校验纸幅和图框…');
  try {
    const channels = { read: 'drawing-templates-read', import: 'drawing-template-import', clear: 'drawing-template-clear' };
    const data = await api.invoke(channels[operation], slot);
    if (!data) { formNotice('template-note'); return; }
    for (const [key, label] of Object.entries(templateNames)) {
      const name = data.templates[key]?.name;
      const current = $(`template-${key}-name`);
      current.textContent = name || '使用内置图框';
      current.title = name || '';
      const pick = document.querySelector(`[data-template-import="${key}"]`);
      const verb = name ? '更换' : '导入';
      pick.textContent = `${verb} DWG`;
      pick.setAttribute('aria-label', `${verb} ${label} DWG`);
      document.querySelector(`[data-template-clear="${key}"]`).hidden = !name;
    }
    formNotice('template-note', operation === 'import' ? `${templateNames[slot]}模板已保存。`
      : operation === 'clear' ? `${templateNames[slot]}已恢复内置图框。` : '');
  } catch (error) { formNotice('template-note', errorText(error), true); }
  finally {
    templateBusy = false;
    controls.forEach(b => { b.disabled = false; });
    if (operation === 'clear') document.querySelector(`[data-template-import="${slot}"]`).focus({ preventScroll: true });
  }
}

async function sendChat(options = {}) {
  const id = options.id ?? (state.selected || '');
  const current = state.history.find(job => job.id === id);
  const notes = $('chat-notes');
  const typed = options.message === undefined;
  const message = typed ? notes.value.trim() : options.message;
  if (typed && state.chatReading) return showError('附件还在读取，请稍候再发送。', true);
  if (!message && !options.retry && !(typed && state.chatFiles.length)) { notes.focus(); return; }
  if (typed && !options.retry && await slashCommands.run(message)) return;
  if (state.chatPending) return;
  if (current && running(current.status)) {
    if (!typed || state.queued[id]) return;
    // Like Codex, a message sent during a reply waits and goes out when the reply finishes.
    state.queued[id] = { message, attachments: state.chatFiles.length ? [...state.chatFiles] : undefined };
    chatView.clearDraft(id); state.chatFiles = [];
    renderForm();
    return;
  }
  const inference = inferencePicker.selection();
  if (!inference.modelId) return showError('请在输入框右侧选择对话模型，或先配置模型与 API。', true);
  const profile = inferencePicker.selectedProfile();
  const provider = state.providers.find(group => group.models.some(row => row.id === inference.modelId));
  const editing = typed && state.editing?.id === id ? state.editing : null;
  const rewind = options.rewind ?? editing?.index;
  const attachments = options.attachments ?? (typed ? state.chatFiles : undefined);
  state.chatPending = true;
  showError(); renderForm();
  try {
    const job = await api.invoke('chat-start', { id, message, inference, rewind, retry: options.retry === true,
      attachments: attachments?.length ? attachments : undefined, projectId: id ? undefined : state.draftProject || undefined,
      modelName: profile?.details?.label || profile?.model || '', providerName: provider?.name || '' });
    const received = state.history.find(item => item.id === job.id);
    // The reply may finish before this call returns; keep the newer record.
    if (!received || (received.updated || '') <= (job.updated || '')) rememberJob(job);
    if (typed) { chatView.clearDraft(id || 'new'); state.chatFiles = []; state.editing = null; }
    if (state.page === 'work' && isChatView() && state.selected === id) {
      selectThread(job.id, false);
      if (!$('content').inert) notes.focus({ preventScroll: true });
    } else renderHistory();
  } catch (error) {
    if (state.page === 'work' && isChatView() && state.selected === id) showError(errorText(error), true);
    else showToast(errorText(error), true);
  } finally { state.chatPending = false; renderForm(); renderThread(); }
}

function rememberJob(job) {
  state.history = [job, ...state.history.filter(row => row.id !== job.id)].slice(0, 600);
}

const chatAttachments = createChatAttachments({ $, api, state, showToast, errorText, render: () => renderForm(),
  visionModel: () => !!inferencePicker.selectedProfile()?.details?.vision,
  active: () => state.page === 'work' && isChatView() && !selectedJob()?.archived });
function attachChatFiles() { return chatAttachments.pick(); }
const conversationFiles = createConversationFiles({ $, el, icon, button, api, wrap, showToast, errorText, selectedJob, isChat: isChatView,
  filePanel, onChanged(job) { if (job) replaceJob(job); renderThread(); renderHistory(); } });

async function compactChat() {
  const job = selectedJob();
  if (job?.mode !== 'chat') throw new Error('请先打开一个对话。');
  const inference = inferencePicker.selection();
  if (!inference.modelId) throw new Error('请先选择对话模型。');
  showToast('正在压缩较早的对话…');
  const result = await api.invoke('chat-compact', { id: job.id, inference });
  replaceJob(result.job); renderThread(); renderForm();
  showToast(`已把 ${result.compacted} 条消息压缩为摘要。`);
}

const slashCommands = createSlashCommands({ $, el, icon, input: $('chat-notes'), commands: [
  { name: 'new', label: '新建对话', icon: 'compose', run: () => newChat(currentProject()?.id || '') },
  { name: 'model', label: '选择模型', icon: 'chip', run: () => inferencePicker.open('model') },
  { name: 'effort', label: '思考强度', icon: 'bolt', run: () => inferencePicker.open('effort') },
  { name: 'compact', label: '压缩上下文', icon: 'layers', available: () => selectedJob()?.mode === 'chat', run: compactChat },
  { name: 'attach', label: '添加附件', icon: 'paperclip', run: attachChatFiles },
  { name: 'rename', label: '重命名对话', icon: 'compose', available: () => !!selectedJob(), run: () => sessionActions.rename(state.selected) },
  { name: 'pin', label: '置顶或取消置顶', icon: 'pin', available: () => !!selectedJob(), run: () => sessionActions.run(selectedJob().pinned ? 'unpin' : 'pin', state.selected) },
  { name: 'fork', label: '创建分支副本', icon: 'branch', available: () => selectedJob()?.messages?.length >= 2, run: () => sessionActions.run('fork', state.selected) },
  { name: 'export', label: '导出 Markdown', icon: 'download', available: () => !!selectedJob(), run: () => sessionActions.run('export-md', state.selected) },
  { name: 'archive', label: '归档对话', icon: 'archive', available: () => !!selectedJob() && !selectedJob().archived, run: () => sessionActions.run('archive', state.selected) },
  { name: 'delete', label: '删除对话', icon: 'trash', available: () => !!selectedJob(), run: () => sessionActions.run('delete', state.selected) },
  { name: 'instructions', label: '编辑长期指令', icon: 'settings', run: () => openSettings('personal') },
  { name: 'help', label: '查看快捷键', icon: 'keyboard', run: () => openSettings('shortcuts') }
], onError: error => showToast(errorText(error), true) });

function renderDataSettings() {
  const archived = state.history.filter(job => job.archived);
  $('archive-count').textContent = archived.length ? `${archived.length} 条已归档记录` : '没有已归档的记录';
  $('archive-clear').disabled = $('archive-view').disabled = !archived.length;
  $('records-count').textContent = `共 ${state.history.length} 条记录，其中对话 ${state.history.filter(job => job.mode === 'chat').length} 条`;
  const rows = new Map();
  for (const job of state.history) for (const message of job.messages || []) {
    const meta = message.meta;
    if (!meta?.usage) continue;
    const key = meta.model || meta.name || '未知模型';
    const row = rows.get(key) || { replies: 0, input: 0, output: 0, cached: 0, reasoning: 0 };
    row.replies++;
    for (const field of ['input', 'output', 'cached', 'reasoning']) row[field] += meta.usage[field] || 0;
    rows.set(key, row);
  }
  const table = $('usage-table');
  if (!rows.size) { table.replaceChildren(el('p', 'muted', '还没有带用量信息的回复。接口返回 usage 后会在这里汇总。')); return; }
  const head = el('div', 'usage-row usage-head');
  for (const text of ['模型', '回复', '输入', '缓存命中', '输出', '其中思考']) head.append(el('span', '', text));
  table.replaceChildren(head, ...[...rows].sort((a, b) => b[1].output - a[1].output).map(([model, row]) => {
    const line = el('div', 'usage-row');
    const hitPct = row.input > 0 ? ` (${(100 * row.cached / row.input).toFixed(1)}%)` : '';
    line.append(
      el('strong', '', model),
      el('span', '', tokens(row.replies)),
      el('span', '', tokens(row.input)),
      el('span', '', `${tokens(row.cached)}${hitPct}`),
      el('span', '', tokens(row.output)),
      el('span', '', tokens(row.reasoning))
    );
    return line;
  }));
}

function bindAgentPreferences() {
  const prefs = () => state.agentPrefs;
  const paint = () => {
    $('pref-instructions').value = prefs().instructions || '';
    for (const box of all('[data-agent-pref]')) box.checked = prefs()[box.dataset.agentPref] !== false;
  };
  const save = async next => {
    const result = await api.invoke('preferences-save', next);
    state.agentPrefs = result.preferences;
    if (result.warning) warning(result.warning);
    return result;
  };
  $('instructions-save').addEventListener('click', async () => {
    try { await save({ instructions: $('pref-instructions').value }); formNotice('instructions-note', '已保存，之后的对话都会附带这些指令。'); }
    catch (error) { formNotice('instructions-note', errorText(error), true); }
  });
  for (const box of all('[data-agent-pref]')) box.addEventListener('change', wrap(async () => {
    try { await save({ [box.dataset.agentPref]: box.checked }); }
    catch (error) { box.checked = !box.checked; throw error; }
  }));
  $('archive-view').addEventListener('click', () => { state.historyFilter = 'archived'; page('history'); });
  const clearArchived = wrap(() => sessionActions.confirmDelete(state.history.filter(job => job.archived)));
  $('archive-clear').addEventListener('click', clearArchived);
  $('history-clear-archived').addEventListener('click', clearArchived);
  all('[data-filter]').forEach(b => b.addEventListener('click', () => { state.historyFilter = b.dataset.filter; renderHistory(); }));
  return paint;
}
let paintAgentPreferences = () => {};

function bind() {
  all('[data-icon]').forEach(attachIcon);
  projectSidebar.bind();
  providerManager.bind();
  settingsNavigation.bind();
  inferencePicker.bind();
  shell.dataset.steps = preferences.steps;
  bindPreferences({ $, all, api, value: preferences, showError: error => showToast(errorText(error), true), changed(key) {
    if (key === 'output') { state.output = preferences.output || fallbackOutput; renderForm(); }
    if (key === 'steps') shell.dataset.steps = preferences.steps;
    if (key === 'panel') setRail(preferences.panel === 'open');
  } });
  all('[data-settings-link]').forEach(b => b.addEventListener('click', () => openSettings(b.dataset.settingsLink)));
  all('[data-start-module]').forEach(b => b.addEventListener('click', () => {
    newTask(b.dataset.startModule);
    if (!state.active && !state.pending) $('drop').click();
  }));
  $('start-environment').addEventListener('click', e => filePanel.openDetails('environment', e.currentTarget));
  all('button[data-page]').forEach(b => b.addEventListener('click', () => page(b.dataset.page)));
  for (const id of ['new-task', 'compact-new']) $(id).addEventListener('click', () => newTask());
  $('new-task').setAttribute('aria-label', '新建任务');
  for (const id of ['new-chat', 'compact-chat']) $(id).addEventListener('click', newChat);
  $('retry-chat').addEventListener('click', () => {
    const pendingMessage = selectedJob()?.pendingMessage;
    if (pendingMessage) { $('chat-notes').value = pendingMessage.content; $('chat-notes').focus(); }
  });
  all('[data-quick-module]').forEach(b => b.addEventListener('click', () => newTask(b.dataset.quickModule)));
  $('nav-back').addEventListener('click', () => stepNav(-1));
  $('nav-forward').addEventListener('click', () => stepNav(1));
  $('sidebar-toggle').addEventListener('click', () => setSidebar(!state.sidebarOpen));
  $('sidebar-search').addEventListener('click', () => page('history'));
  $('rail-toggle').addEventListener('click', e => setRail(!state.railOpen, e.currentTarget));
  $('cad-open').addEventListener('click', wrap(e => {
    if (state.page === 'settings') page(lastAppPage);
    filePanel.openDetails('environment', e.currentTarget);
  }));
  all('[data-jump]').forEach(button => button.addEventListener('click', () => {
    const section = $(button.dataset.jump);
    if (section.id === 'thread-log') section.open = true;
    section.scrollIntoView({ block: 'nearest' });
  }));
  $('rail-expand').addEventListener('click', () => setRailExpanded(!state.railExpanded));
  for (const id of ['rail-close', 'panel-scrim']) $(id).addEventListener('click', () => setRail(false));
  $('history-search').addEventListener('input', renderHistory);
  filePanel.bind();
  taskSummary.bind();
  sideChat.bind();
  const choosers = all('.chooser');
  const closeChoosers = except => { for (const chooser of choosers) if (chooser !== except) chooser.open = false; };
  for (const chooser of choosers) chooser.addEventListener('toggle', () => { if (chooser.open) closeChoosers(chooser); });
  document.addEventListener('pointerdown', e => closeChoosers(e.target instanceof Element ? e.target.closest('.chooser') : null));
  document.addEventListener('keydown', e => {
    if (e.defaultPrevented || document.querySelector('dialog[open]')) return;
    if (e.key === 'Escape') {
      if (state.page === 'settings') return;
      const chooser = choosers.find(x => x.open);
      if (chooser) { e.preventDefault(); chooser.open = false; chooser.querySelector('summary').focus(); }
      else if (taskSummary.dismiss(true)) e.preventDefault();
      else if (state.railExpanded) setRailExpanded(false);
      else if (state.railOpen) setRail(false);
      return;
    }
    if (e.key === 'F2' && state.page === 'work' && selectedJob() && !e.ctrlKey && !e.altKey) { e.preventDefault(); sessionActions.rename(state.selected); return; }
    if (e.ctrlKey && !e.altKey && !e.shiftKey && e.key === '.' && isChatView() && running(selectedJob()?.status)) { e.preventDefault(); $('chat-stop').click(); return; }
    if (e.ctrlKey && e.shiftKey && !e.altKey && e.key.toLowerCase() === 'n') { e.preventDefault(); newChat(); return; }
    if (!e.ctrlKey || e.altKey || e.metaKey || e.shiftKey || e.isComposing) return;
    const key = e.key.toLowerCase();
    if (key === 'n') { e.preventDefault(); newTask(); }
    if (key === 'k') { e.preventDefault(); page('history'); }
    if (key === ',') { e.preventDefault(); page('settings'); }
  });
  for (const id of ['notes', 'chat-notes']) $(id).addEventListener('keydown', e => {
    if (id === 'chat-notes' && slashCommands.handleKey(e)) return;
    if (e.ctrlKey && e.key === 'Enter' && !e.isComposing) { e.preventDefault(); $('task-form').requestSubmit(); }
  });
  $('chat-notes').addEventListener('input', () => slashCommands.update());
  $('chat-attach').addEventListener('click', wrap(attachChatFiles));
  $('chat-stop').addEventListener('click', wrap(async () => {
    const job = selectedJob();
    if (job && running(job.status)) await api.invoke('chat-stop', job.id);
  }));
  $('edit-cancel').addEventListener('click', () => { cancelEdit(); $('chat-notes').value = ''; $('chat-notes').focus(); });
  $('resend-chat').addEventListener('click', () => sendChat({ retry: true, message: '' }));
  $('archived-restore').addEventListener('click', wrap(() => sessionActions.run('unarchive', state.selected)));
  sessionActions.bind();
  chatAttachments.bind();
  conversationFiles.bind();
  paintAgentPreferences = bindAgentPreferences();
  setSidebar(state.sidebarOpen);
  all('.direction').forEach(b => b.addEventListener('click', () => {
    if (state.module !== b.dataset.module) { clearTaskAttachments(); state.taskInference = null; }
    state.module = b.dataset.module;
    state.sources = state.sources.filter(f => allowed[state.module].test(f));
    showError(); renderForm(); renderRail();
    b.closest('details').open = false; b.closest('details').querySelector('summary').focus();
  }));
  all('[data-mode]').forEach(b => b.addEventListener('click', () => {
    if (b.dataset.mode === 'local' && visualDrawing(state.sources[0])) {
      showError('PDF 和照片建模需要模型协作识图。', true);
      return;
    }
    state.mode = b.dataset.mode;
    showError(state.sources.length > limit() ? '此方式只接受一个文件。请保留一个输入文件。' : '');
    renderForm(); renderRail();
    b.closest('details').open = false; b.closest('details').querySelector('summary').focus();
  }));
  const drop = $('drop');
  drop.addEventListener('click', wrap(async () => handleSources(await api.invoke('pick-sources', {
    module: state.module, multiple: limit() > 1, projectId: currentProject()?.id
  }))));
  document.addEventListener('dragover', e => { if (Array.from(e.dataTransfer.types).includes('Files')) e.preventDefault(); });
  document.addEventListener('drop', e => e.preventDefault());
  const composer = $('composer');
  composer.addEventListener('dragover', e => {
    e.preventDefault();
    if (!isChatView() && !state.active && !state.pending && Array.from(e.dataTransfer.types).includes('Files')) composer.classList.add('dragging');
  });
  composer.addEventListener('dragleave', e => { if (!composer.contains(e.relatedTarget)) composer.classList.remove('dragging'); });
  const addTaskFiles = wrap(async (files, fromClipboard = false) => {
    const selected = state.selected;
    const previous = state.sources;
    const paths = files.length ? await handleTransferredSources(files) : fromClipboard ? await api.invoke('clipboard-files') : [];
    if (state.page === 'work' && !isChatView() && !state.active && !state.pending
        && state.selected === selected && state.sources === previous) handleSources(paths, true);
  });
  composer.addEventListener('drop', e => {
    e.preventDefault(); composer.classList.remove('dragging');
    if (!isChatView() && !state.active && !state.pending) void addTaskFiles([...e.dataTransfer.files]);
  });
  composer.addEventListener('paste', e => {
    if (isChatView() || state.active || state.pending) return;
    const files = clipboardFiles(e.clipboardData);
    if (!files.length && e.clipboardData?.getData('text/plain')) return;
    e.preventDefault();
    void addTaskFiles(files, true);
  });
  $('pick-output').addEventListener('click', wrap(async () => { const p = await api.invoke('pick-output'); if (p) { state.output = p; renderForm(); } }));
  $('quick-auto-assemble')?.addEventListener('change', e => setAutoAssemble(e.target.checked));
  $('pick-attachment').addEventListener('click', wrap(async () => {
    const key = state.mode === 'local' ? 'spec' : 'image';
    const f = await api.invoke('pick-attachment', key);
    if (f) { state[key] = f; renderForm(); }
  }));
  $('clear-attachment').addEventListener('click', () => { state[state.mode === 'local' ? 'spec' : 'image'] = ''; renderForm(); });
  $('review-drawing').addEventListener('change', renderForm);
  $('pdf-auto-rescan').addEventListener('click', () => {
    const file = state.sources[0];
    if (pdfFile(file)) void autoAnalyzePdf(file, { force: true });
  });
  $('pdf-open-split').addEventListener('click', wrap(async () => {
    if (state.pdfScan.splitDir) await api.invoke('open-split-dir', state.pdfScan.splitDir);
  }));
  $('pdf-source-page').addEventListener('input', () => {
    $('pdf-source-image').hidden = true;
    $('pdf-source-count').textContent = '';
  });
  $('pdf-source-preview').addEventListener('click', wrap(async () => {
    const file = state.sources[0];
    const pdf = pdfFile(file);
    const page = Number($('pdf-source-page').value);
    if (pdf && (!Number.isInteger(page) || page < 1 || page > 99999)) return showError('请输入有效的 PDF 页码。', true);
    const token = ++pdfPreviewToken;
    const current = () => token === pdfPreviewToken && file === state.sources[0] && (!pdf || page === Number($('pdf-source-page').value));
    showError();
    $('pdf-source-count').textContent = '正在读取…';
    try {
      const preview = pdf ? await api.invoke('pdf-page-preview', { file, page }) : await api.invoke('photo-preview', file);
      if (!current()) return;
      $('pdf-source-count').textContent = pdf ? `第 ${page} 页 / 共 ${preview.pageCount} 页` : `${preview.size.join(' × ')} 像素`;
      $('pdf-source-image').src = preview.image;
      $('pdf-source-image').hidden = false;
    } catch (error) {
      if (current()) {
        $('pdf-source-count').textContent = '';
        showError(errorText(error), true);
      }
    }
  }));
  $('task-form').addEventListener('submit', async e => {
    e.preventDefault();
    if (isChatView()) return sendChat();
    if (state.active || state.pending) return;
    const curJob = selectedJob();
    const canContinueAssembly = !!curJob && curJob.mode !== 'chat' && (
      !!curJob.assemblyPartsDir
      || curJob.label === '并行零件建模'
      || curJob.label === '并行建模与自动装配'
      || curJob.label === '分阶段分批次总装配'
    );
    if (canContinueAssembly) {
      const followNotes = $('notes').value;
      $('notes').value = '';
      return launchAssemblyAgent({
        jobId: curJob.id,
        partsDir: curJob.assemblyPartsDir || curJob.output,
        assemblySheets: curJob.assemblySheets || [],
        projectId: curJob.projectId,
        title: curJob.title,
        notes: followNotes,
        resume: true
      });
    }
    if (!state.sources.length) return showError('请先选择图纸或模型。', true);
    if (state.sources.length > limit()) return showError('此方式只接受一个文件。请移除多余文件。', true);
    const local = state.mode === 'local';
    const pdf = pdfFile(state.sources[0]);
    if (pdf && state.autoAssemble && state.pdfScan.file === state.sources[0]) {
      if (state.pdfScan.phase === 'splitting' || state.pdfScan.phase === 'classifying') {
        return showError('正在自动拆分并识别装配图与零件图，请稍候完成后再启动全流程。', true);
      }
      if ((state.pdfScan.phase === 'done' || state.pdfScan.phase === 'split_only') && state.pdfScan.selectedFiles.size > 1) {
        return runParallelFromScan();
      }
    }
    const pdfPage = Number($('pdf-source-page').value);
    if (pdf && (!Number.isInteger(pdfPage) || pdfPage < 1 || pdfPage > 99999))
      return showError('请输入有效的 PDF 页码。', true);
    const inference = inferencePicker.selection();
    if (!local && !state.settingsReady) return showError('正在读取模型设置，请稍候再提交。', true);
    if (!local && !inference.modelId && (!state.workflowStages[state.module]?.length
        || !state.workflowStages[state.module].every(({ id }) =>
          routeSelection(state.routes[state.module]?.[id]).modelId)))
      return showError('请在输入框选择当前模型，或在任务分工中为每个环节指定模型。', true);
    const selected = state.selected;
    const continuedFrom = continuation()?.id;
    state.pending = true; showError(); renderForm();
    try {
      const job = await api.invoke('start', { sources: state.sources, module: state.module, mode: state.mode, output: state.output,
        projectId: currentProject()?.id, continuedFrom,
        image: local || visualDrawing(state.sources[0]) ? '' : state.image, spec: local && state.module === 'cad_to_sw' ? state.spec : '',
        ...(pdf ? { pdfPage } : {}),
        ...(!$('review-drawing-option').hidden && $('review-drawing').checked ? { reviewDrawing: true } : {}),
        ...(!local ? { inference } : {}), notes: $('notes').value });
      if (!state.history.some(item => item.id === job.id && !running(item.status))) {
        state.active = job.id;
        rememberJob(job);
      }
      if (state.page === 'work' && !isChatView() && state.selected === selected) selectThread(job.id);
      else {
        if (state.selected === selected) resetDraft();
        renderHistory();
      }
    } catch (error) { showError(errorText(error), true); }
    finally { state.pending = false; renderForm(); }
  });
  for (const id of ['refresh', 'prefs-refresh']) $(id).addEventListener('click', () => void refreshCAD());
  const stopTask = wrap(async () => {
    if (await api.invoke('stop', state.active)) {
      const job = state.history.find(item => item.id === state.active);
      if (job) job.status = 'stopping';
      renderThread(); renderRail(); showToast('停止请求已送达，等待当前操作退出。');
    }
  });
  for (const id of ['stop-task', 'thread-stop']) $(id).addEventListener('click', stopTask);
  for (const b of all('[data-template-import]')) b.addEventListener('click', () => void drawingTemplates('import', b.dataset.templateImport));
  for (const b of all('[data-template-clear]')) b.addEventListener('click', () => void drawingTemplates('clear', b.dataset.templateClear));
  all('[data-route]').forEach(b => b.addEventListener('click', () => {
    if (state.routeModule === b.dataset.route) return;
    state.routeModule = b.dataset.route;
    renderRoutes();
    $('settings-scroll').scrollTop = 0;
  }));
  $('route-form').addEventListener('submit', async e => {
    e.preventDefault();
    const module = state.routeModule;
    const route = state.routeDrafts[module];
    const b = $('save-route');
    if (!route || b.disabled) return;
    routeSaving = true;
    b.disabled = true;
    all('#route-stages select').forEach(control => { control.disabled = true; });
    formNotice('route-note', '正在保存…');
    try {
      const snapshot = await api.invoke('routes-save', { module, route });
      delete state.routeDrafts[module];
      acceptSettings(snapshot);
      if (state.routeModule === module) formNotice('route-note', '任务分工已保存。');
    } catch (error) {
      if (state.routeModule === module) formNotice('route-note', errorText(error), true);
    } finally {
      routeSaving = false;
      all('#route-stages select').forEach(control => { control.disabled = false; });
      b.disabled = !state.workflowStages[state.routeModule]?.length;
    }
  });
  api.on('pdf-scan-progress', item => {
    if (!item || item.token !== state.pdfScan.token || state.pdfScan.phase !== 'classifying') return;
    const text = [item.label, item.detail].filter(Boolean).join(' · ');
    if (text) {
      state.pdfScan.progressText = text;
      $('pdf-split-status').textContent = text;
    }
  });
  api.on('progress', item => {
    const job = state.history.find(j => j.id === item.id);
    if (!job) return;
    job.log = [...job.log, item].slice(-120);
    if (job.id === state.selected) { renderThread(); renderRail(); }
  });
  api.on('finished', ({ job, warning: warn }) => {
    state.active = ''; state.pending = false;
    rememberJob(job);
    renderForm(); renderHistory(); renderThread(); renderRail(); filePanel.renderFiles(); warning(warn);
    showToast(job.status === 'complete' && planOnly(job)
      ? '模型方案已保存。' : `任务${labels[job.status] || '结束'}。`, job.status === 'failed');
  });
  api.on('assembly-auto-started', ({ job: asmJob, sourceJobId }) => {
    if (!asmJob?.id) return;
    if (asmJob.mode !== 'chat' && running(asmJob.status)) state.active = asmJob.id;
    rememberJob(asmJob);
    renderHistory(); renderForm();
    if (state.page === 'work' && state.selected === sourceJobId) {
      state.draftKind = asmJob.mode === 'chat' ? 'chat' : 'cad';
      selectThread(asmJob.id, false);
    }
    showToast('全部零件建模完成，已自动启动分阶段 SolidWorks 总装配…');
  });
  api.on('cad-preview', cadPreview.setTarget);
  api.on('chat-delta', item => { chatView.receive(item); sideChat.receiveDelta(item); });
  api.on('agent-job', job => {
    // A CAD task started by the chat model runs like a normal task and shows in the sidebar.
    state.active = job.id;
    rememberJob(job);
    renderHistory(); renderForm(); renderCadPreview();
  });
  api.on('chat-finished', ({ job, warning: warn }) => {
    chatView.done(job.id); replaceJob(job);
    sideChat.onFinished(job);
    const queued = state.queued[job.id];
    delete state.queued[job.id];
    if (queued && job.status === 'complete') void sendChat({ id: job.id, ...queued });
    else if (queued && state.selected === job.id && !$('chat-notes').value) $('chat-notes').value = queued.message;
    renderHistory(); renderThread(); renderForm(); renderRail(); renderDataSettings(); warning(warn);
    if (warn) showToast(warn, true);
    else if (job.id !== state.selected && !(sideChat.isOpen() && sideChat.activeId() === job.id) && job.status === 'complete') {
      showToast(`「${job.title}」已回复。`, false, { label: '查看', run: () => selectThread(job.id) });
    }
  });
  api.on('closing', () => showToast('正在结束工作，完成后关闭窗口。'));
}

bind();
renderForm(); renderHistory(); renderThread(); renderRail();
void refreshCAD();
api.invoke('bootstrap').then(data => {
  $('version').textContent = data.version;
  $('about-version').textContent = `v${data.version}`;
  fallbackOutput = data.output;
  state.output ||= fallbackOutput; state.history = data.history || []; state.projects = data.projects || [];
  state.active = state.history.find(job => job.mode !== 'chat' && running(job.status))?.id || '';
  cadPreview.setTarget(data.cadPreview);
  state.agentPrefs = data.preferences || {};
  paintAgentPreferences();
  renderForm(); renderHistory(); renderThread(); filePanel.renderFiles(); renderDataSettings(); warning(data.warning);
}).catch(error => showToast(errorText(error), true));
api.invoke('settings-read').then(acceptSettings)
  .catch(error => formNotice('providers-note', errorText(error), true));
