(() => {
  const top = document.querySelector('.back-to-top');
  const bottom = document.querySelector('.back-to-bottom');
  if (!top || !bottom) return;

  const save = document.querySelector('.settings-save');
  if (save) {
    const controls = document.createElement('div');
    controls.className = 'scroll-actions';
    controls.append(top, bottom);
    save.append(controls);
  }

  // Keep links and form controls underneath the floating buttons clickable.
  const obscuresControl = button => {
    const {left, top: y, right, bottom: end} = button.getBoundingClientRect();
    const points = [[left+4, y+4], [right-4, y+4], [(left+right)/2, (y+end)/2],
                    [left+4, end-4], [right-4, end-4]];
    return points.some(([x, y]) => document.elementsFromPoint(x, y).some(elem => {
      const control = elem.closest('a[href],button,input,select,textarea,summary,label,[role="button"]');
      const text = elem.closest(
        'td,th,p,li,h1,h2,h3,span,strong,small,code,time,.badge,.endpoint,.stat,' +
        '.preview-list,.preview-coverage-head,.work-action,.health-summary-row,' +
        '.source-slots,.management-pagination,.timeline-row,.timeline-programme,' +
        '.timeline-time,.channel-date-tabs,.public-summary,.search-form'
      );
      return (control && control !== top && control !== bottom)
        || (text && text !== top && text !== bottom);
    }));
  };
  let frame;
  const update = () => {
    frame = null;
    const y = window.scrollY || document.documentElement.scrollTop;
    const remaining = document.documentElement.scrollHeight - window.innerHeight - y;
    top.hidden = y < 280;
    bottom.hidden = remaining < 80;
    if (save) return;
    const rect = document.querySelector('.quick-save')?.getBoundingClientRect();
    const clearance = rect && rect.bottom > 0 ? Math.max(0, innerHeight - Math.max(0, rect.top)) : 0;
    document.body.style.setProperty('--epg-scroll-clearance', Math.ceil(clearance) + 'px');
    for (const button of [top, bottom]) {
      if (!button.hidden) button.hidden = obscuresControl(button);
    }
  };
  const schedule = () => { if (frame == null) frame = requestAnimationFrame(update); };
  document.addEventListener('scroll', schedule, {passive:true, capture:true});
  window.addEventListener('resize', schedule);
  const move = end => window.scrollTo({
    top: end ? document.documentElement.scrollHeight : 0,
    behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
  });
  top.addEventListener('click', () => move(false));
  bottom.addEventListener('click', () => move(true));
  new ResizeObserver(schedule).observe(document.body);
  update();
})();
