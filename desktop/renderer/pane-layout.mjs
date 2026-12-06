const storageKey = 'mechanical-agent.pane-widths';
// Keep this in sync with the activity bar's width in CSS.
const activityWidth = 43;
const workspaceMin = 316;
const limits = { sidebar: { min: 164, max: 344, sign: 1 }, rail: { min: 286, max: Infinity, sign: -1 } };
const clamp = (value, min, max) => Math.max(min, Math.min(max, Math.round(value)));

function readWidths() {
  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    return Object.fromEntries(Object.entries(limits).map(([key, { min, max }]) => {
      const value = saved?.[key];
      return [key, Number.isFinite(value) && value >= min && value <= max ? Math.round(value) : null];
    }));
  } catch { return { sidebar: null, rail: null }; }
}

export function createPaneLayout(shell, dividers, onResize) {
  const preferred = readWidths();
  const geometry = {};
  let visibility;
  let previousWidth;
  let drag;

  function saveWidths() {
    try { localStorage.setItem(storageKey, JSON.stringify(preferred)); }
    catch { /* The current layout still works when browser storage is unavailable. */ }
  }

  function finishDrag(commit) {
    const { key, divider, pointer, original } = drag;
    drag = null;
    delete shell.dataset.resizePane;
    if (commit && preferred[key] !== original) saveWidths();
    if (!commit) preferred[key] = original;
    if (divider.hasPointerCapture(pointer)) divider.releasePointerCapture(pointer);
  }

  function layout() {
    const { sidebarOpen, railOpen, railExpanded } = visibility;
    const viewport = shell.clientWidth;
    const available = viewport - activityWidth;
    const overlay = railOpen && available < workspaceMin + limits.rail.min + (sidebarOpen ? limits.sidebar.min : 0);
    const docked = railOpen && !overlay;
    const visible = { sidebar: sidebarOpen && !overlay, rail: docked && !railExpanded };
    if (drag && (previousWidth !== viewport || !visible[drag.key])) finishDrag(false);
    previousWidth = viewport;

    const sidebarMax = Math.min(limits.sidebar.max, available - workspaceMin - (docked ? limits.rail.min : 0));
    const sidebar = sidebarOpen ? clamp(preferred.sidebar ?? 254, limits.sidebar.min, sidebarMax) : 0;
    const railMax = overlay ? viewport - 32 : available - workspaceMin - sidebar;
    const railDefault = overlay ? 420 : clamp(viewport * .33, 336, 610);
    const rail = railOpen ? clamp(preferred.rail ?? railDefault, limits.rail.min, railMax) : 0;
    geometry.sidebar = { width: sidebar, max: sidebarMax };
    geometry.rail = { width: rail, max: railMax };
    shell.style.setProperty('--sidebar-w', `${sidebar}px`);
    shell.style.setProperty('--panel-w', `${rail}px`);

    for (const [key, divider] of Object.entries(dividers)) {
      divider.hidden = !visible[key];
      if (divider.hidden) continue;
      const { width, max } = geometry[key];
      divider.setAttribute('aria-valuemin', limits[key].min);
      divider.setAttribute('aria-valuemax', max);
      divider.setAttribute('aria-valuenow', width);
      divider.setAttribute('aria-valuetext', `${width} 像素`);
    }
    return overlay;
  }

  function reset(key) {
    preferred[key] = null;
    saveWidths();
    layout();
  }

  for (const [key, divider] of Object.entries(dividers)) {
    const { min, sign } = limits[key];
    divider.addEventListener('pointerdown', e => {
      if (!e.isPrimary || e.button !== 0 || drag) return;
      e.preventDefault();
      divider.focus({ preventScroll: true });
      divider.setPointerCapture(e.pointerId);
      drag = { key, divider, pointer: e.pointerId, startX: e.clientX, startWidth: geometry[key].width, original: preferred[key] };
      shell.dataset.resizePane = key;
    });
    divider.addEventListener('pointermove', e => {
      if (drag?.pointer !== e.pointerId || drag.divider !== divider) return;
      const next = clamp(drag.startWidth + (e.clientX - drag.startX) * sign, min, geometry[key].max);
      if (next !== geometry[key].width) {
        preferred[key] = next === drag.startWidth ? drag.original : next;
        layout();
      }
    });
    divider.addEventListener('pointerup', e => { if (drag?.pointer === e.pointerId && drag.divider === divider) finishDrag(true); });
    for (const event of ['lostpointercapture', 'pointercancel']) divider.addEventListener(event, e => {
      if (drag?.pointer === e.pointerId && drag.divider === divider) { finishDrag(false); layout(); }
    });
    divider.addEventListener('dblclick', () => { if (!drag) reset(key); });
    divider.addEventListener('keydown', e => {
      if (e.altKey || e.ctrlKey || e.metaKey) return;
      if (drag) {
        if (e.key === 'Escape') { e.stopPropagation(); finishDrag(false); layout(); }
        return;
      }
      const { width, max } = geometry[key];
      const step = e.shiftKey ? 48 : 16;
      let next;
      switch (e.key) {
        case 'ArrowLeft': next = width - step * sign; break;
        case 'ArrowRight': next = width + step * sign; break;
        case 'Home': next = min; break;
        case 'End': next = max; break;
        case 'Enter': e.preventDefault(); reset(key); return;
        default: return;
      }
      e.preventDefault();
      next = clamp(next, min, max);
      if (next === width) return;
      preferred[key] = next;
      saveWidths();
      layout();
    });
  }

  new ResizeObserver(() => { if (previousWidth !== shell.clientWidth) onResize(); }).observe(shell);
  return {
    update({ sidebarOpen, railOpen, railExpanded }) {
      visibility = { sidebarOpen, railOpen, railExpanded };
      return layout();
    }
  };
}
