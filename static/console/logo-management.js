document.addEventListener('DOMContentLoaded',()=>{
  const managementForm=document.querySelector('.logo-management-form');
  if(managementForm){
    const all=managementForm.querySelector('.logo-select-all');
    const boxes=[...document.querySelectorAll('[form="logo-files-form"][name=selected]')];
    const update=()=>{
      const count=new Set(boxes.filter(box=>box.checked).map(box=>box.value)).size;
      const total=new Set(boxes.map(box=>box.value)).size;
      all.disabled=boxes.length===0;
      all.checked=total>0 && count===total;
      all.indeterminate=count>0 && count<total;
      managementForm.querySelectorAll('[data-logo-selection]').forEach(button=>button.disabled=count===0);
      const status=managementForm.querySelector('.logo-selection-status');
      if(status)status.textContent=`已选 ${count} 个 / 本页 ${total} 个`;
    };
    all.addEventListener('change',()=>{boxes.forEach(box=>{box.checked=all.checked;});update();});
    boxes.forEach(box=>box.addEventListener('change',update));
    window.addEventListener('pageshow',update);
    update();
    managementForm.addEventListener('submit',event=>{
      const text=event.submitter?.dataset.logoConfirm;
      if(text && !window.confirm(text))event.preventDefault();
    });
  }

  const placeholder=document.querySelector('#logo-mappings')?.dataset.logoPlaceholder || '';
  const rowStatus=(form,text)=>{
    const status=form.querySelector('.logo-row-status');
    if(status)status.textContent=text;
  };
  const refreshPreview=form=>{
    const preview=form.querySelector('.logo-mapping-preview');
    if(!preview)return;
    const input=form.querySelector('.logo-url-input');
    const image=preview.querySelector('img');
    const url=(input?.value || '').trim();
    if(image)image.src=url || placeholder;
    if(url){
      preview.href=url;
      preview.classList.remove('is-empty');
    }else{
      preview.removeAttribute('href');
      preview.classList.add('is-empty');
    }
  };
  const channelNameFor=form=>{
    const input=form.querySelector('[name=channel_name]');
    if(input)return input.value.trim();
    return (form.dataset.channelName || '').trim();
  };
  const transferLogo=async(form,file)=>{
    const input=form.querySelector('.logo-url-input');
    const originalUrl=(input?.value || '').trim();
    const name=channelNameFor(form);
    const storeUrl=form.dataset.logoStoreUrl || '';
    if(!input || !storeUrl){rowStatus(form,'当前页面无法上传台标，请刷新重试。');return;}
    if(!name){rowStatus(form,'请先填写频道名称，用于命名台标文件。');return;}
    if(!file && !originalUrl){rowStatus(form,'请先填写台标地址。');return;}
    if(file && file.size>5*1024*1024){rowStatus(form,'台标超过 5 MiB，请选择较小的图片。');return;}
    const buttons=[...form.querySelectorAll('.logo-url-store,.logo-url-upload')];
    const fileInput=form.querySelector('.logo-file-input');
    buttons.forEach(button=>{button.disabled=true;});
    rowStatus(form,file?'正在上传台标…':'正在下载台标…');
    try{
      const token=window.epgCsrfToken
        ? await window.epgCsrfToken()
        : form.querySelector('[name=csrfmiddlewaretoken]')?.value;
      const body=file?new FormData():new URLSearchParams();
      body.append('channel_name',name);
      if(form.dataset.channelPk)body.append('channel_pk',form.dataset.channelPk);
      if(file)body.append('file',file);else body.append('url',originalUrl);
      const response=await fetch(storeUrl,{
        method:'POST',
        credentials:'same-origin',
        headers:{'X-CSRFToken':token || '',Accept:'application/json'},
        body,
      });
      if(!(response.headers.get('content-type') || '').includes('application/json')){
        throw new Error('登录已失效或请求被拒绝，请刷新后重试。');
      }
      const data=await response.json();
      if(!response.ok)throw new Error(data.error || '台标转存失败。');
      if((input.value || '').trim()!==originalUrl || channelNameFor(form)!==name){
        rowStatus(form,'台标已保存到本地；输入内容已改变，未覆盖当前填写。');
        return;
      }
      input.value=data.url;
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.dispatchEvent(new Event('change',{bubbles:true}));
      const row=form.closest('.logo-mapping-row');
      if(row){
        row.dataset.configured='1';
        row.dataset.search=`${row.dataset.search || ''} ${data.url}`.toLowerCase();
      }
      rowStatus(form,`${data.message}；请点击保存生效。`);
      refreshPreview(form);
    }catch(error){
      rowStatus(form,error.message || '台标转存失败，请稍后重试。');
    }finally{
      buttons.forEach(button=>{button.disabled=false;});
      if(fileInput)fileInput.value='';
    }
  };

  document.querySelectorAll('form[data-logo-store-url]').forEach(form=>{
    const input=form.querySelector('.logo-url-input');
    const upload=form.querySelector('.logo-url-upload');
    const store=form.querySelector('.logo-url-store');
    const fileInput=form.querySelector('.logo-file-input');
    if(!input)return;
    input.addEventListener('input',()=>refreshPreview(form));
    input.addEventListener('change',()=>refreshPreview(form));
    upload?.addEventListener('click',()=>fileInput?.click());
    fileInput?.addEventListener('change',()=>{
      if(fileInput.files[0])transferLogo(form,fileInput.files[0]);
    });
    store?.addEventListener('click',()=>transferLogo(form,null));
    refreshPreview(form);
  });

  document.querySelectorAll('form.logo-mapping-row').forEach(row=>{
    row.addEventListener('submit',event=>{
      if(event.submitter?.value==='mapping_delete' && !window.confirm('删除这个频道名与台标的映射？')){
        event.preventDefault();
      }
    });
  });
});
