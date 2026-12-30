// Executed only inside an opaque sandbox. No platform credentials or network.
const teaPort = new MessageChannel();
const teaPending = new Map();
const teaPrefs = new Map();
const teaStorage = {getItem:key=>teaPrefs.get(key)??null,setItem:(k,v)=>teaPrefs.set(k,String(v))};
let teaURL = new URL('https://tea.invalid/'+window.__teaQuery);
let teaIntent = teaURL.searchParams.has('round') ? 'review' : teaURL.searchParams.has('gallery') ? 'gallery' : '';
function teaReplace(_s,_t,url) { teaURL=new URL(url,teaURL); }
function teaNavigate(value) {
  const url=new URL(value,teaURL);
  if (url.pathname==='/') teaPort.port1.postMessage({navigate:url.search});
}
const teaLocation={
  get href(){return teaURL.href;}, set href(url){teaNavigate(url);},
  get search(){return teaURL.search;}, assign:teaNavigate, replace:teaNavigate
};
document.addEventListener('click',e=>{
  const a=e.target.closest('a[href]');
  if (!a || e.defaultPrevented) return;
  const href=a.getAttribute('href');
  if (href.startsWith('data:') || href.startsWith('blob:')) return;
  e.preventDefault();
  if (href.startsWith('/?') || href.startsWith(teaURL.origin+'/')) teaNavigate(href);
});
document.addEventListener('click',e=>{
  if (!e.isTrusted) return;
  const target=e.target;
  const feature=target.closest('#settlement-gallery,#gallery-modes')?'gallery':
    target.closest('#tea-notes')?'notes':target.closest('#analysis')?'training':
    target.closest('#history,#watch-list,#replay-review,#related-replays')?'review':'';
  teaIntent=feature;
  setTimeout(()=>{if(teaIntent===feature)teaIntent='';},750);
},true);
teaPort.port1.onmessage=({data})=>{
  const resolve=teaPending.get(data.id);
  if (resolve) {
    teaPending.delete(data.id);
    resolve(new Response(JSON.stringify(data.value),{status:data.status,headers:{'Content-Type':'application/json'}}));
  }
};
window.fetch=(path,options={})=>new Promise((resolve,reject)=>{
  const id=crypto.randomUUID();
  const body=options.body===undefined?undefined:JSON.parse(options.body);
  const intent=path.startsWith('/api/tea-art/')?undefined:teaIntent;
  if (intent && /\/api\/(replays|solo\/watch|tea-notes|duel-gallery|training)\b/.test(path)) teaIntent='';
  teaPending.set(id,resolve);
  options.signal?.addEventListener('abort',()=>{teaPending.delete(id);reject(options.signal.reason);},{once:true});
  teaPort.port1.postMessage({id,request:{path,body,intent}});
});
window.parent.postMessage({ready:window.__teaNonce},'*',[teaPort.port2]);

// The pinned UI constructs both HTML images and layered SVG <image>s synchronously.
// Use a transparent local URL until a connected image is near the viewport.
const teaArtPrefix='data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7#tea-';
const teaArtCache=new Map();
function teaArtUrl(key) {
  if (key.startsWith('phone-') && !teaPhoneArt.has(key)) key=key.slice(6);
  return teaArtPrefix+key;
}
function teaReadArt(key) {
  if (!teaArtCache.has(key)) {
    const read=async()=>{
      const response=await fetch('/api/tea-art/'+key,{signal:AbortSignal.timeout(20000)});
      if (!response.ok) throw Error();
      const {image}=await response.json();
      if (!/^data:image\/(webp|png);base64,/.test(image)) throw Error();
      return image;
    };
    // Share in-flight reads between layers and rerenders. Never cache a failure.
    teaArtCache.set(key,read().catch(err=>{teaArtCache.delete(key);throw err;}));
  }
  return teaArtCache.get(key);
}
function teaArtAttr(node) { return node.localName==='image'?'href':'src'; }
async function teaPaint(node) {
  const attr=teaArtAttr(node), url=node.getAttribute(attr);
  if (!url?.startsWith(teaArtPrefix)) return;
  const key=url.slice(teaArtPrefix.length);
  const current=()=>node.isConnected && node.getAttribute(attr)===url;
  try {
    const image=await teaReadArt(key);
    if (current()) {
      node.removeAttribute('data-tea-retry');
      node.setAttribute(attr,image);
    }
  } catch {
    if (!current()) return;
    // New scenes have no unprefixed asset. Retry the requested size in place.
    const scene=key.startsWith('phone-thumb-') ||
      (key.startsWith('phone-') && teaPhoneArt.has('phone-thumb-'+key.slice(6)));
    const fallback=scene?key:key.replace(/^(phone|display)-/,'');
    if (fallback!==key) node.setAttribute(attr,teaArtUrl(fallback));
    else if (!node.hasAttribute('data-tea-retry')) {
      node.setAttribute('data-tea-retry','');
      setTimeout(()=>{if (current()) teaWatchArt(node);},1500);
    }
  }
}
const teaVisible=window.IntersectionObserver && new IntersectionObserver(entries=>{
  for (const {target,isIntersecting} of entries) {
    if (!isIntersecting) continue;
    teaVisible.unobserve(target);
    teaPaint(target);
  }
},{rootMargin:'160px'});
function teaWatchArt(node) {
  if (!node.getAttribute(teaArtAttr(node))?.startsWith(teaArtPrefix)) return;
  if (!node.isConnected) teaVisible?.unobserve(node);
  else if (teaVisible && node.closest('#gallery-dialog')) teaVisible.observe(node);
  else teaPaint(node);
}
const teaArtSelector='img[src^="data:image/gif"],image[href^="data:image/gif"]';
function teaScanArt(nodes) {
  for (const node of nodes) {
    if (node.nodeType!==1) continue;
    if (node.matches(teaArtSelector)) teaWatchArt(node);
    for (const child of node.querySelectorAll(teaArtSelector)) teaWatchArt(child);
  }
}
const teaArtObserver=new MutationObserver(records=>{
  for (const record of records) {
    if (record.type==='attributes') teaWatchArt(record.target);
    else {
      teaScanArt(record.removedNodes);
      teaScanArt(record.addedNodes);
    }
  }
});
document.addEventListener('DOMContentLoaded',()=>{
  // Chart and price updates do not need a document-wide observer.
  const roots=document.querySelectorAll('#award,#gallery-dialog,#gallery-image-dialog');
  for (const root of roots)
    teaArtObserver.observe(root,{childList:true,subtree:true,attributeFilter:['src','href']});
  teaScanArt(roots);
});
window.addEventListener('online',()=>{
  for (const node of document.querySelectorAll('[data-tea-retry]')) {
    node.removeAttribute('data-tea-retry');
    teaWatchArt(node);
  }
});

