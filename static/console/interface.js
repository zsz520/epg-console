document.addEventListener('DOMContentLoaded', () => {
  const confirmDialog = (() => {
    let active = null;
    let dialog = null;
    let title = null;
    let message = null;
    let confirm = null;
    let cancel = null;
    const ensure = () => {
      if (dialog) return;
      dialog = document.createElement('dialog');
      dialog.className = 'epg-confirm-dialog';
      dialog.setAttribute('aria-labelledby', 'epg-confirm-title');
      const form = document.createElement('form');
      form.method = 'dialog';
      const header = document.createElement('header');
      title = document.createElement('h2');
      title.id = 'epg-confirm-title';
      header.append(title);
      const body = document.createElement('div');
      body.className = 'epg-confirm-body';
      message = document.createElement('p');
      body.append(message);
      const footer = document.createElement('footer');
      cancel = document.createElement('button');
      cancel.type = 'button';
      cancel.className = 'secondary';
      cancel.addEventListener('click', () => dialog.close('cancel'));
      confirm = document.createElement('button');
      confirm.type = 'button';
      confirm.addEventListener('click', () => dialog.close('confirm'));
      footer.append(cancel, confirm);
      form.append(header, body, footer);
      dialog.append(form);
      dialog.addEventListener('click', event => {
        if (event.target === dialog) dialog.close('cancel');
      });
      dialog.addEventListener('close', () => {
        const resolve = active;
        active = null;
        if (resolve) resolve(dialog.returnValue === 'confirm');
      });
      document.body.append(dialog);
    };
    return (text, options = {}) => {
      ensure();
      if (dialog.open) return Promise.resolve(false);
      title.textContent = options.title || '请确认';
      message.textContent = String(text || '');
      cancel.textContent = options.cancelText || '取消';
      confirm.textContent = options.confirmText || '确认';
      confirm.className = options.danger ? 'danger' : 'primary';
      dialog.returnValue = 'cancel';
      return new Promise(resolve => {
        active = resolve;
        dialog.showModal();
        (options.danger ? cancel : confirm).focus();
      });
    };
  })();
  window.epgConfirm = confirmDialog;
  document.addEventListener('submit', async event => {
    const form = event.target;
    if (!(form instanceof HTMLFormElement) || form.dataset.epgConfirmBypass === '1') return;
    const submitter = event.submitter;
    const text = submitter?.dataset.confirm || form.dataset.confirm;
    if (!text) return;
    event.preventDefault();
    const accepted = await confirmDialog(text, {
      danger: Boolean(submitter?.classList.contains('danger') || submitter?.hasAttribute('data-confirm-danger')),
      confirmText: submitter?.dataset.confirmLabel || form.dataset.confirmLabel || '确认',
    });
    if (!accepted) return;
    form.dataset.epgConfirmBypass = '1';
    try {
      if (submitter) submitter.click();
      else form.submit();
    } finally {
      delete form.dataset.epgConfirmBypass;
    }
  });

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
