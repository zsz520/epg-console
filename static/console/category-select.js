document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('.category-select').forEach(root=>{
    const options=root.querySelector('.category-options'),summary=root.querySelector('.category-trigger');
    const dialog=root.querySelector('.category-dialog');
    let original=[],confirmed=false;
    const search=root.querySelector('.category-option-search'),input=root.querySelector('.category-create input');
    const update=()=>{
      summary.textContent=[...options.querySelectorAll('input:checked')].map(box=>box.value).join('、')||'选择分类';
      root.querySelector('.category-dialog-count').textContent=`已选 ${options.querySelectorAll('input:checked').length} 个分类`;
      options.querySelectorAll('label').forEach(label=>label.hidden=!label.textContent.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase()));
    };
    root.addEventListener('change',update);search.addEventListener('input',update);
    search.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
    const add=()=>{
      const value=input.value.trim();if(!value)return true;
      if(value.includes('|')||value.length>50){input.setCustomValidity('分类名称最多 50 字，不能包含竖线');input.reportValidity();return false;}
      input.setCustomValidity('');
      let box=[...options.querySelectorAll('input')].find(box=>box.value===value);
      if(!box){
        const label=document.createElement('label');label.className='choice-option';
        box=document.createElement('input');box.type='checkbox';box.name=root.dataset.field;box.value=value;
        const text=document.createElement('span');text.textContent=value;label.append(box,text);options.append(label);
      }
      box.checked=true;input.value='';search.value='';update();box.dispatchEvent(new Event('change',{bubbles:true}));
      return true;
    };
    summary.addEventListener('click',()=>{
      original=[...options.querySelectorAll('input:checked')].map(box=>box.value);
      confirmed=false;search.value='';update();dialog.showModal();search.focus();
    });
    root.querySelectorAll('.category-cancel').forEach(button=>button.addEventListener('click',()=>dialog.close()));
    root.querySelector('.category-confirm').addEventListener('click',()=>{
      if(!add())return;
      confirmed=true;dialog.close();
    });
    dialog.addEventListener('close',()=>{
      if(!confirmed)options.querySelectorAll('input').forEach(box=>box.checked=original.includes(box.value));
      input.value='';input.setCustomValidity('');search.value='';update();
      root.dispatchEvent(new Event('change',{bubbles:true}));summary.focus();
    });
    root.querySelector('.category-add').addEventListener('click',add);
    root.epgFillCategories=value=>{
      if(options.querySelector('input:checked')||input.value.trim())return false;
      for(const name of String(value||'').split('|').filter(Boolean)){input.value=name;add();}
      return !!options.querySelector('input:checked');
    };
    input.addEventListener('input',()=>input.setCustomValidity(''));
    input.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();add();}});
    update();
  });
});
