document.addEventListener('DOMContentLoaded',()=>{
  const search=document.querySelector('.sibling-search'),list=document.querySelector('.sibling-list');
  if(!search || !list)return;
  search.addEventListener('input',()=>{
    const query=search.value.trim().toLocaleLowerCase();
    let count=0;
    list.querySelectorAll('a').forEach(link=>{
      link.hidden=!link.dataset.search.toLocaleLowerCase().includes(query);
      if(!link.hidden)count++;
    });
    document.querySelector('.sibling-empty').hidden=count!==0;
  });
  const active=list.querySelector('[aria-current=page]');
  if(active)list.scrollTop=Math.max(0,active.getBoundingClientRect().top-list.getBoundingClientRect().top+list.scrollTop-list.clientHeight/3);
  const dates=document.querySelector('.channel-date-tabs');
  const selected=dates?.querySelector('[aria-current=date]');
  if(selected)dates.scrollLeft+=selected.getBoundingClientRect().left-dates.getBoundingClientRect().left-(dates.clientWidth-selected.getBoundingClientRect().width)/2;
});
