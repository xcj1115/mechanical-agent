import { createModelDetail } from './model-detail.mjs';
import { API_PROTOCOLS, PRESETS, presetFor, protocolName } from './provider-presets.mjs';

const MAX_MODELS = 32;
const REASONING_MODES = [
  ['auto', '自动'], ['none', '不发送强度'], ['compatible', '兼容 API · 低 / 中 / 高'],
  ['compatible_xhigh', '兼容 API · 含超高'], ['openai', 'OpenAI reasoning_effort · 极简至最高'],
  ['deepseek', 'DeepSeek · 关闭 / 低 / 高 / 最高'], ['openrouter', 'OpenRouter reasoning'], ['qwen', '通义 / 硅基流动 enable_thinking'],
  ['thinking_toggle', '智谱 / 豆包 thinking 开关'], ['anthropic', 'Claude thinking 预算']
];

export function createSettingsNavigation({ $, all, onSelect, onBack }) {
  const nav = all('[data-settings-nav]');
  const search = $('settings-search');
  const panels = all('[data-settings-panel]');
  const scroll = $('settings-scroll');

  function filter() {
    const query = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    for (const item of nav) item.hidden = !query.every(word => item.dataset.keywords.toLowerCase().includes(word));
    for (const group of all('.settings-nav-group')) group.hidden = !group.querySelector('button:not([hidden])');
    $('settings-search-empty').hidden = nav.some(item => !item.hidden);
  }

  function show(panel, { focus = true } = {}) {
    for (const item of nav) {
      if (item.dataset.settingsNav === panel) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    }
    for (const section of panels) section.hidden = section.dataset.settingsPanel !== panel;
    scroll.scrollTop = 0;
    if (focus) panels.find(section => !section.hidden)?.querySelector('h1')?.focus({ preventScroll: true });
    onSelect(panel);
  }

  function reset() { search.value = ''; filter(); }
  function bind() {
    for (const item of nav) item.addEventListener('click', () => show(item.dataset.settingsNav));
    search.addEventListener('input', filter);
    search.addEventListener('keydown', event => {
      if (event.isComposing) return;
      if (event.key === 'Escape' && search.value) { event.preventDefault(); reset(); }
      if (event.key === 'Enter') {
        event.preventDefault();
        const first = nav.find(item => !item.hidden);
        if (first) { reset(); show(first.dataset.settingsNav); }
      }
    });
    $('settings-back').addEventListener('click', onBack);
    $('routes-from-models').addEventListener('click', () => { reset(); show('routes'); });
    $('models-from-routes').addEventListener('click', () => { reset(); show('providers'); });
  }
  return { bind, show, reset };
}

