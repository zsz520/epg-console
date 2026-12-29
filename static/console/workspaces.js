document.querySelectorAll('form.workspace-actions').forEach(form => {
  const all = form.querySelector('[data-check-all]');
  if (!all) return;
  const boxes = [...form.querySelectorAll('input[type=checkbox][name]:enabled')]
    .filter(box => !box.hasAttribute('data-bulk-option'));
  const count = form.querySelector('[data-selection-count]');
  const buttons = [...form.querySelectorAll('[data-selection-submit]')];
  const channels = boxes[0]?.name === 'channel_ids';
  const files = boxes[0]?.name === 'paths';
  function update() {
    const selected = boxes.filter(box => box.checked);
    all.disabled = !boxes.length;
    all.checked = !!boxes.length && selected.length === boxes.length;
    all.indeterminate = !!selected.length && !all.checked;
    buttons.forEach(button => { button.disabled = !selected.length; });
    if (count) {
      const size = new Set(selected.map(box => box.value)).size;
      count.textContent = '已选 ' + size + (channels ? ' 个频道' : files ? ' 个文件' : ' 条变更');
    }
  }
  form.addEventListener('change', event => {
    if (event.target === all) {
      boxes.forEach(box => { box.checked = all.checked; });
    } else if (channels && boxes.includes(event.target)) {
      // A channel can have multiple issues on the current page.
      boxes.filter(box => box.value === event.target.value)
        .forEach(box => { box.checked = event.target.checked; });
    }
    update();
  });
  window.addEventListener('pageshow', update);
  update();
});
