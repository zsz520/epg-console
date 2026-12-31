document.addEventListener('DOMContentLoaded',()=>{
  const onAir=document.querySelector('.on-air-card[href="#on-air-programme"]');
  const onAirTarget=document.getElementById('on-air-programme');
  if(onAir && onAirTarget){
    onAir.addEventListener('click',event=>{
      if(event.defaultPrevented || event.button!==0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey)return;
      event.preventDefault();
      onAirTarget.scrollIntoView({
        behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth',
        block:'center',
      });
      history.replaceState(null,'','#on-air-programme');
    });
  }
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
