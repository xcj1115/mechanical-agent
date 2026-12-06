export const effortLabels = Object.freeze({ default: '默认', off: '关闭', minimal: '极简', low: '低', medium: '中', high: '高',
  xhigh: '超高', max: '最高', on: '开启' });
const order = Object.keys(effortLabels);
const descriptions = {
  default: '不发送强度参数，由接口决定', off: '快速响应，不启用深度思考', minimal: '只做极少推理，延迟最低',
  low: '较快地分析输入', medium: '平衡速度和分析深度', high: '为复杂问题多做推理',
  xhigh: '分配更多时间进行推理', max: '使用此接口的最高强度', on: '启用模型的思考模式'
};
export const routeSelection = value => typeof value === 'string' ? { modelId: value, effort: '' }
  : { modelId: value?.modelId || '', effort: value?.effort || '' };
export const protocolNames = { none: '不发送强度', compatible: 'OpenAI 兼容 · 低/中/高', compatible_xhigh: 'OpenAI 兼容 · 含超高',
  openai: 'OpenAI reasoning_effort', deepseek: 'DeepSeek thinking', openrouter: 'OpenRouter reasoning', qwen: '通义 / 硅基 enable_thinking',
  thinking_toggle: '智谱 / 豆包 thinking 开关', anthropic: 'Claude thinking 预算' };