export function createProviderManager({ $, all, api, el, icon, button, formNotice, errorText, acceptSettings, routes }) {
  const form = $('profile-form');
  const name = $('profile-name');
  const url = $('profile-url');
  const key = $('profile-key');
  const id = $('profile-id');
  const clearKey = $('clear-key');
  const notice = $('profile-note');
  const heading = $('editor-title');
  const rows = $('catalog-rows');
  const picker = $('discovered-models');
  const getModels = $('fetch-models');
  const add = $('new-profile');
  const list = $('profiles');
  const dialog = $('delete-dialog');
  const protocol = $('profile-api');
  const presetList = $('provider-presets');
  const kinds = () => [...presetList.querySelectorAll('[data-provider-kind]')];
  const checks = new Map();
  let providers = [], current = null, currentKind = 'custom', pendingDelete = null;
  let discovered = [], discoveredDetails = {}, ready = false, busy = false, revision = 0, sequence = 0, customDraft;

  const fields = () => [...rows.querySelectorAll('input[data-model-id]')];
  const entered = () => fields().map(input => input.value.trim()).filter(Boolean);
  const routeCount = members => Object.values(routes()).flatMap(route => Object.values(route)).filter(item => members.has(typeof item === 'string' ? item : item?.modelId)).length;
  const findAction = (providerId, action) => [...list.querySelectorAll('[data-provider-action]')]
    .find(item => item.dataset.provider === providerId && item.dataset.providerAction === action);

  function providerRow(provider) {
    const value = checks.get(provider.id);
    const health = value?.state || 'untested';
    const label = { untested: '未测试', pass: '连接成功', fail: '测试失败', testing: '测试中' }[health];
    const row = el('li', 'provider-row');
    row.dataset.providerRow = provider.id;
    row.dataset.editing = String(!form.hidden && current?.id === provider.id);
    const identity = el('div', 'provider-identity');
    const mark = el('span', 'provider-glyph');
    mark.dataset.kind = provider.kind; mark.append(icon('chip'));
    const copy = el('div', 'provider-copy');
    const title = el('div', 'provider-title-line');
    const status = el('span', 'provider-status', label);
    status.dataset.state = health;
    if (value?.model) status.title = `${value.model}${value.error ? `：${value.error}` : ''}`;
    title.append(el('strong', '', provider.name), el('span', 'provider-kind', `${presetFor(provider.kind).name} · ${protocolName(provider.api)}`), status);
    const preview = provider.models.slice(0, 2).map(m => m.model).join('、');
    const details = el('span', 'provider-meta', `${provider.models.length} 个模型 · ${preview}${provider.models.length > 2 ? '…' : ''}`);
    details.title = provider.models.map(m => m.model).join('、');
    copy.append(title, details);
    identity.append(mark, copy);
    const actions = el('div', 'provider-actions');
    function action(text, verb, handler, style) {
      const control = button(text, `button ${style} provider-action`, () => handler(provider));
      control.dataset.providerAction = verb;
      control.dataset.provider = provider.id;
      control.setAttribute('aria-label', `${text}：${provider.name}`);
      return control;
    }
    const testButton = action('测试', 'test', test, 'ghost');
    testButton.setAttribute('aria-disabled', String(health === 'testing'));
    testButton.title = `测试 ${provider.models[0].model}`;
    const edit = action('编辑', 'edit', open, 'secondary');
    edit.setAttribute('aria-controls', form.id);
    edit.setAttribute('aria-expanded', row.dataset.editing);
    const remove = action('删除', 'delete', openDelete, 'danger');
    edit.disabled = remove.disabled = busy;
    actions.append(testButton, edit, remove);
    row.append(identity, actions);
    return row;
  }

  function render() {
    const active = document.activeElement?.dataset || {};
    list.replaceChildren(...providers.map(providerRow));
    if (active.provider) findAction(active.provider, active.providerAction)?.focus({ preventScroll: true });
    $('provider-empty').hidden = !ready || Boolean(providers.length);
    const count = $('provider-count');
    count.hidden = !providers.length;
    count.textContent = `${providers.length} 个`;
    add.disabled = !ready || busy;
    add.hidden = !form.hidden;
    add.setAttribute('aria-expanded', String(!form.hidden));
  }

  function receive(snapshot) {
    ready = true;
    providers = snapshot.providers || [];
    for (const id of checks.keys()) if (!providers.some(p => p.id === id)) checks.delete(id);
    render();
  }

  function message(text = '', error = false, focus = false) {
    formNotice('profile-note', text, error);
    if (text && focus) notice.focus();
  }

  function setBusy(value) {
    busy = value;
    $('provider-fields').disabled = value;
    $('close-profile').disabled = value;
    form.setAttribute('aria-busy', String(value));
    render();
  }

  function updateCatalog() {
    const inputs = fields();
    const selected = entered();
    const existingNames = new Set(selected);
    inputs.forEach((input, i) => {
      const row = input.closest('.catalog-model');
      row.querySelector('.catalog-index').textContent = `${i + 1}`.padStart(2, '0');
      row.querySelector('.catalog-label').textContent = `模型 ID ${i + 1}`;
      row.querySelector('button').setAttribute('aria-label', `移除模型 ${i + 1}`);
      row.querySelector('select').setAttribute('aria-label', `模型 ${i + 1} 的思考强度协议`);
    });
    $('catalog-count').textContent = selected.length ? `${selected.length} 个` : '';
    $('catalog-empty').hidden = Boolean(inputs.length);
    $('add-model').disabled = inputs.length >= MAX_MODELS;
    getModels.disabled = !url.value.trim();
    const choices = discovered.filter(value => !existingNames.has(value));
    const old = picker.value;
    picker.replaceChildren(...choices.map(value => new Option(value, value)));
    if (choices.includes(old)) picker.value = old;
    $('catalog-discovery').hidden = !choices.length;
    $('add-discovered').disabled = !choices.length || (inputs.length >= MAX_MODELS && selected.length >= inputs.length);
    const removed = new Set(current?.models.filter(m => !existingNames.has(m.model)).map(m => m.id));
    const count = routeCount(removed);
    const warning = $('catalog-route-warning');
    warning.hidden = !count;
    warning.textContent = count ? `保存后会清除 ${count} 项引用已移除模型的任务分工。` : '';
  }

  function addModel(value = '', focus = true, reasoning = 'auto', meta = {}, detected = null) {
    if (fields().length >= MAX_MODELS) return;
    const row = el('div', 'catalog-model');
    const label = el('label');
    const line = el('span', 'catalog-index');
    line.setAttribute('aria-hidden', 'true');
    const input = el('input');
    input.id = `catalog-model-${++sequence}`;
    input.dataset.modelId = '';
    input.type = 'text'; input.value = value; input.maxLength = 180; input.spellcheck = false;
    input.autocomplete = 'off'; input.placeholder = '输入模型 ID';
    label.htmlFor = input.id;
    label.append(line, el('span', 'sr-only catalog-label', '模型 ID'), input);
    const remove = button('', 'icon-button provider-action', () => {
      const next = row.nextElementSibling?.querySelector('input') || row.previousElementSibling?.querySelector('input');
      row.remove(); updateCatalog(); (next || $('add-model')).focus();
    }, 'close');
    remove.title = '移除模型';
    const protocol = el('select', 'model-reasoning');
    protocol.dataset.modelReasoning = '';
    protocol.title = '思考强度协议';
    protocol.replaceChildren(...REASONING_MODES.map(([value, text]) => new Option(text, value)));
    protocol.value = reasoning;
    const detail = createModelDetail({ el, button, row, protocol, meta, detected, discovered: () => discoveredDetails[input.value.trim()] });
    row.append(label, protocol, remove, detail.toggle, detail.panel);
    input.addEventListener('input', () => { fields().forEach(field => field.setCustomValidity('')); updateCatalog(); });
    rows.append(row);
    syncProtocol();
    if (focus) { updateCatalog(); input.focus(); }
  }

  function updateKind(kind) {
    currentKind = presetFor(kind).kind;
    const preset = presetFor(currentKind);
    for (const item of kinds()) {
      item.setAttribute('aria-checked', String(item.dataset.providerKind === currentKind));
      item.tabIndex = item.dataset.providerKind === currentKind ? 0 : -1;
    }
    $('provider-kind-help').textContent = preset.help || (preset.kind === 'custom' ? ''
      : `已填入 ${preset.name} 的官方地址和协议，通常只需要再填 API 密钥。`);
    $('provider-kind-help').hidden = !$('provider-kind-help').textContent;
    name.placeholder = preset.kind === 'custom' ? '输入供应商名称' : preset.name;
    key.placeholder = current?.hasKey ? '已保存，留空则保留' : preset.kind === 'ollama' ? '本机 Ollama 无需密钥' : '输入 API 密钥';
  }

  function syncProtocol() {
    const fixed = ['anthropic', 'gemini'].includes(protocol.value);
    const about = API_PROTOCOLS.find(([value]) => value === protocol.value)?.[2] || '';
    $('profile-api-help').textContent = `适用于：${about}。显示名称和供应商 ID 可以不填。`;
    $('profile-api-help').title = $('profile-api-help').textContent;
    for (const select of rows.querySelectorAll('select[data-model-reasoning]')) {
      select.disabled = fixed;
      select.title = fixed ? '思考强度由所选 API 协议决定' : '思考强度协议';
    }
  }

  function open(provider = null) {
    if (busy || !ready) return;
    revision++;
    current = provider;
    customDraft = null;
    discovered = [];
    current = provider;
    updateKind(provider?.kind || 'custom');
    protocol.value = provider?.api || presetFor(currentKind).api;
    id.value = provider?.id || '';
    id.readOnly = Boolean(provider);
    id.setCustomValidity('');
    name.value = provider?.name || '';
    url.value = provider?.base_url || '';
    key.value = '';
    $('key-state').textContent = provider?.hasKey ? '已加密保存' : '可选';
    $('clear-key-row').hidden = !provider?.hasKey;
    clearKey.checked = false;
    key.disabled = false;
    rows.replaceChildren();
    for (const row of provider?.models || [{ model: '' }]) addModel(row.model, false, row.reasoning || 'auto', row.meta || {}, row.detected || null);
    syncProtocol();
    heading.textContent = provider ? `编辑 ${provider.name}` : '添加模型供应商';
    $('save-profile').textContent = provider ? '保存更改' : '创建供应商';
    form.hidden = false;
    formNotice('providers-note'); message(); updateCatalog(); render();
    heading.focus({ preventScroll: true });
    const scroll = $('settings-scroll');
    scroll.scrollTop += form.getBoundingClientRect().top - scroll.getBoundingClientRect().top - 12;
  }

  function close(restoreFocus = true) {
    if ((busy && restoreFocus) || form.hidden) return;
    const previousId = current?.id;
    revision++;
    current = null;
    discovered = [];
    form.hidden = true;
    key.value = '';
    if (busy) setBusy(false); else render();
    if (restoreFocus) (findAction(previousId, 'edit') || add).focus();
  }

  function chooseKind(kind, focus = false) {
    if (kind === currentKind || busy) return;
    const preset = presetFor(kind);
    const presetUrl = PRESETS.some(item => item.url && item.url === url.value.trim());
    if (!url.value.trim() || presetUrl || preset.kind !== 'custom') url.value = preset.url;
    if (presetFor(currentKind).name === name.value.trim()) name.value = '';
    protocol.value = preset.api;
    // A key typed for one vendor must not be sent to another vendor's address.
    key.value = '';
    // Replace a model that the previous vendor preset filled in; keep anything the user typed.
    const suggested = new Set(presetFor(currentKind).models);
    const inputs = fields();
    if (inputs.length === 1 && (!inputs[0].value.trim() || suggested.has(inputs[0].value.trim()))) inputs[0].value = preset.models[0] || '';
    discovered = preset.models.slice(1);
    updateKind(kind); syncProtocol(); updateCatalog();
    message(discovered.length ? `可用「加入目录」添加 ${preset.name} 的其他常用模型，或点「获取可用模型」读取接口目录。` : '');
    if (focus) presetList.querySelector(`[data-provider-kind="${kind}"]`)?.focus();
  }

  function payload() {
    const preset = presetFor(currentKind);
    return { current: current?.id || '', provider_id: id.value.trim(), name: name.value.trim(), kind: currentKind, api: protocol.value,
      preset_name: preset.kind === 'custom' ? '' : preset.name,
      base_url: url.value.trim(), key: key.value, clearKey: clearKey.checked, models: entered(),
      model_reasoning: Object.fromEntries(fields().filter(input => input.value.trim()).map(input =>
        [input.value.trim(), input.closest('.catalog-model').querySelector('select').value])),
      model_meta: Object.fromEntries(fields().filter(input => input.value.trim()).map(input =>
        [input.value.trim(), input.closest('.catalog-model').modelDetail.value()])) };
  }

  async function discover() {
    if (busy || !url.reportValidity()) return;
    const turn = revision;
    const draft = payload();
    const idBefore = current?.id;
    setBusy(true); message('正在获取模型目录…');
    try {
      const data = await api.invoke('providers-discover', draft);
      if (revision !== turn) return;
      discovered = data.discovered;
      discoveredDetails = data.details || {};
      updateCatalog();
      message(discovered.length ? `找到 ${discovered.length}${data.truncated ? '+' : ''} 个模型，请选择要加入的模型。`
        : '接口未列出可用模型，可手动填写模型 ID。');
    } catch (error) {
      if (revision === turn) { discovered = []; updateCatalog(); message(errorText(error), true, true); }
    } finally {
      if (turn === revision && current?.id === idBefore) {
        setBusy(false);
        if (document.activeElement !== notice) {
          (discovered.length && !$('catalog-discovery').hidden ? picker : getModels).focus({ preventScroll: true });
        }
      }
    }
  }

  async function save(event) {
    event.preventDefault();
    if (busy) return;
    const draft = payload();
    const unique = new Set();
    for (const input of fields()) {
      const item = input.value.trim();
      const error = /\s/.test(item) ? '模型 ID 不能包含空格。' : unique.has(item) && item ? '模型 ID 已在目录中。' : '';
      input.setCustomValidity(error);
      if (item) unique.add(item);
    }
    if (!form.reportValidity()) return;
    if (!draft.models.length) { message('至少添加一个模型 ID。', true); (fields()[0] || $('add-model')).focus(); return; }
    const turn = revision;
    setBusy(true); message('正在保存供应商…');
    try {
      const snapshot = await api.invoke('providers-save', draft);
      checks.delete(snapshot.selectedProvider);
      acceptSettings(snapshot);
      if (turn === revision) {
        close(false);
        formNotice('providers-note', '供应商已保存。');
        findAction(snapshot.selectedProvider, 'edit')?.focus();
      }
    } catch (error) {
      if (turn === revision) message(errorText(error), true, true);
    } finally {
      if (turn === revision) setBusy(false);
    }
  }

  async function test(provider) {
    if (checks.get(provider.id)?.state === 'testing') return;
    const { id, model } = provider.models[0];
    const pending = { state: 'testing', model };
    checks.set(provider.id, pending); render();
    formNotice('providers-note', `正在测试 ${provider.name} · ${model}…`);
    try {
      await api.invoke('settings-test', id);
      if (checks.get(provider.id) === pending) {
        checks.set(provider.id, { state: 'pass', model });
        formNotice('providers-note', `连接成功：${provider.name} · ${model}`);
      }
    } catch (error) {
      if (checks.get(provider.id) === pending) {
        checks.set(provider.id, { state: 'fail', model, error: errorText(error) });
        formNotice('providers-note', `${provider.name}：${errorText(error)}`, true);
      }
    } finally { render(); }
  }

  function openDelete(provider) {
    pendingDelete = provider;
    const count = routeCount(new Set(provider.models.map(m => m.id)));
    $('delete-text').textContent = `删除“${provider.name}”及其 ${provider.models.length} 个模型？${count ? `相关的 ${count} 项任务分工也会清除。` : ''}`;
    dialog.returnValue = 'cancel';
    dialog.showModal();
  }

  async function deleteProvider() {
    const provider = pendingDelete;
    pendingDelete = null;
    if (!provider || dialog.returnValue !== 'delete') return;
    if (current?.id === provider.id) close(false);
    try {
      acceptSettings(await api.invoke('providers-delete', provider.id));
      formNotice('providers-note', '供应商已删除。');
      if (!$('settings-providers').hidden && !$('settings-page').hidden) (form.hidden ? add : heading).focus();
    } catch (error) { formNotice('providers-note', errorText(error), true); }
  }

  function bind() {
    add.addEventListener('click', () => open());
    protocol.replaceChildren(...API_PROTOCOLS.map(([value, label]) => new Option(label, value)));
    protocol.addEventListener('change', () => { discovered = []; syncProtocol(); updateCatalog(); });
    presetList.replaceChildren(...PRESETS.map(preset => {
      const item = button('', 'provider-preset-option', () => chooseKind(preset.kind));
      item.dataset.providerKind = preset.kind;
      item.setAttribute('role', 'radio');
      item.setAttribute('aria-checked', 'false');
      item.title = preset.url ? `${preset.name} · ${preset.url}` : preset.help;
      item.append(el('span', 'provider-preset-mark', preset.kind === 'custom' ? '+' : [...preset.name][0].toUpperCase()), el('span', '', preset.name));
      return item;
    }));
    presetList.addEventListener('keydown', event => {
      const items = kinds();
      const index = items.findIndex(item => item.dataset.providerKind === currentKind);
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[event.key];
      if (!step) return;
      event.preventDefault();
      chooseKind(items[(index + step + items.length) % items.length].dataset.providerKind, true);
    });
    for (const control of [$('close-profile'), $('cancel-profile')]) control.addEventListener('click', () => close());
    form.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !busy && !event.isComposing) { event.preventDefault(); close(); }
    });
    form.addEventListener('submit', save);
    id.addEventListener('input', () => id.setCustomValidity(''));
    for (const field of [url, key]) field.addEventListener('input', () => { discovered = []; updateCatalog(); });
    clearKey.addEventListener('change', () => { key.disabled = clearKey.checked; key.value = ''; discovered = []; updateCatalog(); });
    $('add-model').addEventListener('click', () => addModel());
    getModels.addEventListener('click', discover);
    $('add-discovered').addEventListener('click', () => {
      const value = picker.value;
      if (!value) return;
      const blank = fields().find(input => !input.value.trim());
      if (blank) { blank.value = value; updateCatalog(); blank.focus(); }
      else addModel(value);
    });
    dialog.addEventListener('close', deleteProvider);
  }

  return { bind, receive, close };
}
