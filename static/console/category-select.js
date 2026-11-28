document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('.category-select').forEach(root=>{
    const options=root.querySelector('.category-options'),summary=root.querySelector('summary');
    const search=root.querySelector('.category-option-search'),input=root.querySelector('.category-create input');
    const update=()=>{
      summary.textContent=[...options.querySelectorAll('input:checked')].map(box=>box.value).join('、')||'选择分类';
      options.querySelectorAll('label').forEach(label=>label.hidden=!label.textContent.toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase()));
    };
    root.addEventListener('change',update);search.addEventListener('input',update);
    search.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
    const add=()=>{
      const value=input.value.trim();if(!value)return;
      if(value.includes('|')||value.length>50){input.setCustomValidity('分类名称最多 50 字，不能包含竖线');input.reportValidity();return;}
      input.setCustomValidity('');
      let box=[...options.querySelectorAll('input')].find(box=>box.value===value);
      if(!box){
        const label=document.createElement('label');label.className='choice-option';
        box=document.createElement('input');box.type='checkbox';box.name=root.dataset.field;box.value=value;
        const text=document.createElement('span');text.textContent=value;label.append(box,text);options.append(label);
      }
      box.checked=true;input.value='';search.value='';update();box.dispatchEvent(new Event('change',{bubbles:true}));
    };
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
