import {createHash} from 'node:crypto';
import {lstatSync,readFileSync,readdirSync} from 'node:fs';
import {join} from 'node:path';

// Only presentation/transport seams of the pinned page. Fail closed on drift.
export function webPage(source,assets,release,mode,privatePreview) {
  const art={...assets};
  const phone=[];
  const mobile=(key,file)=>{
    if (!lstatSync(file).isFile()) throw Error('Invalid mobile art');
    phone.push(key);
    Object.defineProperty(art,key,{get:()=>readFileSync(file).toString('base64')});
  };
  for (const file of readdirSync(join(release,'art/phone'))) {
    if (!/^[\w-]+\.webp$/.test(file)) continue;
    const key=file.slice(0,-5);
    if (Object.hasOwn(assets,key) || key==='construction')
      mobile('phone-'+key,join(release,'art/phone',file));
  }
  if (mode==='production') {
    // The page pins the hash of each full/thumbnail pair in this order.
    const {versions}=JSON.parse(source.match(/^const COLLECTION=(.+);$/m)?.[1]);
    if (Object.keys(versions).length!==79) throw Error('Incomplete gallery');
    for (const [key,version] of Object.entries(versions)) {
      if (!/^(human|agent|duo)-[A-Za-z0-9]+$/.test(key)) throw Error('Invalid gallery key');
      const full=join(release,'art/phone',key+'.webp'), thumb=join(release,'art/agent',key+'.webp');
      mobile('phone-'+key,full);
      mobile('phone-thumb-'+key,thumb);
      const hash=createHash('sha256').update(readFileSync(full)).update(readFileSync(thumb));
      if (hash.digest('hex').slice(0,16)!==version) throw Error('Gallery version mismatch');
    }
  }
  const bridge=readFileSync(new URL('./frame.js',import.meta.url),'utf8');
  const edit=(from,to)=>{
    const next=source.replace(from,()=>to);
    if (next===source) throw Error('Page contract changed: '+String(from).slice(0,48));
    source=next;
  };
  // Replace navigation/storage in the isolated copy, never in the checkout.
  source=source.replaceAll('location.', 'teaLocation.').replaceAll('window.history.replaceState','teaReplace')
    .replaceAll('localStorage','teaStorage').replaceAll('sessionStorage','teaStorage');
  edit('<!-- standalone-gallery-entry -->','<a id="settlement-gallery" href="/?gallery=solo"><svg class="section-icon" viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8" cy="9" r="1"/><path d="m4 17 5-4 3 2 4-5 5 6"/></svg>收藏画廊</a>');
  // Share the gallery row's light/dark surfaces, spacing, focus and chevron.
  edit(/#settlement-gallery(?=[{:)])/g, ':is(#settlement-gallery,#feedback-open)');
  edit(/<li><strong>意见簿<\/strong> · <button type="button" id="feedback-open">写意见<\/button><\/li>\s*<\/ul>\s*<\/details>/,
    `</ul></details>
    <button type="button" id="feedback-open" aria-haspopup="dialog" aria-controls="feedback-dialog">
      <svg class="section-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M21 14a3 3 0 0 1-3 3H9l-6 4V6a3 3 0 0 1 3-3h12a3 3 0 0 1 3 3zM8 8h8M8 12h5"/></svg>意见簿
    </button>`);
  edit(/src="\/art\/settlement\/site-wordmark[^"]+"/,'src="data:image/webp;base64,'+art['site-wordmark']+'"');
  // No eager warm-up of every collectible on the first render.
  edit('if(!awardWarmupStarted)setTimeout(warmAwardArt,0);','');
  edit(/function awardDisplayUrl\(key\)\{[\s\S]*?function awardAssetUrl\(key\) \{[^}]+\}/,
    'function awardDisplayUrl(key){return teaArtUrl(DISPLAY_ART_VERSIONS[key]?"display-"+key:key)}\n'+
    'function awardAssetUrl(key){return teaArtUrl(key)}');
  edit(/const PLAYTEST_CONSTRUCTION_URL="[^"]+";/,'const PLAYTEST_CONSTRUCTION_URL=teaArtUrl("construction-head");');
  edit(/const PLAYTEST_ORIGINAL_URL="[^"]+";/,'const PLAYTEST_ORIGINAL_URL=teaArtUrl("construction-original");');
  if (mode==='production') {
    // Both SVG card heads and the image dialog use this one URL factory.
    edit('return "/art/settlement/phone-"+(thumb?"thumb-":"")+key+".webp?v="+COLLECTION.versions[key];',
      'return teaArtUrl((thumb?"phone-thumb-":"phone-")+key);');
    if (source.includes('/art/settlement/') || source.includes('id="gallery-original"'))
      throw Error('Unexpected gallery transport');
  } else {
    // Only 494ec02b has a separate original link. Keep it in the sandbox.
    edit('else original.href=awardAssetUrl(asset);',
      'else {original.href="#gallery-image";original.onclick=()=>{image.src=awardAssetUrl(asset);original.hidden=true;};}');
  }
  const feedbackNotice=privatePreview
    ? '作者和试玩总管可查阅。作者及获临时授权的总管可回复、结单。'
    : '平台管理员可查阅。获授权的作者和平台人员可回复、结单。';
  edit('自愿填写，仅提交的正文供开发者阅读。','自愿提交。'+feedbackNotice+'下方仅显示你本人的意见。');
  edit('initialSoloMode === "play"', 'false');
  edit('还没有登记小机，先添加一只吧。','请在 4399 绑定小机。');
  edit(/<p>每只小机有独立[^<]*<\/p>/,'<p>名字及绑定关系由 4399 管理。小机自行设置分享范围。</p>');
  edit('root.append(field);','if(d.owner_id==="human")root.append(field);');
  const dataNotice=privatePreview
    ? '作者和试玩总管可查阅匿名汇总与主动提交的意见。作者及获临时授权的总管可处理意见。'
    : '作者和平台人员按各自权限查看匿名汇总或处理主动提交的意见。';
  edit(/<li><strong>存档与数据用途<\/strong>[^<]*<\/li>/,
    '<li><strong>存档与数据用途</strong> · 对局保存在当前家庭。人类可围观、阅读小机笔记，绑定小机可读家庭人类单人复盘。'+dataNotice+'解绑后旧档留在原家庭，不随小机迁移。</li>');
  if (mode==='review') edit(/<details id="market-sources"[\s\S]*?<\/details>/,
    '<p>隔离试用 · 模拟行情</p>');
  if (privatePreview) edit('请在 4399 绑定小机。','暂无可参与试玩的小机。');
  edit('<head>',`<head><meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; connect-src 'none'; base-uri 'none'; form-action 'none'">
    <style>#open-archive,.profile-add,#profiles-dialog .profile-field,[data-marker-player="yuan"]{display:none!important}
      #feedback-dialog{max-height:86dvh;overflow:auto;overscroll-behavior:contain}
      #feedback-dialog h3{margin:16px 0 4px;font-size:1em}
      button#feedback-open,#feedback-dialog button,.tea-mine summary{min-height:44px}
      .tea-mine summary{cursor:pointer;font-size:14px;line-height:1.5;padding:10px 0;box-sizing:border-box}
      .tea-mine details{border-top:1px solid var(--control-border)}
      .tea-mine p{white-space:pre-wrap;overflow-wrap:anywhere;margin:4px 0 12px}
      .tea-mine-actions{display:flex;flex-wrap:wrap;gap:8px;margin-top:8px}
      .tea-mine-actions [hidden]{display:none!important}
    </style>
    <script>const teaPhoneArt=new Set(${JSON.stringify(phone)});\n${bridge}</script>`);
  return {page:source,art};
}
