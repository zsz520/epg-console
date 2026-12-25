document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.operation-task-form').forEach(form => {
    const kind = form.querySelector('.task-kind');
    const box = form.querySelector('.epg-override-fields');
    if (!kind || !box) return;
    const date = box.querySelector('input[name="date"]');
    const scope = box.querySelector('select[name="scope"]');
    const menus = [...box.querySelectorAll('.epg-override-menu')];
    const update = () => {
      const active = kind.value === 'epg_override';
      box.hidden = !active;
      date.disabled = !active;
      date.required = active;
      scope.disabled = !active;
      for (const menu of menus) {
        const enabled = active && scope.value === menu.dataset.overrideMenu;
        menu.hidden = !enabled;
        const boxes = [...menu.querySelectorAll('input[type="checkbox"]')];
        boxes.forEach(input => { input.disabled = !enabled; });
        const count = boxes.filter(input => input.checked).length;
        const label = menu.querySelector('.override-menu-label');
        if (label) label.textContent = menu.dataset.overrideMenu === 'categories' ? '选择分组' : '选择频道';
        const summary = menu.querySelector('.override-selected-count');
        if (summary) summary.textContent = count ? `已选 ${count} 个` : '';
      }
    };
    kind.addEventListener('change', update);
    scope.addEventListener('change', update);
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
