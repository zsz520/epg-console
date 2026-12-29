document.addEventListener('DOMContentLoaded', () => {
  document.querySelectorAll('.catalog-picker').forEach(root => {
    const form = root.closest('form');
    const field = document.getElementById('id_channel_id');
    const primary = document.getElementById('id_source');
    const cards = root.querySelector('.source-preview-cards');
    const notice = root.querySelector('.comparison-notice');
    const names = new Map([...root.querySelector('.catalog-source').options].map(o => [o.value,o.text]));
    const M = window.EpgSourceMapping;
    const parse = text => {try {return M.parse(text);} catch {return new Map();}};
    const original = parse(root.dataset.originalMapping || '');
    const elements = new Map();
    const customTargets = new Map();
    const dateField=root.querySelector('.preview-date');
    let chosenDate=dateField.value, generation=0;
    const compared=new Map();
    let active = 0;
    const requests = new Map();
    const waiting = [];
    const closeAllButton=root.querySelector('.preview-close-all');
    const completionToggle=root.querySelector('.preview-completion-toggle');
    let showCompletion=true;
    const identity=target=>JSON.stringify([target.source,target.identifier]);
    const requestKey=(target,date,version)=>JSON.stringify([target.source,target.identifier,date,version]);
    const unloadedMessage=source=>`来源 ${names.get(source)||source} 当前未加载，无法预览。请更新频道来源 ID；旧目录可在“来源健康状态”页清理。`;
    const updateClose=()=>{if(closeAllButton)closeAllButton.disabled=compared.size===0;};
    const syncCompletionToggle=()=>{
      cards?.classList.toggle('hide-completion', !showCompletion);
      if (!completionToggle) return;
      completionToggle.setAttribute('aria-pressed', String(showCompletion));
      completionToggle.textContent=showCompletion?'补全说明：开':'补全说明：关';
    };
    completionToggle?.addEventListener('click',()=>{
      showCompletion=!showCompletion;
      syncCompletionToggle();
    });
    syncCompletionToggle();
    const el = (tag, text, className) => {
      const node = document.createElement(tag); if (text != null) node.textContent = text;
      if (className) node.className = className; return node;
    };
    const button = (text, action) => {
      const node = el('button', text, 'secondary'); node.type = 'button'; node.addEventListener('click', action); return node;
    };
    const closeTarget=target=>{
      const id=identity(target);
      compared.delete(id);
      for(let index=waiting.length-1;index>=0;index--)if(identity(waiting[index].target)===id)waiting.splice(index,1);
      for(const [key,job] of requests){
        if(job.identity===id){requests.delete(key);job.controller.abort();}
      }
      const key=requestKey(target,chosenDate,generation);
      elements.get(key)?.remove();elements.delete(key);
      updateClose();
      notice.textContent=compared.size?`当前对比 ${chosenDate} 的 ${compared.size} 个来源。`:'已关闭全部节目对比，已选择的来源保持不变。';
    };
    const headingFor=(target,name,refresh=true)=>{
      const heading=el('div',null,'source-preview-heading');
      const actions=el('div',null,'preview-card-actions');
      if(refresh)actions.append(button('重新抓取',()=>schedule(target,true)));
      const close=button('×',()=>closeTarget(target));close.classList.add('preview-card-close');
      close.classList.add('icon-button');
      close.title='关闭此对比卡片';close.setAttribute('aria-label',`关闭 ${target.source_name} 的节目对比`);
      actions.append(close);heading.append(el('strong',name),actions);
      return heading;
    };
    closeAllButton?.addEventListener('click',()=>{
      generation++;compared.clear();waiting.splice(0);
      for(const job of requests.values())job.controller.abort();
      requests.clear();elements.clear();cards.replaceChildren();updateClose();
      notice.textContent='已关闭全部节目对比，已选择的来源保持不变。';
    });
    updateClose();
    const targetFor = (source, identifier) => {
      if (!identifier) return null;
      if (customTargets.has(source + ':' + identifier)) return customTargets.get(source + ':' + identifier);
      const chip = [...root.querySelectorAll('.catalog-chip')].find(c => c.dataset.source === source && c.dataset.identifier === identifier);
      if (chip?.dataset.id && names.has(source)) return {source, identifier, source_name:names.get(source) || source, catalog_id:chip.dataset.id};
      if (root.dataset.channelPk && names.has(source) && M.has(original,source,identifier))
        return {source, identifier, source_name:names.get(source) || source, channel_id:root.dataset.channelPk};
      if (names.has(source)) return {source,identifier,source_name:names.get(source),custom_id:identifier};
      return null;
    };
    const use = (target, confirmed=false) => {
      try {
        if (target.custom_id) {
          const mapping = M.parse(field.value), key = M.key(target.source,target.identifier);
          if (mapping.has(key) && mapping.get(key) !== target.identifier && !confirmed) {
            notice.replaceChildren(el('span','此来源已有不同 ID，请确认是否替换。'),button('替换并使用此 ID',()=>use(target,true)),button('保留原 ID',()=>{notice.textContent='已保留原 ID。';}));
            return;
          }
          mapping.set(key,target.identifier);
          const text=M.text(mapping);
          field.value=text;
          field.dispatchEvent(new Event('input',{bubbles:true}));
        }
        if (target.row) root.dispatchEvent(new CustomEvent('catalog-select-request', {detail:target.row}));
        if (!M.has(parse(field.value),target.source,target.identifier)) {
          notice.textContent = '请先确认同一来源的 ID 替换，或在来源目录中选择此频道。'; return;
        }
        field.value = M.text(M.promote(M.parse(field.value),target.source,target.identifier));
        field.dispatchEvent(new Event('input',{bubbles:true}));
        primary.value = M.key(target.source,target.identifier);
        primary.dispatchEvent(new Event('change',{bubbles:true}));
        notice.textContent = `已选择 ${target.source_name} 为主来源，请保存频道。`;
      } catch (error) {notice.textContent = error.message;}
    };
    const clock = value => value ? new Date(value).toLocaleTimeString('zh-CN', {timeZone:'Asia/Shanghai',hour:'2-digit',minute:'2-digit',hour12:false}) : '未提供';
    const paint = (card, target, data) => {
      card.replaceChildren();
      const heading = headingFor(target,data.origin_name ? 'XMLTV · ' + data.origin_name : target.source_name);
      card.append(heading, el('code', target.identifier, 'source-preview-id'));
      const fetched = data.fetched_at ? new Date(data.fetched_at).toLocaleTimeString('zh-CN',{hour12:false,timeZone:'Asia/Shanghai'}) : '';
      card.append(el('p', `${data.date || ''} · ${data.count || 0} 条 · ${data.cached ? '缓存' : (data.origin_updated_at ? '读取文件快照' : '实时抓取')} ${fetched}`, 'preview-meta'));
      if (data.real_count != null) card.append(el('p', `真实节目 ${data.real_count} 条 · 缺失补全 ${data.filled_count || 0} 条`, 'preview-meta'));
      if (data.origin_updated_at) card.append(el('p', `文件快照更新于 ${new Date(data.origin_updated_at).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false})}；刷新远端文件请到 XMLTV 来源执行更新。${data.origin_stale ? '最近更新失败，当前使用上次成功快照。' : ''}`, 'preview-meta'));
      if (data.warning) card.append(el('p',data.warning,'preview-error'));
      card.append(button('用此来源', () => use(target)));
      if (data.status !== 'success') {
        card.append(el('p', data.message || '该来源暂未返回节目。', 'preview-error')); return;
      }
      const list = el('ol', null, 'preview-programmes');
      for (const programme of data.programmes) {
        const item = el('li');
        if (programme.end && Date.now() >= Date.parse(programme.start) && Date.now() < Date.parse(programme.end)) item.className = 'on-air';
        const nextDay = programme.end && programme.end.slice(0,10) !== programme.start.slice(0,10) ? '次日 ' : '';
        const inferred = programme.gap_filler ? '（缺失补全）' : (programme.inferred_end ? '（时间补全）' : '');
        const time = el('time', `${clock(programme.start)}–${nextDay}${clock(programme.end)}${inferred}`);
        if (inferred) {
          time.textContent = `${clock(programme.start)}–${nextDay}${clock(programme.end)}`;
          time.append(el('span', inferred, 'programme-completion-flag'));
        }
        if (programme.completion_reason) time.title = programme.completion_reason;
        item.append(time, el('span', programme.title));
        if (programme.completion_reason) {
          item.append(el('small', programme.completion_reason, 'programme-completion-reason preview-meta'));
        }
        list.append(item);
      }
      card.append(list);
      if (data.truncated) card.append(el('small',`仅显示前 ${data.limit || 500} 条。`));
    };
    const pump = () => {
      while (active < 2 && waiting.length) {
        active++;
        const job = waiting.shift();
        run(job.target,job.force,job.date,job.generation).finally(() => { active--; pump(); });
      }
    };
    const run = async (target, force, date, version) => {
      if(version!==generation || !compared.has(identity(target)))return;
      const key = requestKey(target,date,version);
      let card = elements.get(key);
      if (!card) { card = el('article',null,'source-preview-card'); elements.set(key,card); cards.append(card); }
      card.replaceChildren(headingFor(target,target.source_name,false), el('p',`正在读取 ${date} 节目，最长等待约 ${root.dataset.previewTimeout || 15} 秒…`));
      const controller=new AbortController();
      const job={controller,identity:identity(target)};requests.set(key,job);
      const current=()=>version===generation && requests.get(key)===job && elements.get(key)===card;
      const timer=setTimeout(()=>controller.abort(),(Number(root.dataset.previewTimeout || 15)+15)*1000);
      try {
        const token=window.epgCsrfToken?await window.epgCsrfToken():form.querySelector('[name=csrfmiddlewaretoken]').value;
        if(!current())return;
        const response = await fetch(root.dataset.previewUrl, {method:'POST',headers:{'Content-Type':'application/json',
          'Accept':'application/json','X-CSRFToken':token},
          signal:controller.signal,body:JSON.stringify({...target, row:undefined, force, date})});
        if(response.redirected) throw new Error('登录已过期，请重新登录后刷新页面。');
        if (!response.ok) {
          let message=response.status===403?'没有预览权限或登录已过期，请刷新页面。':'节目预览失败，请重试。';
          if(response.headers?.get('content-type')?.includes('application/json')){
            try{message=(await response.json()).error||message;}catch{}
          }
          throw new Error(message);
        }
        const data=await response.json();
        if(current()) paint(card,target,data);
      } catch (error) { if(current()) paint(card,target,{status:'error', message:error.name==='AbortError'?'预览请求等待超时，请重新抓取或检查网络。':error.message,programmes:[]}); }
      finally { clearTimeout(timer);if(requests.get(key)===job)requests.delete(key); }
    };
    const schedule = (target, force=false) => {
      const key=requestKey(target,chosenDate,generation);
      compared.set(identity(target),target);updateClose();
      if(requests.has(key)) return;
      if(!waiting.some(job=>job.target.source===target.source && job.target.identifier===target.identifier && job.date===chosenDate))
        waiting.push({target,force,date:chosenDate,generation});
      pump();
    };
    const updateDays=()=>{
      root.querySelector('.preview-day-prev').disabled=chosenDate<=dateField.min;
      root.querySelector('.preview-day-next').disabled=chosenDate>=dateField.max;
    };
    const changeDate=()=>{
      if(!dateField.value || !dateField.checkValidity()){
        notice.textContent=`请选择 ${dateField.min} 至 ${dateField.max} 之间的有效日期。`;dateField.value=chosenDate;return;
      }
      if(dateField.value===chosenDate) return;
      chosenDate=dateField.value;generation++;
      for(const job of requests.values())job.controller.abort();
      requests.clear();
      waiting.splice(0);elements.clear();cards.replaceChildren();updateDays();
      const targets=[...compared.values()];
      targets.forEach(target=>schedule(target));
      notice.textContent=targets.length ? `正在对比 ${chosenDate} 的 ${targets.length} 个来源。` : `已选择 ${chosenDate}，请选择来源或点击对比。`;
    };
    dateField.addEventListener('change',changeDate);
    const step=delta=>{
      const date=new Date(chosenDate+'T12:00:00Z');date.setUTCDate(date.getUTCDate()+delta);
      dateField.value=date.toISOString().slice(0,10);changeDate();
    };
    root.querySelector('.preview-day-prev').addEventListener('click',()=>step(-1));
    root.querySelector('.preview-day-next').addEventListener('click',()=>step(1));
    root.querySelector('.preview-day-today').addEventListener('click',()=>{dateField.value=root.dataset.previewDate;changeDate();});
    updateDays();
    root.querySelector('.compare-selected').addEventListener('click', () => {
      let count = 0; const missing = [], unloaded = [];
      for (const [key,identifier] of parse(field.value)) {
        const source = M.source(key);
        const target = targetFor(source,identifier);
        if (target) { schedule(target); count++; }
        else if (!names.has(source)) unloaded.push(names.get(source) || source);
        else missing.push(names.get(source) || source);
      }
      const parts = [];
      if (count) parts.push(`正在对比 ${chosenDate} 的 ${count} 个来源（上海时间 UTC+8）。`);
      if (unloaded.length) parts.push(`来源 ${unloaded.join('、')} 当前未加载，无法预览。请更新频道来源 ID；旧目录可在“来源健康状态”页清理。`);
      if (missing.length) parts.push(`手动新增 ID 请先保存或从目录选择：${missing.join('、')}`);
      notice.textContent = parts.length ? parts.join(' ') : '请先从来源目录选择频道，或保存手动填写的来源 ID。';
    });
    root.querySelector('.custom-preview').addEventListener('click', () => {
      const source=root.querySelector('.custom-source').value;
      const identifier=root.querySelector('.custom-id').value.trim();
      if(!source || !identifier){notice.textContent='请选择自定义来源，并填写频道 ID。';return;}
      if(identifier.length>285 || /[<>\r\n]/.test(identifier)){notice.textContent='ID 格式无效：不要填写尖括号或换行。';return;}
      const target={source,identifier,source_name:names.get(source)||source,custom_id:identifier,name:document.getElementById('id_tvg_name').value || '自定义频道'};
      customTargets.set(source+':'+identifier,target);
      schedule(target,true);
    });
    root.addEventListener('catalog-preview-request', event => {
      const row = event.detail;
      schedule({...row,catalog_id:row.id,row});
    });
    root.addEventListener('catalog-source-selected', event => {
      const row = event.detail;
      schedule({...row,catalog_id:row.id,row});
    });
    primary.addEventListener('change', () => {
      const mapping=parse(field.value);
      const source=M.source(primary.value);
      const identifier = mapping.get(primary.value) || mapping.get(M.first(mapping,source));
      const target = targetFor(source,identifier);
      if (target) schedule(target);
      else notice.textContent = names.has(source) ? '请先从来源目录补充该来源的频道 ID，再预览或保存。' : unloadedMessage(source);
    });
  });
});

