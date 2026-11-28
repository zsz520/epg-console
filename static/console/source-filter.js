document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('.catalog-source-picker').forEach(root=>{
    const select=root.parentElement.querySelector('.catalog-source'),search=root.querySelector('.catalog-source-query');
    const boxes=[...root.querySelectorAll('.catalog-source-option input')];
    const update=()=>{
      const selected=boxes.filter(box=>box.checked);
      [...select.options].forEach(option=>option.selected=selected.some(box=>box.value===option.value));
      root.querySelector('summary').textContent=selected.length?(selected.length===1?selected[0].dataset.label:`已选 ${selected.length} 个来源`):'全部来源';
      let visible=0;
      boxes.forEach(box=>{
        const matches=(box.dataset.label+' '+box.value).toLocaleLowerCase().includes(search.value.trim().toLocaleLowerCase());
        box.closest('label').hidden=!matches;if(matches)visible++;
      });
      root.querySelector('.source-filter-empty').hidden=visible>0;
    };
    root.addEventListener('change',update);search.addEventListener('input',update);
    search.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
    root.querySelector('.source-filter-all').addEventListener('click',()=>{
      boxes.filter(box=>!box.closest('label').hidden).forEach(box=>box.checked=true);update();
    });
    root.querySelector('.source-filter-clear').addEventListener('click',()=>{
      boxes.forEach(box=>box.checked=false);update();
    });
    update();
  });
});
