(()=>{
  const fallback=image=>{
    if(image?.tagName!=='IMG' || !image.dataset.logoFallback || image.dataset.logoFallbackUsed)return;
    image.dataset.logoFallbackUsed='true';
    image.src=image.dataset.logoFallback;
  };
  document.addEventListener('error',event=>fallback(event.target),true);
  document.addEventListener('DOMContentLoaded',()=>document.querySelectorAll('img[data-logo-fallback]').forEach(image=>{
    if(image.complete && !image.naturalWidth)fallback(image);
  }));
})();
