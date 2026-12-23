/* The textarea remains the form value and the complete no-JavaScript editor. */
document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('[data-category-order]').forEach(widget => {
    const input = widget.querySelector('textarea');
    const list = widget.querySelector('.category-order-list');
    const editor = widget.querySelector('details');
    const status = widget.querySelector('[role=status]');
    const defaults = JSON.parse(widget.querySelector('script[type="application/json"]').textContent);
    const enteredNames = () => input.value.split(/\r\n?|\n/).map(value => value.trim()).filter(Boolean);
    const isValid = entered => entered.length <= 200 && new Set(entered).size === entered.length
      && entered.every(name => [...name].length <= 50 && !/[|\u0000-\u001f]/.test(name));
    let names = [...list.children].map(row => row.dataset.name);
    let dragged = null;
    let valid = isValid(enteredNames());

    const button = (label, direction, index) => {
      const control = document.createElement('button');
      control.type = 'button';
      control.className = 'secondary';
      control.textContent = label;
      control.dataset.direction = direction;
      control.setAttribute('aria-label', `${label}${names[index]}`);
      control.disabled = !valid || (direction < 0 ? index === 0 : index === names.length - 1);
      control.addEventListener('click', () => {
        const name = names[index];
        const target = index + direction;
        [names[index], names[target]] = [names[target], names[index]];
        commit(name);
        const row = list.children[target];
        const next = row.querySelector(`button[data-direction="${direction}"]:not(:disabled)`);
        (next || row).focus({preventScroll: true});
        row.scrollIntoView({block: 'nearest'});
      });
      return control;
    };

    const render = () => {
      list.replaceChildren(...names.map((name, index) => {
        const row = document.createElement('li');
        row.tabIndex = -1;
        row.draggable = valid;
        row.dataset.name = name;
        const handle = document.createElement('span');
        handle.className = 'category-order-handle';
        handle.textContent = '⋮⋮';
        handle.setAttribute('aria-hidden', 'true');
        const number = document.createElement('span');
        number.className = 'category-order-number';
        number.textContent = index + 1;
        const label = document.createElement('span');
        label.className = 'category-order-name';
        label.textContent = name;
        row.append(handle, number, label, button('上移', -1, index), button('下移', 1, index));
        row.addEventListener('dragstart', event => {
          if (!valid) { event.preventDefault(); return; }
          dragged = name;
          event.dataTransfer.effectAllowed = 'move';
          event.dataTransfer.setData('text/plain', name);
          row.classList.add('is-dragging');
        });
        row.addEventListener('dragover', event => {
          if (dragged !== null && dragged !== name) {
            event.preventDefault();
            event.dataTransfer.dropEffect = 'move';
          }
        });
        row.addEventListener('drop', event => {
          event.preventDefault();
          if (dragged === null || dragged === name) return;
          const moving = dragged;
          const box = row.getBoundingClientRect();
          const after = event.clientY > box.top + box.height / 2;
          names.splice(names.indexOf(moving), 1);
          names.splice(names.indexOf(name) + Number(after), 0, moving);
          dragged = null;
          commit(moving);
        });
        row.addEventListener('dragend', () => { dragged = null; row.classList.remove('is-dragging'); });
        return row;
      }));
    };

    const commit = name => {
      input.value = names.join('\n');
      render();
      status.textContent = `已将${name}移到第 ${names.indexOf(name) + 1} 位，保存后生效。`;
      input.dispatchEvent(new Event('change', {bubbles: true}));
    };

    input.addEventListener('input', () => {
      const entered = enteredNames();
      valid = isValid(entered);
      if (!valid) {
        status.textContent = '请先修正按行输入中的重复、过长或无效分组，再调整顺序。';
      } else {
        names = [...entered, ...defaults.filter(name => !entered.includes(name))];
        status.textContent = '按行顺序已更新，保存后生效。';
      }
      render();
    });
    widget.querySelector('[data-order-reset]').addEventListener('click', () => {
      valid = true;
      names = [...defaults];
      input.value = '';
      render();
      status.textContent = '已恢复默认顺序，保存后生效。';
      input.dispatchEvent(new Event('change', {bubbles: true}));
    });
    render();
    list.hidden = false;
    widget.querySelector('.category-order-controls').hidden = false;
    editor.open = !valid;
  });
});
