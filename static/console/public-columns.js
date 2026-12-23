document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('[data-column-editor]').forEach(root=>{
    const list=root.querySelector('ol'),text=root.querySelector('textarea'),details=root.querySelector('details');
    const sync=()=>{text.value=[...list.children].filter(row=>row.querySelector('input').checked).map(row=>row.dataset.column).join('\n');};
    list.hidden=false;details.open=false;
    list.addEventListener('change',sync);
    list.addEventListener('click',event=>{const button=event.target.closest('[data-move]');if(!button)return;const row=button.closest('li'),next=Number(button.dataset.move)<0?row.previousElementSibling:row.nextElementSibling;if(next){if(Number(button.dataset.move)<0)list.insertBefore(row,next);else list.insertBefore(next,row);sync();button.focus();}});
    text.addEventListener('input',()=>{
      const entered=text.value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean),rows=[...list.children];
      if(entered.some(key=>!rows.some(row=>row.dataset.column===key)))return;
      const keys=entered.includes('name')?entered:['name',...entered];
      for(const row of rows)row.querySelector('input').checked=keys.includes(row.dataset.column);
      for(const key of [...keys,...rows.map(row=>row.dataset.column).filter(key=>!keys.includes(key))])list.append(rows.find(row=>row.dataset.column===key));
    });
  });
});
