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
});
