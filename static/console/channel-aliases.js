document.addEventListener('DOMContentLoaded',()=>{
  const form=document.querySelector('.alias-form');
  if(!form)return;
  const rows=[...form.querySelectorAll('.alias-row')];
  const search=document.querySelector('#alias-search');
  const filter=document.querySelector('#alias-filter');
  const status=document.querySelector('#alias-status');
  const empty=document.querySelector('#alias-empty');
  const saveButtons=[...form.querySelectorAll('[data-alias-save]')];
  const inputFor=row=>row.querySelector('.alias-pattern input');
  const updateDirty=()=>{
    let count=0;
    rows.forEach(row=>{
      const input=inputFor(row);
      if(!input)return;
      const dirty=input.value.trim()!==(row.dataset.original || '').trim();
      row.classList.toggle('is-dirty',dirty);
      if(dirty)count++;
    });
    saveButtons.forEach(button=>{
      button.disabled=count===0;
      button.textContent=count?`保存全部修改（${count}）`:'保存全部修改';
    });
  };
  const applyFilter=()=>{
    const query=(search?.value || '').trim().toLowerCase();
    const mode=filter?.value || 'all';
    let shown=0;
    rows.forEach(row=>{
      const configured=row.dataset.configured==='1';
      const active=row.dataset.active==='1';
      const matchesQuery=!query || (row.dataset.search || '').toLowerCase().includes(query);
      const matchesMode=mode==='all'
        || (mode==='configured' && configured)
        || (mode==='empty' && !configured)
        || (mode==='active' && active);
      const visible=matchesQuery && matchesMode;
      row.hidden=!visible;
      if(visible)shown++;
    });
    if(empty)empty.hidden=shown>0;
    if(status)status.textContent=`显示 ${shown} / ${rows.length} 个频道`;
  };
  rows.forEach(row=>{
    const input=inputFor(row);
    if(!input)return;
    input.addEventListener('input',()=>{
      row.dataset.search=`${row.dataset.searchBase || ''} ${input.value}`.toLowerCase();
      updateDirty();
    });
    input.addEventListener('change',()=>{
      row.dataset.configured=input.value.trim()?'1':'0';
      updateDirty();
    });
  });
  search?.addEventListener('input',applyFilter);
  filter?.addEventListener('change',applyFilter);
  applyFilter();
  updateDirty();
});
