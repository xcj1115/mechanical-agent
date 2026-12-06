// "/" commands in the chat composer, similar to Codex and Claude Code.
export function createSlashCommands({ $, el, icon, input, commands, onError }) {
  const menu = $('slash-menu');
  let matches = [], active = 0;

  const usable = () => commands.filter(command => !command.available || command.available());

  function hide() {
    menu.hidden = true;
    matches = [];
    input.removeAttribute('aria-activedescendant');
  }

  function paint() {
    menu.replaceChildren(...matches.map((command, index) => {
      const row = el('div', 'slash-item');
      row.id = `slash-${command.name}`;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(index === active));
      row.append(icon(command.icon), el('strong', '', `/${command.name}`), el('span', '', command.label));
      row.addEventListener('pointerdown', event => { event.preventDefault(); choose(command); });
      return row;
    }));
    menu.hidden = !matches.length;
    if (matches.length) input.setAttribute('aria-activedescendant', `slash-${matches[active].name}`);
  }

  function update() {
    const value = input.value;
    const query = value.match(/^\/([\w-]*)$/)?.[1];
    if (query === undefined || input.readOnly) { hide(); return; }
    matches = usable().filter(command => command.name.startsWith(query.toLowerCase()) || command.label.includes(query));
    active = Math.min(active, Math.max(0, matches.length - 1));
    paint();
  }

  async function choose(command) {
    hide();
    input.value = '';
    try { await command.run(); } catch (error) { onError(error); }
  }

  function handleKey(event) {
    if (menu.hidden || event.isComposing) return false;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      active = (active + (event.key === 'ArrowDown' ? 1 : -1) + matches.length) % matches.length;
      paint();
      return true;
    }
    if (event.key === 'Enter' || event.key === 'Tab') {
      event.preventDefault();
      void choose(matches[active]);
      return true;
    }
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); hide(); return true; }
    return false;
  }

  async function run(text) {
    const name = text.match(/^\/([\w-]+)\s*$/)?.[1]?.toLowerCase();
    const command = name && usable().find(row => row.name === name);
    if (!command) return false;
    await choose(command);
    return true;
  }

  input.addEventListener('blur', () => setTimeout(hide, 120));
  return { update, handleKey, run, hide };
}
