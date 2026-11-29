document.addEventListener('DOMContentLoaded',()=>{
  const form=document.querySelector('.logo-management-form');
  if(!form)return;
  const all=form.querySelector('.logo-select-all');
  const boxes=[...form.querySelectorAll('[name=selected]')];
  all.addEventListener('change',()=>boxes.forEach(box=>{box.checked=all.checked;}));
  boxes.forEach(box=>box.addEventListener('change',()=>{
    all.checked=boxes.length>0 && boxes.every(item=>item.checked);
    all.indeterminate=boxes.some(item=>item.checked) && !all.checked;
  }));
  form.addEventListener('submit',event=>{
    const text=event.submitter?.dataset.logoConfirm;
    if(text && !window.confirm(text))event.preventDefault();
  });
});
