document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('[data-channel-page-size]').forEach(select=>{
    const original=select.value;
    select.addEventListener('change',()=>{
      const form=document.getElementById('changelist-form');
      if(form?.dataset.orderDirty==='true'){
        select.value=original;
        const status=document.querySelector('.order-status');
        if(status)status.textContent='请先保存顺序或撤销拖动，再切换每页条数。';
        return;
      }
      window.location.assign(select.value);
    });
  });
});
