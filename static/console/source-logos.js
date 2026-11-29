document.addEventListener('DOMContentLoaded',()=>{
  document.querySelectorAll('.catalog-picker').forEach(root=>{
    const input=root.closest('form')?.querySelector('[name=logo]');
    if(!input)return;
    const select=document.createElement('select');
    select.className='source-logo-select';
    select.setAttribute('aria-label','选择已配置来源的台标地址');
    const tools=document.createElement('div');tools.className='source-logo-tools';
    const preview=document.createElement('span');preview.className='source-logo-preview';
    const store=document.createElement('button');store.type='button';store.className='secondary logo-store';
    store.textContent='转存到本地';
    const storeStatus=document.createElement('span');storeStatus.className='logo-store-status';storeStatus.setAttribute('role','status');
    tools.append(select,store,preview,storeStatus);input.insertAdjacentElement('afterend',tools);
    const upload=document.createElement('button');upload.type='button';upload.className='secondary logo-upload';upload.textContent='上传本地台标';
    const fileInput=document.createElement('input');fileInput.type='file';fileInput.accept='.png,.jpg,.jpeg,.gif,.webp,.ico,.bmp,.svg';fileInput.hidden=true;
    tools.insertBefore(upload,preview);tools.append(fileInput);
    const transfer=async(file)=>{
      const original=input.value.trim();
      const form=root.closest('form');
      const name=form.querySelector('[name=name]')?.value.trim() || '';
      if(!file && !original){storeStatus.textContent='请先填写或选择台标地址。';return;}
      if(!name){storeStatus.textContent='请先填写频道名称，用于命名台标文件。';return;}
      if(file && file.size>5*1024*1024){storeStatus.textContent='台标超过 5 MiB，请选择较小的图片。';return;}
      store.disabled=upload.disabled=true;storeStatus.textContent=file?'正在上传台标…':'正在下载台标…';
      try{
        const token=window.epgCsrfToken?await window.epgCsrfToken():root.closest('form').querySelector('[name=csrfmiddlewaretoken]')?.value;
        const body=file?new FormData():new URLSearchParams();
        body.append('channel_name',name);body.append('channel_pk',root.dataset.channelPk || '');
        if(file)body.append('file',file);else body.append('url',original);
        const response=await fetch(root.dataset.logoStoreUrl,{method:'POST',credentials:'same-origin',
          headers:{'X-CSRFToken':token || '',Accept:'application/json'},
          body});
        if(!(response.headers.get('content-type') || '').includes('application/json'))throw new Error('登录已失效或请求被拒绝，请刷新后重试。');
        const data=await response.json();
        if(!response.ok)throw new Error(data.error || '台标转存失败。');
        if(input.value.trim()!==original || form.querySelector('[name=name]')?.value.trim()!==name){storeStatus.textContent='台标已保存到本地；输入内容已改变，未覆盖当前填写。';return;}
        input.value=data.url;
        input.dispatchEvent(new Event('input',{bubbles:true}));
        input.dispatchEvent(new Event('change',{bubbles:true}));
        storeStatus.textContent=data.message;
      }catch(error){storeStatus.textContent=error.message || '台标转存失败，请稍后重试。';}
      finally{store.disabled=upload.disabled=false;fileInput.value='';}
    };
    store.addEventListener('click',()=>transfer(null));
    upload.addEventListener('click',()=>fileInput.click());
    fileInput.addEventListener('change',()=>{if(fileInput.files[0])return transfer(fileInput.files[0]);});
    let shown=null,currentImage=null;
    const updatePreview=()=>{
      const url=input.value.trim();
      if(url===shown)return;
      shown=url;currentImage=null;preview.replaceChildren();
      if(!url || !(/^(https?:)?\/\//i.test(url) || /^\/logo\/[^/]+\.(png|jpg|gif|webp|ico|bmp|svg)(?:\?.*)?$/i.test(url))){
        preview.textContent=url?'请输入 http(s) 台标地址':'未设置台标';return;
      }
      preview.textContent='';
      const link=document.createElement('a'),image=document.createElement('img'),status=document.createElement('span');
      link.href=url;link.target='_blank';link.rel='noopener noreferrer';link.title='查看原始台标';
      image.alt='频道台标预览';image.referrerPolicy='no-referrer';currentImage=image;
      status.textContent='正在加载台标…';
      image.addEventListener('load',()=>{if(currentImage===image)status.textContent='';});
      image.addEventListener('error',()=>{if(currentImage===image){link.hidden=true;status.textContent='台标加载失败';}});
      link.append(image);preview.append(link,status);image.src=url;
    };
    const syncValue=()=>{select.value=[...select.options].some(o=>o.value===input.value)?input.value:'';};
    root.addEventListener('catalog-logo-options',event=>{
      const urls=new Map();
      for(const row of event.detail || []){
        const url=(row.logo || '').trim();
        if(!/^(https?:)?\/\//i.test(url))continue;
        if(!urls.has(url))urls.set(url,[]);
        if(!urls.get(url).includes(row.label))urls.get(url).push(row.label);
      }
      select.replaceChildren();
      const placeholder=document.createElement('option');
      placeholder.value='';placeholder.textContent=urls.size?'从已选来源选择台标（也可手动输入）':'已选来源暂无台标，可手动输入地址';
      select.append(placeholder);
      for(const [url,labels] of urls){
        const option=document.createElement('option');option.value=url;
        option.textContent=labels.join(' / ')+' · '+url;select.append(option);
      }
      select.disabled=urls.size===0;
      syncValue();
      updatePreview();
    });
    select.addEventListener('change',()=>{
      if(!select.value)return;
      input.value=select.value;
      input.dispatchEvent(new Event('input',{bubbles:true}));
      input.dispatchEvent(new Event('change',{bubbles:true}));
    });
    input.addEventListener('input',()=>{syncValue();updatePreview();});
    input.addEventListener('change',()=>{syncValue();updatePreview();});
    updatePreview();
  });
});
