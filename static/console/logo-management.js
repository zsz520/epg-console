document.addEventListener('DOMContentLoaded',()=>{
  const form=document.querySelector('.logo-management-form');
  if(!form)return;
  const all=form.querySelector('.logo-select-all');
  const boxes=[...form.querySelectorAll('[name=selected]')];
  const update=()=>{
    const count=boxes.filter(box=>box.checked).length;
    all.disabled=boxes.length===0;
    all.checked=boxes.length>0 && count===boxes.length;
    all.indeterminate=count>0 && count<boxes.length;
    form.querySelectorAll('[data-logo-selection]').forEach(button=>button.disabled=count===0);
    const status=form.querySelector('.logo-selection-status');
    if(status)status.textContent=`已选 ${count} 个 / 本页 ${boxes.length} 个`;
  };
  all.addEventListener('change',()=>{boxes.forEach(box=>{box.checked=all.checked;});update();});
  boxes.forEach(box=>box.addEventListener('change',update));
  window.addEventListener('pageshow',update);
  update();
  form.addEventListener('submit',event=>{
    const text=event.submitter?.dataset.logoConfirm;
    if(text && !window.confirm(text))event.preventDefault();
  });
  document.querySelectorAll('.logo-mapping-row').forEach(row=>{
    row.addEventListener('submit',event=>{
      if(event.submitter?.value==='mapping_delete' && !window.confirm('删除这个频道名与台标的映射？')){
        event.preventDefault();
      }
    });
  });
  const mappingRows=[...document.querySelectorAll('.logo-mapping-row')];
  const mappingSearch=document.querySelector('#logo-mapping-search');
  const mappingToggle=document.querySelector('#logo-mapping-toggle');
  const mappingStatus=document.querySelector('#logo-mapping-status');
  const mappingEmpty=document.querySelector('#logo-mapping-empty');
  if(mappingSearch && mappingStatus && mappingRows.length){
    const defaultLimit=12;
    let expanded=false;
    const updateMappings=()=>{
      const query=mappingSearch.value.trim().toLowerCase();
      const matched=mappingRows.filter(row=>(row.dataset.search||'').toLowerCase().includes(query));
      const limit=(expanded||query)?matched.length:Math.min(defaultLimit,matched.length);
      mappingRows.forEach(row=>{row.hidden=true;});
      matched.slice(0,limit).forEach(row=>{row.hidden=false;});
      if(mappingEmpty)mappingEmpty.hidden=matched.length>0;
      if(mappingToggle){
        mappingToggle.hidden=!!query || mappingRows.length<=defaultLimit;
        mappingToggle.textContent=expanded?'收起':'全部显示';
      }
      mappingStatus.textContent=`显示 ${Math.min(limit,matched.length)} / ${matched.length}${query?'（搜索）':''} · 共 ${mappingRows.length} 条`;
    };
    mappingSearch.addEventListener('input',()=>{
      if(mappingSearch.value.trim())expanded=false;
      updateMappings();
    });
    mappingToggle?.addEventListener('click',()=>{
      expanded=!expanded;
      updateMappings();
    });
    updateMappings();
  }
});
