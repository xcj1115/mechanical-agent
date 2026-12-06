import { effortLabels } from './inference-picker.mjs';

// Levels each wire protocol can express; mirrors REASONING_LEVELS in connections.py.
const PROTOCOL_LEVELS = {
  none: [], compatible: ['low', 'medium', 'high'], compatible_xhigh: ['low', 'medium', 'high', 'xhigh'],
  openai: ['off', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max'], deepseek: ['off', 'low', 'high', 'max'],
  openrouter: ['off', 'minimal', 'low', 'medium', 'high', 'xhigh'], qwen: ['off', 'low', 'medium', 'high'],
  thinking_toggle: ['off', 'on'], anthropic: ['off', 'low', 'medium', 'high', 'max']
};
let serial = 0;

export function createModelDetail({ el, button, row, protocol, meta = {}, detected, discovered }) {
  const id = `model-detail-${++serial}`;
  const panel = el('div', 'model-detail');
  panel.id = id;
  panel.hidden = true;
  const toggle = button('详情', 'button ghost compact model-detail-toggle', () => {
    panel.hidden = !panel.hidden;
    toggle.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) fill();
  });
  toggle.setAttribute('aria-expanded', 'false');
  toggle.setAttribute('aria-controls', id);
  toggle.title = '显示名称、上下文、图片支持和思考档位';

  const field = (label, input) => { const box = el('label', '', label); box.append(input); return box; };
  const name = el('input'); name.type = 'text'; name.maxLength = 80; name.placeholder = '与模型 ID 相同';
  const context = el('input'); context.type = 'number'; context.min = '1'; context.step = '1'; context.placeholder = '参考值';
  const output = el('input'); output.type = 'number'; output.min = '1'; output.step = '1'; output.placeholder = '参考值';
  const vision = el('select');
  vision.replaceChildren(new Option('按参考值', ''), new Option('支持', 'yes'), new Option('不支持', 'no'));
  const preferred = el('select');
  const levels = el('div', 'model-levels');
  const note = el('p', 'model-detail-note');
  name.value = meta.label || '';
  if (meta.context) context.value = String(Math.round(meta.context / 1000));
  if (meta.maxOutput) output.value = String(Math.round(meta.maxOutput / 1000));
  vision.value = meta.vision === true ? 'yes' : meta.vision === false ? 'no' : '';
  let chosen = Array.isArray(meta.levels) && meta.levels.length ? new Set(meta.levels) : null;
  let defaultEffort = meta.defaultEffort || 'default';
  panel.append(field('显示名称', name), field('上下文窗口（K token）', context), field('最大输出（K token）', output),
    field('图片输入', vision), field('默认思考强度', preferred), levels, note);

  function allowed() {
    if (protocol.value === 'auto') return detected?.levels || [];
    return PROTOCOL_LEVELS[protocol.value] || [];
  }

  function fill() {
    const list = allowed();
    const active = list.filter(level => !chosen || chosen.has(level));
    levels.replaceChildren(el('span', '', '可用档位'), ...list.map(level => {
      const box = el('input');
      box.type = 'checkbox';
      box.checked = !chosen || chosen.has(level);
      box.addEventListener('change', () => {
        const next = new Set([...levels.querySelectorAll('input')].filter(item => item.checked).map(item => item.dataset.level));
        chosen = next.size === list.length ? null : next;
        fill();
      });
      box.dataset.level = level;
      const label = el('label');
      label.append(box, document.createTextNode(effortLabels[level]));
      return label;
    }));
    levels.hidden = !list.length;
    preferred.replaceChildren(new Option('不指定（由接口决定）', 'default'), ...active.map(level => new Option(effortLabels[level], level)));
    preferred.value = active.includes(defaultEffort) ? defaultEffort : 'default';
    const hint = discovered?.();
    note.textContent = protocol.value === 'auto'
      ? (detected ? `自动识别：${list.length ? list.map(level => effortLabels[level]).join(' / ') : '不发送思考强度'}。需要别的档位时，在左侧选择具体协议。`
        : '保存后按 API 地址和模型 ID 自动识别思考档位。')
      : list.length ? '取消勾选接口不支持的档位，输入框只显示勾选的档位。' : '此协议不发送思考强度。';
    if (hint?.context && !context.value) note.textContent += ` 接口目录报告上下文 ${Math.round(hint.context / 1000)}K。`;
  }

  preferred.addEventListener('change', () => { defaultEffort = preferred.value; });
  protocol.addEventListener('change', () => { chosen = null; defaultEffort = 'default'; fill(); });
  fill();

  const tokens = input => {
    const value = Number(input.value);
    return input.value.trim() && Number.isFinite(value) && value > 0 ? Math.round(value * 1000) : undefined;
  };
  const detail = {
    value() {
      const hint = discovered?.() || {};
      const list = allowed();
      const result = { label: name.value.trim() || undefined, context: tokens(context) ?? hint.context,
        maxOutput: tokens(output) ?? hint.maxOutput,
        vision: vision.value === 'yes' ? true : vision.value === 'no' ? false : hint.vision,
        levels: chosen && list.length ? list.filter(level => chosen.has(level)) : undefined,
        defaultEffort: list.length && defaultEffort !== 'default' ? defaultEffort : undefined };
      return Object.fromEntries(Object.entries(result).filter(([, v]) => v !== undefined));
    }
  };
  row.modelDetail = detail;
  return { toggle, panel, ...detail };
}
