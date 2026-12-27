/* One permission-filtered navigation for desktop and mobile. */
document.addEventListener('DOMContentLoaded', () => {
  const nav = document.querySelector('#epg-navigation');
  const trigger = document.querySelector('.epg-menu-toggle');
  if (!nav || !trigger) return;
  const close = nav.querySelector('.epg-navigation-close');
  const backdrop = document.querySelector('.epg-navigation-backdrop');
  const search = nav.querySelector('.epg-navigation-search');
  const compact = window.matchMedia('(max-width: 1023px)');
  const links = [...nav.querySelectorAll('nav a')];
  const inerted = new Map();
  let opened = false;
  const restore = () => {
    inerted.forEach((value, node) => { node.inert = value; });
    inerted.clear();
  };
  const setOpen = (value, focus = true) => {
    opened = compact.matches && value;
    document.documentElement.classList.toggle('epg-navigation-open', opened);
    trigger.setAttribute('aria-expanded', String(opened));
    backdrop.hidden = !opened;
    nav.inert = compact.matches && !opened;
    if (opened) {
      nav.setAttribute('role', 'dialog');
      nav.setAttribute('aria-modal', 'true');
      nav.setAttribute('aria-labelledby', 'epg-navigation-title');
      document.querySelectorAll('#header, #container > nav, #main > .content, #footer').forEach(node => {
        if (!inerted.has(node)) inerted.set(node, node.inert);
        node.inert = true;
      });
      if (focus) close.focus();
    } else {
      nav.removeAttribute('role');
      nav.removeAttribute('aria-modal');
      nav.removeAttribute('aria-labelledby');
      restore();
      if (focus && compact.matches) trigger.focus();
    }
  };
  const filter = () => {
    const query = search.value.trim().toLocaleLowerCase();
    links.forEach(link => { link.hidden = !link.textContent.toLocaleLowerCase().includes(query); });
    nav.querySelectorAll('.epg-navigation-group').forEach(group => {
      group.hidden = ![...group.querySelectorAll('a')].some(link => !link.hidden);
    });
    nav.querySelector('.epg-navigation-empty').hidden = links.some(link => !link.hidden);
  };
  links.forEach(link => {
    const path = new URL(link.href, location.href).pathname;
    if (!link.classList.contains('epg-navigation-home') && location.pathname.startsWith(path)) link.setAttribute('aria-current', 'page');
  });
  const resize = () => {
    trigger.hidden = !compact.matches;
    close.hidden = !compact.matches;
    setOpen(false, false);
  };
  document.body.classList.add('epg-navigation-ready');
  resize();
  compact.addEventListener('change', resize);
  trigger.addEventListener('click', () => setOpen(!opened));
  close.addEventListener('click', () => setOpen(false));
  backdrop.addEventListener('click', () => setOpen(false));
  search.addEventListener('input', filter);
  nav.addEventListener('keydown', event => {
    if (!opened) return;
    if (event.key === 'Escape') { event.preventDefault(); setOpen(false); }
    if (event.key === 'Tab') {
      const focusable = [...nav.querySelectorAll('a[href],button,input')].filter(el => !el.hidden && el.getClientRects().length);
      const first = focusable[0], last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
  document.addEventListener('click', event => {
    document.querySelectorAll('.epg-account[open]').forEach(account => {
      if (!account.contains(event.target)) account.open = false;
    });
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape') document.querySelectorAll('.epg-account[open]').forEach(account => {
      account.open = false; account.querySelector('summary').focus();
    });
  });
  window.addEventListener('pageshow', () => { setOpen(false, false); });
});
