'use strict';
const { contextBridge, ipcRenderer, webUtils } = require('electron');
const channels = new Set(['bootstrap', 'theme', 'pick-sources', 'pick-attachment', 'pick-output', 'pdf-page-preview', 'photo-preview',
  'pdf-split-all', 'pdf-inspect-sheets', 'start-parallel-parts', 'retry-failed-parts', 'start-assembly-agent', 'open-split-dir', 'open-job-output',
  'clipboard-files', 'source-bytes', 'cad-status', 'cad-launch', 'cad-windows', 'cad-preview-select', 'cad-window-restore', 'cad-minimized-frame', 'open-output-root',
  'drawing-templates-read', 'drawing-template-import', 'drawing-template-clear',
  'providers-save', 'providers-delete', 'providers-discover', 'project-add', 'project-remove', 'chat-start',
  'settings-read', 'settings-save', 'settings-delete', 'settings-test', 'routes-save', 'start', 'stop', 'open-result', 'open-source', 'pdf-bytes', 'artifact-text',
  'preferences-save', 'job-update', 'job-delete', 'job-export', 'chat-stop', 'chat-fork', 'chat-compact', 'chat-attach', 'chat-attach-paths', 'chat-attach-bytes', 'open-external', 'copy-text',
  'chat-files', 'chat-file-action', 'chat-file-bytes', 'chat-folder-open', 'chat-approve']);
const events = new Set(['progress', 'finished', 'chat-finished', 'chat-delta', 'closing', 'agent-job', 'cad-preview', 'pdf-scan-progress', 'assembly-auto-started']);
contextBridge.exposeInMainWorld('desktop', {
  invoke(name, value) {
    if (!channels.has(name)) throw new Error('未知操作。');
    return ipcRenderer.invoke(`mech:${name}`, value);
  },
  on(name, handler) {
    if (!events.has(name) || typeof handler !== 'function') throw new Error('未知事件。');
    ipcRenderer.on(`mech:${name}`, (_event, value) => handler(value));
  },
  filePath(file) { return webUtils.getPathForFile(file); }
});
