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
  const intent=teaIntent;
  if (intent && /\/api\/(replays|solo\/watch|tea-notes|duel-gallery|training)\b/.test(path)) teaIntent='';
  teaPending.set(id,resolve);
  options.signal?.addEventListener('abort',()=>{teaPending.delete(id);reject(options.signal.reason);},{once:true});
  teaPort.port1.postMessage({id,request:{path,body,intent}});
});
window.parent.postMessage({ready:window.__teaNonce},'*',[teaPort.port2]);

// Keep the original form and submission handler. Own history uses a separate
// account-scoped read, never the household board or a staff route.
document.addEventListener('DOMContentLoaded',()=>{
  const dialog=document.getElementById('feedback-dialog');
  const form=document.getElementById('feedback-form');
  document.getElementById('feedback-open').textContent='意见簿';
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
            entry.append(node('p',(teaPreview?'试玩总管答复 · ':'作者答复 · ')+stamp(reply.sent)+'\n'+reply.body));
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