// Keep the original form and submission handler. Own history uses a separate
// account-scoped read, never the household board or a staff route.
document.addEventListener('DOMContentLoaded',()=>{
  const dialog=document.getElementById('feedback-dialog');
  const form=document.getElementById('feedback-form');
  const node=(tag,text)=>{
    const el=document.createElement(tag);
    el.textContent=text;
    return el;
  };
  const title=node('h3','我的意见');
  const list=node('div','');
  list.className='tea-mine';
  const status=node('p','');
  status.setAttribute('role','status');
  const prev=node('button','上一页'), next=node('button','下一页'), reload=node('button','刷新');
  const nav=document.createElement('div');
  nav.className='tea-mine-actions';
  nav.append(prev,reload,next);
  prev.hidden=next.hidden=true;
  dialog.append(title,status,list,nav);
  const stamp=t=>new Date(t*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
  let current=1, generation=0, previous='';
  async function load(page=1, quiet=false) {
    const turn=++generation;
    prev.disabled=next.disabled=reload.disabled=true;
    if (!quiet) status.textContent='正在读取…';
    try {
      const res=await fetch('/api/my-feedback',{body:JSON.stringify({page}),signal:AbortSignal.timeout(10000)});
      if (!res.ok) throw Error();
      const data=await res.json();
      if (turn!==generation || !dialog.open) return;
      const signature=JSON.stringify(data);
      if (signature!==previous) {
        previous=signature;
        list.replaceChildren(...data.items.map(item=>{
          const entry=document.createElement('details');
          entry.append(node('summary',stamp(item.updated)+' · '+item.status),node('p',item.body));
          for (const reply of item.replies)
            entry.append(node('p','回复 · '+stamp(reply.sent)+'\n'+reply.body));
          if (item.closed) entry.append(node('p','结单于 '+stamp(item.closed)));
          return entry;
        }));
      }
      current=data.page;
      status.textContent=!data.items.length?'还没有提交过意见。':data.pages>1?'第 '+current+' / '+data.pages+' 页':'';
      prev.hidden=next.hidden=data.pages===1;
      prev.disabled=current===1;
      next.disabled=current===data.pages;
    } catch {
      if (turn===generation) status.textContent='读取失败，请刷新重试。';
    } finally { if (turn===generation) reload.disabled=false; }
  }
  prev.onclick=()=>load(current-1);
  next.onclick=()=>load(current+1);
  reload.onclick=()=>load(current);
  new MutationObserver(()=>{if (dialog.open) load(); else generation++;}).observe(dialog,{attributes:true,attributeFilter:['open']});
  new MutationObserver(()=>{
    if (dialog.open && !form.querySelector('textarea').value && document.getElementById('feedback-status').textContent.includes('已提交')) load();
  }).observe(document.getElementById('feedback-status'),{childList:true,subtree:true,characterData:true});
  setInterval(()=>{if (dialog.open && !document.hidden && !reload.disabled) load(current,true);},30000);
});
