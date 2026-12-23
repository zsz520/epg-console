document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.public-category-select').forEach(root => {
    if (!window.HTMLDialogElement || !HTMLDialogElement.prototype.showModal) return;
    const trigger = root.querySelector('.public-category-trigger');
    const content = root.querySelector('.public-category-content');
    const picker = content.querySelector('.category-picker');
    const boxes = [...picker.querySelectorAll('input[type=checkbox]')];
    const search = picker.querySelector('.category-search');
    const dialog = document.createElement('dialog');
    dialog.className = 'category-dialog';
    dialog.setAttribute('aria-label', '选择访客可见分组');
    const header = document.createElement('header');
    const title = document.createElement('h2');
    title.textContent = '选择访客可见分组';
    header.append(title);
    const footer = document.createElement('footer');
    let original = [], confirmed = false;
    const update = () => {
      const count = boxes.filter(box => box.checked).length;
      trigger.textContent = count === boxes.length ? '全部分组向访客显示' :
        count ? `向访客显示 ${count} / ${boxes.length} 个分组` : '访客不显示任何分组';
    };
    for (const [text, accept] of [['取消', false], ['确定', true]]) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = accept ? 'primary' : 'secondary';
      button.textContent = text;
      button.addEventListener('click', () => { confirmed = accept; dialog.close(); });
      footer.append(button);
    }
    content.classList.add('choice-menu');
    dialog.append(header, content, footer);
    root.append(dialog);
    trigger.hidden = false;
    trigger.addEventListener('click', () => {
      original = boxes.map(box => box.checked);
      confirmed = false;
      search.value = '';
      search.dispatchEvent(new Event('input'));
      dialog.showModal();
      search.focus();
    });
    dialog.addEventListener('close', () => {
      if (!confirmed) boxes.forEach((box, index) => { box.checked = original[index]; });
      picker.dispatchEvent(new Event('change', {bubbles: true}));
      update();
      trigger.focus();
    });
    picker.addEventListener('change', update);
    // Native form submission includes the selected boxes even while the dialog is closed.
    root.closest('form')?.addEventListener('reset', () => setTimeout(update, 0));
    update();
  });
});
