document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('.category-select').forEach(root=>{
    const options=root.querySelector('.category-options');
    const summary=root.querySelector('.category-trigger');
    const dialog=root.querySelector('.category-dialog');
    const search=root.querySelector('.category-option-search');
    const input=root.querySelector('.category-create input');
    const orderBox=root.querySelector('.category-tag-order');
    const orderList=root.querySelector('.category-tag-order-list');
    const orderEmpty=root.querySelector('.category-tag-order-empty');
    const boxes=()=>[...options.querySelectorAll('input[type=checkbox]')];
    const baseOrder=boxes().map(box=>box.value);
    let selected=boxes().filter(box=>box.checked).map(box=>box.value);
    const initialSelected=[...selected];
    let original=[...selected];
    let confirmed=false;
    let dragged=null;

    const filterOptions=()=>{
      const query=search.value.trim().toLocaleLowerCase();
      options.querySelectorAll('label').forEach(label=>{
        label.hidden=!label.textContent.toLocaleLowerCase().includes(query);
      });
    };
    const optionLabel=value=>boxes().find(box=>box.value===value)?.closest('label');
    const syncDom=()=>{
      const current=boxes();
      const index=new Map(baseOrder.map((value,position)=>[value,position]));
      const selectedIndex=new Map(selected.map((value,position)=>[value,position]));
      current.forEach(box=>{box.checked=selectedIndex.has(box.value);});
      current.map(box=>box.closest('label')).sort((left,right)=>{
        const a=left.querySelector('input').value,b=right.querySelector('input').value;
        const ai=selectedIndex.get(a),bi=selectedIndex.get(b);
        if(ai!==undefined||bi!==undefined)return (ai??9999)-(bi??9999);
        return (index.get(a)??9999)-(index.get(b)??9999);
      }).forEach(label=>options.append(label));
      summary.textContent=selected.join('、')||'选择分类';
      root.querySelector('.category-dialog-count').textContent=`已选 ${selected.length} 个分类`;
      orderEmpty.hidden=selected.length>0;
    };
    const move=(index,target)=>{
      if(target<0||target>=selected.length||index===target)return;
      const name=selected[index];
      selected.splice(index,1);
      selected.splice(target,0,name);
      renderOrder();
      syncDom();
      const row=orderList.children[target];
      const button=row?.querySelector('button:not(:disabled)');
      (button||row)?.focus({preventScroll:true});
      row?.scrollIntoView({block:'nearest'});
    };
    const renderOrder=()=>{
      orderList.replaceChildren(...selected.map((name,index)=>{
        const row=document.createElement('li');
        row.className='category-tag-order-item';
        row.tabIndex=-1;
        row.draggable=true;
        row.dataset.value=name;
        const handle=document.createElement('span');
        handle.className='category-tag-order-handle';
        handle.textContent='⋮⋮';
        handle.setAttribute('aria-hidden','true');
        const number=document.createElement('span');
        number.className='category-tag-order-number';
        number.textContent=index+1;
        const label=document.createElement('span');
        label.className='category-tag-order-name';
        label.append(document.createTextNode(name));
        const primary=document.createElement('span');
        primary.className='category-tag-order-primary';
        primary.textContent='主分组';
        primary.hidden=index!==0;
        label.append(primary);
        const makeButton=(text,className,disabled,action)=>{
          const button=document.createElement('button');
          button.type='button';
          button.className=`secondary ${className}`;
          button.textContent=text;
          button.disabled=disabled;
          button.setAttribute('aria-label',`${text}${name}`);
          button.addEventListener('click',action);
          return button;
        };
        row.append(
          handle,number,label,
          makeButton('上移','category-tag-order-up',index===0,()=>move(index,index-1)),
          makeButton('下移','category-tag-order-down',index===selected.length-1,()=>move(index,index+1)),
          makeButton('移除','category-tag-order-remove',false,()=>{
            selected=selected.filter(value=>value!==name);
            renderOrder();syncDom();
          }),
        );
        row.addEventListener('dragstart',event=>{
          dragged=name;
          event.dataTransfer.effectAllowed='move';
          event.dataTransfer.setData('text/plain',name);
          row.classList.add('is-dragging');
        });
        row.addEventListener('dragover',event=>{
          if(dragged!==null&&dragged!==name){event.preventDefault();event.dataTransfer.dropEffect='move';}
        });
        row.addEventListener('drop',event=>{
          event.preventDefault();
          if(dragged===null||dragged===name)return;
          const moving=dragged;
          const box=row.getBoundingClientRect();
          const after=event.clientY>box.top+box.height/2;
          selected=selected.filter(value=>value!==moving);
          selected.splice(selected.indexOf(name)+Number(after),0,moving);
          dragged=null;
          renderOrder();syncDom();
        });
        row.addEventListener('dragend',()=>{dragged=null;row.classList.remove('is-dragging');});
        return row;
      }));
      orderEmpty.hidden=selected.length>0;
    };
    const add=()=>{
      const value=input.value.trim();
      if(!value)return true;
      if(value.includes('|')||value.length>50){
        input.setCustomValidity('分类名称最多 50 字，不能包含竖线');
        input.reportValidity();
        return false;
      }
      input.setCustomValidity('');
      let label=optionLabel(value);
      if(!label){
        label=document.createElement('label');
        label.className='choice-option';
        const box=document.createElement('input');
        box.type='checkbox';box.name=root.dataset.field;box.value=value;
        const text=document.createElement('span');text.textContent=value;
        label.append(box,text);options.append(label);baseOrder.push(value);
      }
      if(!selected.includes(value))selected.push(value);
      input.value='';search.value='';renderOrder();syncDom();filterOptions();
      return true;
    };
    options.addEventListener('change',event=>{
      const box=event.target.closest('input[type=checkbox]');
      if(!box)return;
      if(box.checked){if(!selected.includes(box.value))selected.push(box.value);}
      else selected=selected.filter(value=>value!==box.value);
      renderOrder();syncDom();
    });
    search.addEventListener('input',filterOptions);
    search.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
    summary.addEventListener('click',()=>{
      original=[...selected];confirmed=false;search.value='';
      renderOrder();syncDom();filterOptions();dialog.showModal();search.focus();
    });
    root.querySelectorAll('.category-cancel').forEach(button=>button.addEventListener('click',()=>dialog.close()));
    root.querySelector('.category-confirm').addEventListener('click',()=>{
      if(!add())return;
      confirmed=true;dialog.close();
    });
    dialog.addEventListener('close',()=>{
      if(!confirmed)selected=[...original];
      input.value='';input.setCustomValidity('');search.value='';
      renderOrder();syncDom();filterOptions();
      root.dispatchEvent(new Event('change',{bubbles:true}));summary.focus();
    });
    root.querySelector('.category-add').addEventListener('click',add);
    root.epgFillCategories=value=>{
      if(selected.length||input.value.trim())return false;
      for(const name of String(value||'').split('|').filter(Boolean)){input.value=name;add();}
      return !!selected.length;
    };
    input.addEventListener('input',()=>input.setCustomValidity(''));
    input.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();add();}});
    root.closest('form')?.addEventListener('reset',()=>setTimeout(()=>{
      selected=[...initialSelected];
      renderOrder();syncDom();filterOptions();
    },0));
    orderBox.hidden=false;
    root.classList.add('is-enhanced');
    renderOrder();syncDom();filterOptions();
  });
});
