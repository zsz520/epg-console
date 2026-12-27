document.addEventListener('DOMContentLoaded',()=>{
  const form=document.querySelector('.alias-form');
  if(!form)return;
  const rows=[...form.querySelectorAll('.alias-row')];
  const saveButtons=[...form.querySelectorAll('[data-alias-save]')];
  const inputFor=row=>row.querySelector('.alias-pattern input');
  let dirtyCount=0;
  const updateDirty=()=>{
    dirtyCount=0;
    rows.forEach(row=>{
      const input=inputFor(row);
      if(!input)return;
      const dirty=input.value.trim()!==(row.dataset.original || '').trim();
      row.classList.toggle('is-dirty',dirty);
      if(dirty)dirtyCount++;
    });
    saveButtons.forEach(button=>{
      button.disabled=dirtyCount===0;
      button.textContent=dirtyCount?`保存当前页修改（${dirtyCount}）`:'保存当前页修改';
    });
  };
  rows.forEach(row=>{
    const input=inputFor(row);
    if(input)input.addEventListener('input',updateDirty);
  });
  form.addEventListener('submit',()=>{dirtyCount=0;});
  window.addEventListener('beforeunload',event=>{
    if(dirtyCount===0)return;
    event.preventDefault();
    event.returnValue='';
  });
  updateDirty();
});
