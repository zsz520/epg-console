document.addEventListener('DOMContentLoaded',()=>{
  const form=document.querySelector('.alias-form');
  if(!form)return;
  const rows=[...form.querySelectorAll('.alias-row')];
  const search=document.querySelector('#alias-search');
  const groupFilter=document.querySelector('#alias-group-filter');
  const regexFilter=document.querySelector('#alias-regex-filter');
  const stateFilter=document.querySelector('#alias-state-filter');
  const reset=document.querySelector('#alias-reset');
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
    const group=groupFilter?.value || '';
    const regexMode=regexFilter?.value || '';
    const stateMode=stateFilter?.value || '';
    let shown=0;
    rows.forEach(row=>{
      const configured=row.dataset.configured==='1';
      const enabled=row.dataset.enabled==='1';
      const hasEpg=row.dataset.hasEpg==='1';
      const groups=(row.dataset.groups || '').split('|');
      const matchesQuery=!query || (row.dataset.search || '').toLowerCase().includes(query);
      const matchesGroup=!group || groups.includes(group);
      const matchesRegex=!regexMode
        || (regexMode==='configured' && configured)
        || (regexMode==='empty' && !configured);
      const matchesState=!stateMode
        || (stateMode==='active' && enabled && hasEpg)
        || (stateMode==='enabled' && enabled)
        || (stateMode==='disabled' && !enabled)
        || (stateMode==='no_epg' && !hasEpg);
      const visible=matchesQuery && matchesGroup && matchesRegex && matchesState;
      row.hidden=!visible;
      if(visible)shown++;
    });
    if(empty)empty.hidden=shown>0;
    if(reset)reset.hidden=!(query || group || regexMode || stateMode);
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
  groupFilter?.addEventListener('change',applyFilter);
  regexFilter?.addEventListener('change',applyFilter);
  stateFilter?.addEventListener('change',applyFilter);
  reset?.addEventListener('click',()=>{
    if(search)search.value='';
    if(groupFilter)groupFilter.value='';
    if(regexFilter)regexFilter.value='';
    if(stateFilter)stateFilter.value='';
    applyFilter();
    search?.focus();
  });
  applyFilter();
  updateDirty();
});
