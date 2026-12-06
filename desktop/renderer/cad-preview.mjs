export function createCadPreview($, api = window.desktop) {
  const panel = $('cad-preview');
  const viewport = $('cad-preview-view');
  const video = $('cad-preview-video');
  const image = $('cad-preview-image');
  const emptyWrap = $('cad-preview-empty');
  const status = $('cad-preview-status');
  const toggle = $('cad-preview-toggle');
  const namePill = $('cad-preview-name');
  const dotEl = $('cad-preview-dot');
  const prevBtn = $('cad-preview-prev');
  const nextBtn = $('cad-preview-next');
  const counterEl = $('cad-preview-counter');
  const refreshBtn = $('cad-preview-refresh');

  let jobId = '';
  let visible = false;
  let target = null;
  let windows = [];
  let selectedSourceId = '';
  let pinnedSourceId = '';
  let activeKey = '';
  let stream = null;
  let retryTimer = null;
  let pollTimer = null;
  let snapshotTimer = null;
  let frame = undefined;
  let collapsed = false;
  let generation = 0;
  let scanning = false;

  function paint(state, message = '') {
    if (panel.dataset.state !== state) panel.dataset.state = state;
    if (dotEl) dotEl.dataset.state = state === 'live' || state === 'snapshot' ? 'connected' : state === 'connecting' ? 'running' : '';
    if (status.textContent !== message) status.textContent = message;
    video.hidden = state !== 'live';
    image.hidden = state !== 'snapshot';
    if (emptyWrap) emptyWrap.hidden = state === 'live' || state === 'snapshot';
  }

  function stopTracks(media) {
    media?.getTracks().forEach(track => track.stop());
  }

  function release() {
    clearTimeout(retryTimer);
    retryTimer = null;
    clearTimeout(snapshotTimer);
    snapshotTimer = null;
    if (frame !== undefined) video.cancelVideoFrameCallback(frame);
    frame = undefined;
    stopTracks(stream);
    stream = null;
    video.srcObject = null;
    image.removeAttribute('src');
  }

  function stopPolling() {
    clearInterval(pollTimer);
    pollTimer = null;
  }

  function startPolling() {
    if (pollTimer) return;
    pollTimer = setInterval(() => {
      if (visible && !collapsed) void refreshWindows(false);
    }, 6000);
  }

  function mergedWindows() {
    const list = windows.map(w => ({ ...w }));
    const jobTarget = jobId && target?.id === jobId ? target : null;
    if (jobTarget && jobTarget.hwnd) {
      const targetId = `window:${jobTarget.hwnd}:0`;
      const existing = list.find(w => w.sourceId === targetId);
      if (existing) {
        existing.minimized = !!jobTarget.minimized;
        if (jobTarget.jpeg) existing.jpeg = jobTarget.jpeg;
        if (jobTarget.stage) existing.stage = jobTarget.stage;
      } else {
        list.unshift({
          sourceId: targetId,
          hwnd: jobTarget.hwnd,
          app: jobTarget.name,
          title: jobTarget.name,
          shortTitle: jobTarget.name === 'SolidWorks' ? 'SW' : jobTarget.name,
          minimized: !!jobTarget.minimized,
          jpeg: jobTarget.jpeg || '',
          stage: jobTarget.stage || ''
        });
      }
    }
    return list;
  }

  async function pollMinimizedFrame(current, item) {
    let nextDelay = 4500;
    try {
      const res = await api.invoke('cad-minimized-frame', item.app);
      if (current !== generation) return;
      if (res?.busy) {
        nextDelay = 6000;
        if (panel.dataset.state === 'snapshot') {
          paint('snapshot', `${item.shortTitle || item.app} 正在后台执行 CAD`);
        } else {
          paint('waiting', 'CAD 正在后台执行，完成后恢复预览');
        }
      } else if (res?.jpeg) {
        image.src = `data:image/jpeg;base64,${res.jpeg}`;
        paint('snapshot', `${item.shortTitle || item.app} 后台实时画面`);
      } else if (panel.dataset.state !== 'snapshot') {
        paint('waiting', '等待打开模型或图纸');
      }
    } catch {
      if (current !== generation) return;
      if (panel.dataset.state !== 'snapshot') {
        paint('waiting', '等待打开模型或图纸');
      }
    }
    if (current === generation && visible && !collapsed) {
      snapshotTimer = setTimeout(() => void pollMinimizedFrame(current, item), nextDelay);
    }
  }

  async function connect(current, item) {
    const retry = () => {
      if (current !== generation) return;
      release();
      // If window became minimized, seamlessly fall back to background COM frame polling without touching window state.
      void pollMinimizedFrame(current, item);
      retryTimer = setTimeout(() => {
        if (current === generation) void refreshWindows(true);
      }, 3000);
    };
    try {
      await api.invoke('cad-preview-select', item.sourceId);
      if (current !== generation) return;
      const media = await navigator.mediaDevices.getDisplayMedia({
        audio: false,
        video: { frameRate: { ideal: 10, max: 12 }, width: { ideal: 1280, max: 1280 } }
      });
      if (current !== generation) return stopTracks(media);
      stream = media;
      const [track] = media.getVideoTracks();
      if (!track || track.readyState === 'ended') return retry();
      track.addEventListener('ended', retry, { once: true });
      video.srcObject = media;
      video.hidden = false;
      if (emptyWrap) emptyWrap.hidden = true;
      retryTimer = setTimeout(retry, 3200);
      frame = video.requestVideoFrameCallback(() => {
        frame = undefined;
        clearTimeout(retryTimer);
        if (current === generation && stream === media) paint('live');
      });
      void video.play().catch(() => { if (stream === media) retry(); });
    } catch {
      retry();
    }
  }

  function sync() {
    panel.hidden = !visible;
    viewport.hidden = collapsed;
    toggle.title = collapsed ? '展开实时视图' : '收起实时视图';
    toggle.setAttribute('aria-label', toggle.title);
    toggle.setAttribute('aria-expanded', String(!collapsed));

    if (!visible || collapsed) {
      stopPolling();
      if (activeKey) {
        activeKey = '';
        generation++;
        release();
      }
      return;
    }

    startPolling();
    const list = mergedWindows();
    const multi = list.length > 1;
    if (prevBtn) prevBtn.hidden = !multi;
    if (nextBtn) nextBtn.hidden = !multi;
    if (counterEl) counterEl.hidden = !multi;

    if (!list.length) {
      if (namePill) {
        namePill.textContent = '';
        namePill.hidden = true;
      }
      if (activeKey !== 'empty') {
        activeKey = 'empty';
        generation++;
        release();
        void api.invoke('cad-preview-select', '').catch(() => {});
        paint('waiting', '等待打开模型或图纸');
      }
      return;
    }

    const jobTargetId = jobId && target?.id === jobId && target.hwnd ? `window:${target.hwnd}:0` : '';
    let activeItem = null;
    if (pinnedSourceId) activeItem = list.find(w => w.sourceId === pinnedSourceId) || null;
    if (!activeItem && jobTargetId) activeItem = list.find(w => w.sourceId === jobTargetId) || null;
    if (!activeItem && selectedSourceId) activeItem = list.find(w => w.sourceId === selectedSourceId) || null;
    if (!activeItem) activeItem = list[0];

    selectedSourceId = activeItem.sourceId;
    const idx = list.indexOf(activeItem);
    if (counterEl && multi) counterEl.textContent = `${idx + 1}/${list.length}`;
    if (namePill) {
      namePill.textContent = activeItem.shortTitle || activeItem.app;
      namePill.title = activeItem.title || activeItem.app;
      namePill.hidden = false;
    }

    const nextKey = `${activeItem.sourceId}|${activeItem.minimized ? 'min' : 'vis'}|${activeItem.jpeg ? activeItem.jpeg.slice(0, 24) : ''}`;
    if (nextKey === activeKey) return;
    activeKey = nextKey;
    const current = ++generation;
    release();

    if (activeItem.minimized) {
      if (activeItem.jpeg) {
        image.src = `data:image/jpeg;base64,${activeItem.jpeg}`;
        paint('snapshot', ['后台画面', activeItem.stage].filter(Boolean).join(' · '));
      } else {
        // Strictly preserve minimized taskbar state: quietly poll background COM frames whenever a model/drawing is open.
        paint('waiting', '等待打开模型或图纸');
        void pollMinimizedFrame(current, activeItem);
      }
    } else {
      paint('connecting', `正在连接 ${activeItem.shortTitle || activeItem.app}…`);
      void connect(current, activeItem);
    }
  }

  async function refreshWindows(force = false) {
    if (scanning) return;
    scanning = true;
    try {
      const next = await api.invoke('cad-windows', { force });
      if (Array.isArray(next)) {
        windows = next;
        if (pinnedSourceId && !windows.some(w => w.sourceId === pinnedSourceId)) pinnedSourceId = '';
        sync();
      }
    } catch {
      /* Ignore transient enumeration errors */
    } finally {
      scanning = false;
    }
  }

  function stepWindow(delta) {
    const list = mergedWindows();
    if (list.length < 2) return;
    const currentIdx = Math.max(0, list.findIndex(w => w.sourceId === selectedSourceId));
    const nextItem = list[(currentIdx + delta + list.length) % list.length];
    pinnedSourceId = nextItem.sourceId;
    selectedSourceId = nextItem.sourceId;
    sync();
  }

  toggle.addEventListener('click', () => {
    collapsed = !collapsed;
    sync();
    if (!collapsed && visible) void refreshWindows(false);
  });
  prevBtn?.addEventListener('click', () => stepWindow(-1));
  nextBtn?.addEventListener('click', () => stepWindow(1));
  refreshBtn?.addEventListener('click', () => {
    activeKey = '';
    void refreshWindows(true);
  });
  window.addEventListener('pagehide', () => { stopPolling(); generation++; release(); });

  return {
    update(id, shown) {
      if (id && jobId !== id) {
        collapsed = false;
        pinnedSourceId = '';
      }
      const becameVisible = shown && !visible;
      jobId = id || '';
      visible = !!shown;
      sync();
      if (becameVisible && !collapsed) void refreshWindows(true);
    },
    setTarget(next) {
      target = next;
      sync();
    },
    refresh() {
      if (visible && !collapsed) void refreshWindows(true);
    }
  };
}
