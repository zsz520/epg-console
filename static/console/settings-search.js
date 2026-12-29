document.addEventListener('DOMContentLoaded',()=>{
  const search=document.querySelector('.settings-search'),advanced=document.querySelector('.settings-advanced');
  if(!search || !advanced)return;
  const sections=[...document.querySelectorAll('.settings-center-form > section')];
  const hasErrors=!!document.querySelector('.setting-field[data-error="true"]');
  if(hasErrors)advanced.checked=true;
  const navigation = document.querySelector('.settings-section-nav');
  const clear = document.querySelector('.settings-clear');
  const markSection = () => {
    navigation?.querySelectorAll('a').forEach(link => {
      if (link.hash === location.hash) link.setAttribute('aria-current', 'location');
      else link.removeAttribute('aria-current');
    });
  };
  window.addEventListener('hashchange', markSection);
  markSection();
  const update=()=>{
    const query=search.value.trim().toLocaleLowerCase();let visible=0;
    sections.forEach(section=>{
      let count=0;
      section.querySelectorAll('.setting-field').forEach(field=>{
        const matches=!query || (section.querySelector('h2').textContent+' '+field.textContent+' '+field.dataset.setting).toLocaleLowerCase().includes(query);
        const show=field.dataset.error==='true' || matches && (query || advanced.checked || field.dataset.advanced!=='true') && (query || field.dataset.scheduleHidden!=='true');
        field.hidden=!show;if(show){count++;visible++;}
      });
      section.hidden=count===0;
      const link=document.querySelector(`.settings-section-nav a[href="#${section.id}"]`);
      if(link)link.hidden=count===0;
    });
    if(navigation) navigation.hidden = !visible;
    if(clear) clear.hidden = !query;
    document.querySelector('.settings-search-status').textContent=`显示 ${visible} 项设置`;
  };
  search.addEventListener('input',update);
  search.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
  advanced.addEventListener('change',update);
  document.addEventListener('settings:visibility',update);
  clear?.addEventListener('click',()=>{search.value='';update();search.focus();});
  update();
  if(hasErrors){
    search.value='';
    update();
    document.querySelector('.setting-field[data-error="true"]')?.scrollIntoView({block:'center'});
  }
  const form=document.querySelector('.settings-center-form');
  if(form){
    form.addEventListener('invalid', event => {
      const field = event.target.closest('.setting-field');
      if (field) {
        field.dataset.error = 'true';
        update();
        event.target.closest('details')?.setAttribute('open', '');
      }
    }, true);
    if (!form.querySelector('.settings-save')) return;
    const snapshot=()=>JSON.stringify([...new FormData(form).entries()].filter(([key])=>key!=='csrfmiddlewaretoken'));
    const initial=snapshot();let submitting=false;
    const state=document.createElement('span');state.setAttribute('role','status');state.className='settings-save-state';
    const submit=form.querySelector('button[type="submit"],input[type="submit"]');
    submit?.parentElement.append(state);
    const changed=()=>{state.textContent=snapshot()!==initial?'有未保存的修改':'';};
    form.addEventListener('input',changed);form.addEventListener('change',changed);
    window.addEventListener('beforeunload',event=>{if(!submitting && snapshot()!==initial){event.preventDefault();event.returnValue='';}});
    form.addEventListener('submit',event=>{
      if(submitting){event.preventDefault();return;}
      submitting=true;state.textContent='正在保存…';submit?.setAttribute('aria-busy','true');
    });
    window.addEventListener('pageshow',()=>{submitting=false;submit?.removeAttribute('aria-busy');changed();});
  }
});
