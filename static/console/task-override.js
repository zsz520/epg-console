document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.operation-task-form').forEach(form => {
    const kind = form.querySelector('.task-kind');
    const box = form.querySelector('.epg-override-fields');
    if (!kind || !box) return;
    const date = box.querySelector('input[name="date"]');
    const endDate = box.querySelector('input[name="end_date"]');
    const scope = box.querySelector('select[name="scope"]');
    const preview = box.querySelector('.override-preview');
    const previewUrl = box.dataset.previewUrl;
    const menus = [...box.querySelectorAll('.epg-override-menu')];
    let previewTimer = null;
    let previewController = null;
    const update = () => {
      const active = kind.value === 'epg_override';
      box.hidden = !active;
      date.disabled = !active;
      date.required = active;
      endDate.disabled = !active;
      endDate.min = date.value || '';
      if (endDate.value && date.value && endDate.value < date.value) endDate.value = date.value;
      scope.disabled = !active;
      for (const menu of menus) {
        const enabled = active && scope.value === menu.dataset.overrideMenu;
        menu.hidden = !enabled;
        const boxes = [...menu.querySelectorAll('input[type="checkbox"]')];
        boxes.forEach(input => { input.disabled = !enabled; });
        const count = boxes.filter(input => input.checked).length;
        const label = menu.querySelector('.override-menu-label');
        if (label) {
          label.textContent = {
            categories: '选择分组',
            sources: '选择来源',
            problems: '选择异常类型',
            channels: '选择频道',
          }[menu.dataset.overrideMenu] || '';
        }
        const summary = menu.querySelector('.override-selected-count');
        if (summary) summary.textContent = count ? `已选 ${count} 个` : '';
      }
      schedulePreview();
    };
    const selectedValues = menuName => {
      const menu = box.querySelector(`[data-override-menu="${menuName}"]`);
      return menu ? [...menu.querySelectorAll('input[type="checkbox"]:checked')].map(input => input.value) : [];
    };
    const schedulePreview = () => {
      clearTimeout(previewTimer);
      if (preview) preview.textContent = '';
      if (!preview || !previewUrl || kind.value !== 'epg_override') return;
      previewTimer = setTimeout(async () => {
        if (!date.value) {
          preview.textContent = '请选择开始日期。';
          return;
        }
        const payload = {date: date.value, end_date: endDate.value, scope: scope.value};
        if (scope.value === 'categories') payload.categories = selectedValues('categories');
        if (scope.value === 'sources') payload.override_sources = selectedValues('sources');
        if (scope.value === 'problems') payload.problems = selectedValues('problems');
        if (scope.value === 'channels') payload.channel_ids = selectedValues('channels');
        const selectionKey = scope.value === 'sources' ? 'override_sources' : scope.value;
        if (scope.value !== 'all' && !(payload[selectionKey] || []).length) {
          preview.textContent = '请选择需要重抓的范围。';
          return;
        }
        if (previewController) previewController.abort();
        previewController = new AbortController();
        try {
          const token = window.epgCsrfToken
            ? await window.epgCsrfToken()
            : form.querySelector('[name=csrfmiddlewaretoken]').value;
          const response = await fetch(previewUrl, {
            method: 'POST',
            signal: previewController.signal,
            headers: {
              'Content-Type': 'application/json',
              'Accept': 'application/json',
              'X-CSRFToken': token,
            },
            body: JSON.stringify(payload),
          });
          const data = await response.json();
          if (!response.ok || data.error) {
            preview.textContent = data.error || '无法预览重抓范围。';
            return;
          }
          preview.textContent = data.dates > 1
            ? `预计覆盖重抓 ${data.jobs} 个频道日期（${data.dates} 天，涉及 ${data.channels} 个频道）。`
            : `预计覆盖重抓 ${data.channels} 个频道。`;
        } catch (error) {
          if (error.name !== 'AbortError') preview.textContent = '无法预览重抓范围，请稍后重试。';
        }
      }, 250);
    };
    kind.addEventListener('change', update);
    scope.addEventListener('change', update);
    date.addEventListener('change', update);
    box.querySelectorAll('.override-date-preset').forEach(button => {
      button.addEventListener('click', () => {
        date.value = button.dataset.start || '';
        endDate.value = button.dataset.end || '';
        update();
      });
    });
    box.addEventListener('change', event => {
      if (event.target.matches('input[type="checkbox"]')) update();
    });
    box.querySelectorAll('.override-search').forEach(search => {
      const menu = search.closest('.epg-override-menu');
      const options = [...menu.querySelectorAll('.task-source-option')];
      const empty = menu.querySelector('.task-source-empty');
      search.addEventListener('input', () => {
        const query = search.value.trim().toLocaleLowerCase();
        let count = 0;
        options.forEach(option => {
          option.hidden = !option.textContent.toLocaleLowerCase().includes(query);
          if (!option.hidden) count++;
        });
        if (empty) empty.hidden = count > 0;
      });
      search.addEventListener('keydown', event => {
        if (event.key === 'Enter') event.preventDefault();
      });
    });
    update();
  });
});
