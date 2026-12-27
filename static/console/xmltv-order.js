document.addEventListener('DOMContentLoaded', () => {
  const toolbar = document.querySelector('.channel-order-toolbar');
  const form = document.getElementById('changelist-form');
  const body = document.querySelector('#result_list tbody');
  if (!toolbar || !body || !form) return;
  const handles = [...body.querySelectorAll('.xmltv-drag-handle')];
  if (toolbar.dataset.enabled !== 'true') {
    handles.forEach(handle => { handle.disabled = true; });
    return;
  }
  let state = JSON.parse(document.getElementById('xmltv-order-data').textContent);
  const save = toolbar.querySelector('.order-save');
  const reset = toolbar.querySelector('.order-reset');
  const status = toolbar.querySelector('.order-status');
  let dragging = null;
  let saving = false;
  const ids = () => [...body.querySelectorAll('.xmltv-drag-handle')]
    .map(handle => Number(handle.dataset.feedId));
  const dirty = () => JSON.stringify(ids()) !== JSON.stringify(state.ids);
  const priorityChanged = () => handles.some(handle => {
    const input = handle.closest('tr').querySelector('.field-priority input');
    return input && input.value !== input.defaultValue;
  });
  const update = () => {
    const changed = dirty();
    form.dataset.orderDirty = String(changed);
    save.disabled = !changed || saving;
    reset.disabled = !changed || saving;
    status.textContent = changed ? '顺序尚未保存。' : '';
  };
  handles.forEach(handle => {
    handle.addEventListener('pointerdown', event => {
      if (saving || event.button !== 0) return;
      if (priorityChanged()) {
        status.textContent = '优先级字段有修改，请先保存后再拖动。';
        return;
      }
      event.preventDefault();
      dragging = handle.closest('tr');
      dragging.classList.add('channel-dragging');
      handle.setPointerCapture(event.pointerId);
    });
    handle.addEventListener('pointermove', event => {
      if (!dragging) return;
      const target = document.elementFromPoint(event.clientX, event.clientY)
        ?.closest('#result_list tbody tr');
      if (target && target !== dragging && target.parentNode === body) {
        const box = target.getBoundingClientRect();
        body.insertBefore(
          dragging,
          event.clientY < box.top + box.height / 2
            ? target
            : target.nextSibling
        );
        handle.setPointerCapture(event.pointerId);
        update();
      }
      if (event.clientY < 100) window.scrollBy(0, -20);
      if (event.clientY > window.innerHeight - 80) window.scrollBy(0, 20);
    });
    const finish = () => {
      dragging?.classList.remove('channel-dragging');
      dragging = null;
      update();
    };
    handle.addEventListener('pointerup', finish);
    handle.addEventListener('pointercancel', finish);
    handle.addEventListener('keydown', event => {
      if (saving || !['ArrowUp', 'ArrowDown'].includes(event.key)) return;
      if (priorityChanged()) {
        event.preventDefault();
        status.textContent = '优先级字段有修改，请先保存后再拖动。';
        return;
      }
      event.preventDefault();
      const row = handle.closest('tr');
      const next = event.key === 'ArrowUp'
        ? row.previousElementSibling
        : row.nextElementSibling;
      if (next?.querySelector('.xmltv-drag-handle')) {
        body.insertBefore(
          row,
          event.key === 'ArrowUp' ? next : next.nextSibling
        );
        update();
        handle.focus();
      }
    });
  });
  reset.addEventListener('click', () => {
    const rows = new Map(handles.map(handle => [
      Number(handle.dataset.feedId),
      handle.closest('tr'),
    ]));
    state.ids.forEach(id => body.append(rows.get(id)));
    update();
  });
  save.addEventListener('click', async () => {
    saving = true;
    update();
    status.textContent = '正在保存顺序…';
    try {
      const order = ids();
      const token = window.epgCsrfToken
        ? await window.epgCsrfToken()
        : form.querySelector('[name=csrfmiddlewaretoken]').value;
      const response = await fetch(toolbar.dataset.url, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'Accept': 'application/json',
          'X-CSRFToken': token,
        },
        body: JSON.stringify({token: state.token, ids: order}),
      });
      if (response.status === 403 || response.redirected) {
        throw new Error('登录已过期或没有保存权限，请重新登录后刷新。');
      }
      if (!response.headers.get('content-type')?.includes('application/json')) {
        throw new Error('服务器未正常返回，请稍后重试。');
      }
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || '顺序保存失败，请刷新后重试。');
      state = {...state, ids: order, token: data.token};
      handles.forEach(handle => {
        const input = handle.closest('tr').querySelector('.field-priority input');
        const value = data.priorities?.[handle.dataset.feedId];
        if (input && value !== undefined) {
          input.value = value;
          input.defaultValue = value;
        }
      });
      saving = false;
      update();
      status.textContent = 'XMLTV 来源优先级已保存。';
    } catch (error) {
      saving = false;
      update();
      status.textContent = error.message;
    }
  });
  form.addEventListener('submit', event => {
    if (dirty()) {
      event.preventDefault();
      status.textContent = '请先保存顺序或撤销拖动，再保存其他字段。';
      toolbar.scrollIntoView({block: 'nearest'});
    }
  });
  window.addEventListener('beforeunload', event => {
    if (dirty()) {
      event.preventDefault();
      event.returnValue = '';
    }
  });
  update();
});