const shortTokens = value => value >= 1_000_000 ? `${+(value / 1_000_000).toFixed(1)}M` : `${Math.round(value / 1000)}K`;
export function modelSummary(profile) {
  const details = profile?.details || {};
  const levels = (profile?.reasoningOptions || []).map(level => effortLabels[level]);
  return [details.context ? `${shortTokens(details.context)} 上下文` : '', details.maxOutput ? `输出 ${shortTokens(details.maxOutput)}` : '',
    details.vision ? '图片' : '', levels.length ? `思考 ${levels.join('/')}` : '不支持强度'].filter(Boolean).join(' · ');
}
export function createInferencePicker({ $, el, icon, button, state, isChat, onSelect, openSettings }) {
  const storageKey = 'mechanical-agent.inference.v1';
  let remembered = {};
  try { remembered = JSON.parse(localStorage.getItem(storageKey)) || {}; } catch { /* use defaults */ }
  const chip = $('inference-chip');
  const popover = $('inference-popover');
  const search = $('model-search');
  const slider = $('inference-effort-list');
  let view = 'effort', dragging = false, fromChip = false;
  const context = () => isChat() ? 'chat' : state.module;
  const usesModels = () => isChat() || state.mode === 'models';
  const providerOf = id => state.providers.find(group => group.models.some(row => row.id === id));
  const displayName = profile => profile?.details?.label || profile?.model || '';

  function selection(key = context()) {
    const saved = (key !== 'chat' ? state.taskInference : null) ?? remembered[key]
      ?? (key !== 'chat' ? (remembered.current ?? remembered.chat) : undefined);
    const modelId = state.profiles.some(row => row.id === saved?.modelId) ? saved.modelId : '';
    const levels = available(modelId, key);
    return { modelId, effort: levels.includes(saved?.effort) ? saved.effort : 'default' };
  }

  function available(modelId, key = context()) {
    const ids = modelId ? [modelId] : key === 'chat' ? [] : Object.values(state.routes[key] || {})
      .map(routeSelection).filter(choice => !choice.effort).map(choice => choice.modelId).filter(Boolean);
    const models = ids.map(id => state.profiles.find(row => row.id === id));
    return ['default', ...order.slice(1).filter(level => models.length && models.every(row => row?.reasoningOptions?.includes(level)))];
  }

  function defaultNote(modelId) {
    const preferred = state.profiles.find(row => row.id === modelId)?.details?.defaultEffort;
    return preferred ? `使用模型默认档：${effortLabels[preferred]}` : descriptions.default;
  }

  function remember(next) {
    if (!isChat()) state.taskInference = null;
    remembered = { ...remembered, [context()]: next, ...(next.modelId ? { current: next } : {}) };
    try { localStorage.setItem(storageKey, JSON.stringify(remembered)); } catch { /* this window still uses the selection */ }
  }

  function open(next = 'effort', focus = true) {
    view = next;
    popover.hidden = false;
    chip.setAttribute('aria-expanded', 'true');
    render();
    if (!focus) return;
    if (view === 'model') {
      const list = [...$('inference-model-list').querySelectorAll('.inference-option')];
      (list.find(row => row.getAttribute('aria-pressed') === 'true') || list[0] || search).focus({ preventScroll: true });
    } else ((!slider.hidden && slider.querySelector('[aria-checked="true"]')) || $('inference-model-link')).focus({ preventScroll: true });
  }

  function close(restore = true) {
    if (popover.hidden) return;
    popover.hidden = true;
    search.value = '';
    chip.setAttribute('aria-expanded', 'false');
    if (restore) chip.focus({ preventScroll: true });
  }

  function chooseEffort(value, focus = true) {
    const saved = selection();
    if (value === saved.effort) return;
    remember({ modelId: saved.modelId, effort: value });
    onSelect();
    if (focus) slider.querySelector(`[data-effort="${value}"]`)?.focus({ preventScroll: true });
  }

  function chooseModel(modelId) {
    const saved = selection();
    const effort = modelId === saved.modelId ? saved.effort : 'default';
    remember({ modelId, effort });
    search.value = '';
    onSelect();
    if (available(modelId).length > 1) open('effort');
    else close();
  }

  function option(name, selected, action, sub, aria) {
    const row = button('', 'inference-option', action);
    row.setAttribute('aria-pressed', String(selected));
    row.setAttribute('aria-label', aria || name);
    if (sub) row.setAttribute('aria-description', sub);
    const text = el('span', 'inference-option-text');
    text.append(el('strong', '', name));
    if (sub) text.append(el('small', '', sub));
    row.append(text, icon('check'));
    return row;
  }

  function renderModels() {
    const query = search.value.trim().toLowerCase();
    const active = usesModels();
    const saved = selection();
    const list = $('inference-model-list');
    const previous = list.contains(document.activeElement) ? document.activeElement.dataset.taskModel : undefined;
    const rows = [];
    if (!isChat() && (!query || '按阶段分工 任务分工'.includes(query))) {
      const routed = option('按阶段分工', active && !saved.modelId, () => chooseModel(''), '每个环节均使用任务分工指定的模型');
      routed.dataset.taskModel = '';
      rows.push(routed);
    }
    for (const supplier of state.providers) {
      for (const row of supplier.models) {
        if (query && !`${supplier.name} ${row.model} ${row.details?.label || ''}`.toLowerCase().includes(query)) continue;
        const profile = state.profiles.find(item => item.id === row.id) || row;
        const name = row.details?.label || row.model;
        const item = option(`${name}（${supplier.name}）`, active && row.id === saved.modelId, () => chooseModel(row.id), modelSummary(profile), name);
        item.title = `${supplier.name} · ${row.model}\n${modelSummary(profile)}`;
        item.dataset.taskModel = row.id;
        rows.push(item);
      }
    }
    if (!rows.length) rows.push(el('p', 'inference-menu-note', state.providers.length ? '没有匹配的模型' : '请先添加模型供应商和模型 ID。'));
    list.replaceChildren(...rows);
    if (view === 'model' && !popover.hidden && previous !== undefined)
      (rows.find(row => row.dataset?.taskModel === previous) || search).focus({ preventScroll: true });
  }

  function renderSlider(choices, current) {
    const index = Math.max(0, choices.indexOf(current));
    const ratio = choices.length > 1 ? index / (choices.length - 1) : 0;
    const track = el('div', 'effort-track');
    track.style.setProperty('--effort-ratio', String(ratio));
    const fill = el('span', 'effort-fill');
    const knob = el('span', 'effort-knob');
    const stops = choices.map((value, i) => {
      const stop = button('', 'effort-stop', () => chooseEffort(value));
      stop.dataset.effort = value;
      stop.setAttribute('role', 'radio');
      stop.setAttribute('aria-checked', String(value === current));
      stop.setAttribute('aria-label', effortLabels[value]);
      stop.title = `${effortLabels[value]}：${value === 'default' ? defaultNote(selection().modelId) : descriptions[value]}`;
      stop.tabIndex = value === current ? 0 : -1;
      stop.style.setProperty('--effort-at', String(choices.length > 1 ? i / (choices.length - 1) : 0));
      if (i <= index) stop.dataset.filled = 'true';
      return stop;
    });
    track.append(fill, ...stops, knob);
    track.dataset.single = String(choices.length < 2);
    slider.replaceChildren(track);
  }

  function render() {
    const active = usesModels();
    const saved = selection();
    const profile = state.profiles.find(row => row.id === saved.modelId);
    const name = active ? displayName(profile) || (isChat() ? '选择模型' : '按阶段分工') : '模型';
    const level = active ? effortLabels[saved.effort] : '';
    $('inference-model-label').textContent = name;
    $('inference-effort-label').textContent = level;
    $('inference-effort-label').hidden = !level;
    chip.setAttribute('aria-label', `模型与思考强度：${name}${level ? ` · ${level}` : ''}`);
    chip.title = profile ? `${providerOf(profile.id)?.name || ''} · ${profile.model}\n${modelSummary(profile)}` : isChat() ? '选择对话模型' : '选择本次任务的模型';
    $('effort-view').hidden = view !== 'effort';
    $('model-view').hidden = view !== 'model';
    const choices = active ? available(saved.modelId) : [];
    $('effort-title').textContent = active ? effortLabels[saved.effort] : '思考强度';
    $('effort-model-name').textContent = active ? name : '选择模型';
    const focused = slider.contains(document.activeElement);
    renderSlider(choices.length ? choices : ['default'], active ? saved.effort : 'default');
    slider.hidden = !active;
    if (focused) slider.querySelector('[aria-checked="true"]')?.focus({ preventScroll: true });
    $('effort-note').textContent = !active ? '本地执行不调用模型。选用模型后可调整强度。'
      : choices.length < 2 ? (isChat() ? '可用档位取决于所选模型，此模型只使用默认设置。' : '可用档位取决于每个参与阶段的模型。可在模型与 API 中配置。')
      : saved.effort === 'default' ? defaultNote(saved.modelId) : descriptions[saved.effort];
    renderModels();
  }

  function pick(event) {
    const stops = [...slider.querySelectorAll('.effort-stop')];
    if (stops.length < 2) return;
    const box = slider.querySelector('.effort-track').getBoundingClientRect();
    const ratio = Math.min(1, Math.max(0, (event.clientX - box.left) / box.width));
    chooseEffort(stops[Math.round(ratio * (stops.length - 1))].dataset.effort, false);
  }

  function bind() {
    chip.addEventListener('click', () => (popover.hidden ? open('effort') : close()));
    chip.addEventListener('keydown', event => {
      if (event.key === 'Escape' && !popover.hidden) { event.preventDefault(); event.stopPropagation(); close(); return; }
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return;
      event.preventDefault();
      fromChip = true;
      open('model');
    });
    $('inference-model-link').addEventListener('click', () => { fromChip = false; open('model'); });
    search.addEventListener('input', renderModels);
    $('inference-settings').addEventListener('click', () => { close(false); openSettings('providers'); });
    slider.addEventListener('pointerdown', event => {
      if (event.button !== 0) return;
      dragging = true;
      slider.setPointerCapture(event.pointerId);
      pick(event);
    });
    slider.addEventListener('pointermove', event => { if (dragging) pick(event); });
    slider.addEventListener('pointerup', () => { dragging = false; });
    slider.addEventListener('keydown', event => {
      const stops = [...slider.querySelectorAll('.effort-stop')];
      const index = stops.findIndex(stop => stop.getAttribute('aria-checked') === 'true');
      const next = { ArrowRight: index + 1, ArrowUp: index + 1, ArrowLeft: index - 1, ArrowDown: index - 1, Home: 0, End: stops.length - 1 }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      const target = stops[Math.min(stops.length - 1, Math.max(0, next))];
      if (target) chooseEffort(target.dataset.effort);
    });
    popover.addEventListener('keydown', event => {
      if (event.key === 'Escape') {
        event.preventDefault(); event.stopPropagation();
        if (view === 'model' && search.value) { search.value = ''; renderModels(); search.focus(); }
        else if (view === 'model' && !fromChip) open('effort');
        else close();
      } else if (view === 'model' && (event.key === 'ArrowDown' || event.key === 'ArrowUp')) {
        const items = [...popover.querySelectorAll('.inference-option, .inference-menu-action')];
        const index = items.indexOf(document.activeElement);
        event.preventDefault();
        items[(index + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]?.focus();
      }
    });
    document.addEventListener('pointerdown', event => {
      // The slider re-renders under the pointer, so test the dispatch path instead of the (possibly detached) target.
      const route = event.composedPath();
      if (!popover.hidden && !route.includes(popover) && !route.includes(chip)) close(false);
    });
  }
  return { bind, render, selection, open, close, isOpen: () => !popover.hidden,
    selectedProfile: () => state.profiles.find(row => row.id === selection().modelId) };
}
