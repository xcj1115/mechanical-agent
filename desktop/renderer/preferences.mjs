const storage = 'mechanical-agent.preferences.v1';
const options = {
  theme: ['system', 'light', 'dark'], steps: ['standard', 'compact'], panel: ['closed', 'open'],
  module: ['sw_to_cad', 'cad_to_sw'], mode: ['local', 'models']
};

export function readPreferences() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(storage)) || {}; } catch { /* use defaults */ }
  return { ...Object.fromEntries(Object.entries(options).map(([name, values]) =>
    [name, values.includes(saved[name]) ? saved[name] : values[0]])),
  output: typeof saved.output === 'string' ? saved.output : '' };
}

export function bindPreferences({ $, all, api, value, changed, showError }) {
  function render() {
    for (const b of all('[data-theme]')) b.setAttribute('aria-pressed', String(b.dataset.theme === value.theme));
    for (const field of all('[data-pref]')) field.value = value[field.dataset.pref];
    $('pref-output-value').textContent = value.output || '沿用上次使用的目录';
    $('pref-output-reset').hidden = !value.output;
  }
  const systemTheme = matchMedia('(prefers-color-scheme: dark)');
  function paintTheme() {
    document.documentElement.dataset.colorTheme = value.theme === 'system'
      ? (systemTheme.matches ? 'dark' : 'light') : value.theme;
  }
  function applyTheme() {
    paintTheme();
    return api.invoke('theme', value.theme).catch(showError);
  }
  systemTheme.addEventListener('change', paintTheme);
  function save(key, next) {
    value[key] = next;
    try { localStorage.setItem(storage, JSON.stringify(value)); } catch { /* apply for this session */ }
    render();
    if (key === 'theme') void applyTheme();
    changed(key);
  }
  for (const b of all('[data-theme]')) b.addEventListener('click', () => save('theme', b.dataset.theme));
  for (const field of all('[data-pref]')) field.addEventListener('change', () => save(field.dataset.pref, field.value));
  $('pref-output').addEventListener('click', async () => {
    try { const dir = await api.invoke('pick-output'); if (dir) save('output', dir); }
    catch (error) { showError(error); }
  });
  $('pref-output-reset').addEventListener('click', () => { save('output', ''); $('pref-output').focus(); });
  render();
  paintTheme();
  if (value.theme !== 'system') void applyTheme();
}
