document.addEventListener('DOMContentLoaded', () => {
  const key = 'epg-table-density';
  let compact = false;
  try { compact = localStorage.getItem(key) === 'compact'; } catch (_) {}
  const update = () => {
    document.body.classList.toggle('epg-compact', compact);
    document.querySelectorAll('[data-table-density]').forEach(button => {
      button.setAttribute('aria-pressed', String(compact));
      button.textContent = compact ? '标准视图' : '紧凑视图';
    });
  };
  const toolbar = document.querySelector('body.model-channel #toolbar');
  if (toolbar) {
    const button = document.createElement('button');
    button.type = 'button'; button.className = 'secondary table-density';
    button.dataset.tableDensity = '';
    toolbar.append(button);
  }
  update();
  document.querySelectorAll('[data-table-density]').forEach(button => {
    button.addEventListener('click', () => {
      compact = !compact;
      try { localStorage.setItem(key, compact ? 'compact' : 'standard'); } catch (_) {}
      update();
    });
  });
  document.querySelectorAll('[data-copy-address]').forEach(button => {
    let timer;
    button.addEventListener('click', async () => {
      const text = button.dataset.copyAddress;
      try {
        await navigator.clipboard.writeText(text);
        clearTimeout(timer);
        button.setAttribute('aria-label', '地址已复制');
        button.classList.add('copied');
        timer = setTimeout(() => { button.classList.remove('copied'); button.setAttribute('aria-label', '复制订阅地址'); }, 2000);
      } catch (_) {
        // Clipboard APIs require HTTPS or localhost. Keep HTTP deployments usable.
        const dialog = document.createElement('dialog'); dialog.className = 'copy-address-dialog';
        const title = document.createElement('h2'); title.textContent = '复制订阅地址';
        const help = document.createElement('p'); help.textContent = '浏览器未允许自动复制，请选择下面的地址并复制。';
        const input = document.createElement('input'); input.value = text; input.readOnly = true;
        input.setAttribute('aria-label', '订阅地址');
        const close = document.createElement('button'); close.type = 'button'; close.textContent = '关闭';
        close.addEventListener('click', () => dialog.close());
        dialog.addEventListener('close', () => dialog.remove(), {once:true});
        dialog.append(title, help, input, close); document.body.append(dialog);
        dialog.showModal(); input.focus(); input.select();
      }
    });
  });
});
