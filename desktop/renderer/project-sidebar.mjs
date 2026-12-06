export function createProjectSidebar({ $, el, icon, button, onAdd, onRemove, onStart, onChat, taskRow, wrap }) {
  const collapsed = new Set();
  const list = $('project-list');
  const dialog = $('project-remove-dialog');
  let menuId = '', removeId = '';
  let view = { projects: [], history: [], current: '' };

  function control(id, action) {
    return [...list.querySelectorAll('[data-project-control]')]
      .find(row => row.dataset.projectControl === `${id}:${action}`);
  }

  function openRemove(project) {
    removeId = project.id;
    $('project-remove-heading').textContent = `移除项目「${project.name}」`;
    $('project-remove-folder').textContent = project.folder;
    dialog.showModal();
  }

  function renderProject(project) {
    const { id, name, folder } = project;
    const group = el('div', 'project-group');
    group.dataset.projectId = id;
    const row = el('div', 'project-row');
    row.toggleAttribute('data-current', view.current === id);
    const toggle = button('', 'nav-link project-toggle', () => {
      if (!collapsed.delete(id)) collapsed.add(id);
      render();
    });
    toggle.append(icon('chevron'), icon('folder'), el('span', '', name));
    toggle.dataset.projectControl = `${id}:toggle`;
    toggle.title = folder;
    toggle.setAttribute('aria-expanded', String(!collapsed.has(id)));
    toggle.setAttribute('aria-controls', `project-tasks-${id}`);
    const actions = button('', 'icon-button project-action', () => {
      menuId = menuId === id ? '' : id;
      render();
      if (menuId) control(id, 'new')?.focus();
    }, 'more');
    actions.dataset.projectControl = `${id}:actions`;
    actions.title = `项目操作：${name}`;
    actions.setAttribute('aria-label', actions.title);
    actions.setAttribute('aria-expanded', String(menuId === id));
    actions.setAttribute('aria-controls', `project-actions-${id}`);
    row.append(toggle, actions);
    const menu = el('div', 'project-menu');
    menu.id = `project-actions-${id}`;
    menu.hidden = menuId !== id;
    const start = button('新建项目任务', 'nav-link', () => {
      menuId = '';
      collapsed.delete(id);
      onStart(id);
    }, 'compose');
    start.dataset.projectControl = `${id}:new`;
    const talk = button('新建项目对话', 'nav-link', () => {
      menuId = '';
      collapsed.delete(id);
      onChat(id);
    }, 'chat');
    talk.dataset.projectControl = `${id}:chat`;
    const remove = button('移除项目', 'nav-link danger', () => openRemove(project), 'close');
    remove.dataset.projectControl = `${id}:remove`;
    menu.append(start, talk, remove);
    const tasks = el('div', 'project-tasks');
    tasks.id = `project-tasks-${id}`;
    tasks.hidden = collapsed.has(id);
    const jobs = view.history.filter(job => job.projectId === id);
    if (jobs.length) tasks.append(...jobs.map(job => taskRow(job, true)));
    else tasks.append(el('p', 'recent-empty', '暂无项目任务'));
    group.append(row, menu, tasks);
    return group;
  }

  function render(next = view) {
    view = next;
    if (!view.projects.some(project => project.id === menuId)) menuId = '';
    const focus = list.contains(document.activeElement) && document.activeElement.dataset.projectControl;
    list.replaceChildren(...(view.projects.length ? view.projects.map(renderProject) : [el('p', 'recent-empty', '还没有项目')]));
    if (focus) {
      const [id, action] = focus.split(':');
      const target = control(id, action);
      if (target && !target.closest('[hidden]')) target.focus({ preventScroll: true });
    }
  }

  function bind() {
    $('add-project').addEventListener('click', wrap(async () => {
      const trigger = $('add-project');
      trigger.disabled = true;
      try {
        const id = await onAdd();
        if (id) { collapsed.delete(id); render(); control(id, 'toggle')?.focus(); }
      } finally { trigger.disabled = false; }
    }));
    const confirm = $('confirm-project-remove');
    const cancel = $('cancel-project-remove');
    confirm.addEventListener('click', wrap(async () => {
      confirm.disabled = cancel.disabled = true;
      try {
        const id = removeId;
        await onRemove(id);
        collapsed.delete(id);
        dialog.close('removed');
      } finally { confirm.disabled = cancel.disabled = false; }
    }));
    dialog.addEventListener('cancel', e => { if (confirm.disabled) e.preventDefault(); });
    dialog.addEventListener('close', () => {
      const id = removeId;
      removeId = '';
      if (dialog.returnValue === 'removed') $('add-project').focus({ preventScroll: true });
      else control(id, 'remove')?.focus({ preventScroll: true });
      dialog.returnValue = '';
    });
    list.addEventListener('keydown', e => {
      if (e.key !== 'Escape' || !menuId) return;
      e.preventDefault();
      const id = menuId;
      menuId = '';
      render();
      control(id, 'actions')?.focus();
    });
  }

  return { render, bind, reveal: id => collapsed.delete(id) };
}
