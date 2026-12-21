/* Apply appearance before painting. Public/admin/quick-edit pages share preferences. */
(() => {
  const root = document.documentElement;
  const modeKey = 'epg-theme', paletteKey = 'epg-palette';
  const modes = ['auto', 'light', 'dark'];
  const palettes = {blue:'雾蓝', green:'青竹', purple:'暮紫', amber:'琥珀', slate:'石墨', rose:'蔷薇'};
  const validMode = value => modes.includes(value);
  const validPalette = value => Object.hasOwn(palettes, value);
  const system = window.matchMedia('(prefers-color-scheme: dark)');
  const read = (key, valid, attribute, fallback, legacy) => {
    try {
      const saved = localStorage.getItem(key) || (legacy && localStorage.getItem(legacy));
      if (valid(saved)) return saved;
    } catch (_) {}
    try {
      if (window.parent !== window) {
        const parentValue = window.parent.document.documentElement.dataset[attribute];
        if (valid(parentValue)) return parentValue;
      }
    } catch (_) {}
    return fallback;
  };
  let mode = read(modeKey, validMode, 'themeMode', 'auto', 'theme');
  let palette = read(paletteKey, validPalette, 'palette', 'blue');
  const paint = () => {
    const dark = mode === 'dark' || (mode === 'auto' && system.matches);
    root.dataset.theme = dark ? 'dark' : 'light';
    root.dataset.themeMode = mode;
    root.dataset.palette = palette;
    document.querySelectorAll('[data-theme-toggle]').forEach(button => {
      const label = dark ? '切换到浅色模式' : '切换到深色模式';
      button.setAttribute('aria-label', label);
      button.setAttribute('aria-pressed', String(dark));
      button.title = label + (mode === 'auto' ? '（当前跟随系统）' : '');
    });
    document.querySelectorAll('[data-theme-auto]').forEach(button => {
      button.setAttribute('aria-pressed', String(mode === 'auto'));
    });
    document.querySelectorAll('[data-theme-set]').forEach(button => {
      button.setAttribute('aria-pressed', String(mode === button.dataset.themeSet));
    });
    document.querySelectorAll('[data-palette-choice]').forEach(button => {
      button.setAttribute('aria-pressed', String(palette === button.dataset.paletteChoice));
    });
    document.querySelectorAll('[data-palette-label]').forEach(label => { label.textContent = palettes[palette]; });
    document.querySelectorAll('.epg-appearance > summary').forEach(summary => {
      summary.setAttribute('aria-label', '主题配色：' + palettes[palette] + '，打开外观设置');
    });
    for (let index = 0; index < window.frames.length; index++) {
      try { window.frames[index].postMessage({type:'epg-theme', mode, palette}, window.location.origin); } catch (_) {}
    }
  };
  const save = (key, value) => { try { localStorage.setItem(key, value); } catch (_) {} };
  const setMode = value => {
    if (!validMode(value)) return;
    mode = value; save(modeKey, mode); paint();
  };
  const setPalette = value => {
    if (!validPalette(value)) return;
    palette = value; save(paletteKey, palette); paint();
  };
  paint();
  document.addEventListener('DOMContentLoaded', paint);
  document.addEventListener('click', event => {
    const toggle = event.target.closest('[data-theme-toggle]');
    const modeButton = event.target.closest('[data-theme-set]');
    const paletteButton = event.target.closest('[data-palette-choice]');
    if (toggle) setMode(root.dataset.theme === 'dark' ? 'light' : 'dark');
    else if (modeButton) setMode(modeButton.dataset.themeSet);
    else if (event.target.closest('[data-theme-auto]')) setMode('auto');
    else if (paletteButton) setPalette(paletteButton.dataset.paletteChoice);
    document.querySelectorAll('.epg-appearance[open]').forEach(menu => {
      if (!menu.contains(event.target)) menu.open = false;
    });
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape') return;
    document.querySelectorAll('.epg-appearance[open]').forEach(menu => {
      menu.open = false; menu.querySelector('summary').focus();
    });
  });
  const positionMenus = () => document.querySelectorAll('.epg-appearance[open]').forEach(menu => {
    const top = menu.querySelector('summary').getBoundingClientRect().bottom + 10;
    menu.style.setProperty('--appearance-top', Math.round(top) + 'px');
  });
  document.addEventListener('toggle', event => {
    if (event.target.matches('.epg-appearance') && event.target.open) positionMenus();
  }, true);
  window.addEventListener('resize', positionMenus);
  window.addEventListener('scroll', () => {
    document.querySelectorAll('.epg-appearance[open]').forEach(menu => { menu.open = false; });
  }, {passive:true});
  system.addEventListener('change', () => { if (mode === 'auto') paint(); });
  window.addEventListener('storage', event => {
    if (![modeKey, paletteKey, null].includes(event.key)) return;
    mode = read(modeKey, validMode, 'themeMode', 'auto', 'theme');
    palette = read(paletteKey, validPalette, 'palette', 'blue');
    paint();
  });
  window.addEventListener('message', event => {
    if (window.parent === window || event.source !== window.parent || event.origin !== window.location.origin || event.data?.type !== 'epg-theme') return;
    if (validMode(event.data.mode)) mode = event.data.mode;
    if (validPalette(event.data.palette)) palette = event.data.palette;
    paint();
  });
})();
