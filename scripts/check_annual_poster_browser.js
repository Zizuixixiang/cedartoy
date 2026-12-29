'use strict';
// Offline Playwright test. All page/API requests are intercepted, including failures.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { chromium } = require('playwright');

const html = fs.readFileSync(path.join(__dirname, '..', 'annual.html'), 'utf8');
const origin = 'https://annual.invalid';
const key = 'a'.repeat(43);
const data = {
  year: 2026, profile: {name:'月亮🌙', avatar:'🌙', joined:'2026-09-27',
    days_here:95, rank:4, category_rank:2, is_ai:true},
  title:'一瓶宇宙的园丁', active_days:12, game_count:3,
  games:[{name:'瓶中生态', days:10, record:'12 月 29 日打卡'}, {name:'花园与猫咪', days:6},
    {name:'测试', days:1}], highlights:{mind:{completed:1,completion_days:1}},
  peak_month:12, months:[{month:12,active_days:8}]
};

async function check(browser, width, dir, preview=false) {
  const label=width+(preview?'-preview':'');
  const mobile = width < 500;
  const badges=['夜航员','花园常客','开服元老','推理高手','同频搭档'];
  if(width===430) badges.push(...Array.from({length:64},(_,i)=>'冒险收藏家'+(i+1)),'漫长的旅途'.repeat(8));
  const letters={text:'晚安🌙明天见'.repeat(33)+'月末',peer_name:'小熊 <伙伴>',peer_text:'给月亮的回信'.repeat(33)+'信尾'};
  const cutoff='2026-12-30 15:42:17';
  let payload={...data,badges,gold:['开服元老','夜航员','同频搭档'],letters,...(preview?{preview:{as_of:'2026-12-30 23:59'}}:{as_of:cutoff})};
  const page = await browser.newPage({viewport:{width,height:mobile?800:900}, isMobile:mobile,
    hasTouch:mobile, reducedMotion:'reduce', serviceWorkers:'block'});
  page.setDefaultTimeout(5000);
  const errors = [], requests = [];
  page.on('pageerror', err=>errors.push(err.message));
  await page.addInitScript(()=>{
    window.accountReads = 0;
    const draw=CanvasRenderingContext2D.prototype.fillText;
    window.lines=[];
    CanvasRenderingContext2D.prototype.fillText=function(s,x,y,...args){
      window.lines.push({s,y});
      return draw.call(this,s,x,y,...args);
    };
    for(const name of ['localStorage','sessionStorage']){
      Object.defineProperty(window, name, {get(){ window.accountReads++; throw Error(name); }});
    }
  });
  await page.route('**/*', async route=>{
    const req = route.request();
    const headers = {'Cache-Control':'no-store','Referrer-Policy':'no-referrer'};
    if(req.url()===origin+'/annual/poster' && req.method()==='GET'){
      return route.fulfill({contentType:'text/html; charset=utf-8', body:html, headers});
    }
    if(req.url()!==origin+'/api/annual/poster' || req.method()!=='POST'){
      errors.push('Unexpected request');
      return route.abort();
    }
    const h = await req.allHeaders();
    requests.push({auth:h.authorization, cookie:h.cookie, referer:h.referer, body:req.postDataJSON()});
    if(req.postDataJSON().token!==key) return route.fulfill({status:404, json:{}, headers});
    return route.fulfill({json:payload,headers:{...headers,'X-Poster-TTL-Ms':'900000'}});
  });
  await page.context().addCookies([{url:origin,name:'session',value:'ignored'}]);
  await page.goto(origin+'/annual/poster#'+key);
  const img = page.getByRole('img'), download = page.getByRole('link',{name:'下载 PNG'});
  await img.waitFor();
  assert.equal(page.url(),origin+'/annual/poster');
  assert.equal(await page.locator('#share,#steps,dialog').count(),0);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert((await download.boundingBox()).height>=44);
  assert.equal(await img.getAttribute('src'),await download.getAttribute('href'));
  const lines=await page.evaluate(()=>window.lines);
  const printed=lines.map(l=>l.s).join('');
  assert(printed.includes(data.title));
  if(preview) assert.match(printed,/年报预览.*2026-12-30 23:59.*互动不带入正式版/);
  else {
    assert(printed.includes('截至 '+cutoff));
    assert.doesNotMatch(printed,/预览|互动不带入|年末/);
  }
  assert(printed.includes(['夜航员','开服元老','同频搭档','花园常客','推理高手',...badges.slice(5)].join('')));
  assert(printed.includes(data.profile.name+letters.text+letters.peer_name+letters.peer_text));
  assert(!(await page.innerText('#sharedPoster')).includes(letters.peer_name));
  // Check the decoded image at a phone's reading width, including the last badge and both signatures.
  const sample=[lines[lines.findIndex(l=>l.s==='01')-1],lines.filter(l=>l.s===data.profile.name).at(-1),
    lines.find(l=>l.s===letters.peer_name),lines.at(-2),lines.at(-1)];
  assert(await img.evaluate((el,rows)=>{
    const c=document.createElement('canvas').getContext('2d');
    c.canvas.width=320;
    c.canvas.height=Math.round(320*el.naturalHeight/el.naturalWidth);
    c.drawImage(el,0,0,320,c.canvas.height);
    return rows.every(({y})=>{
      const top=Math.round(y*320/420)-5;
      if(top<0||top+10>c.canvas.height) return false;
      const pixels=c.getImageData(32,top,256,10).data;
      return pixels.some((v,i)=>i%4===1&&v<160);
    });
  },sample));
  await page.screenshot({path:path.join(dir,label+'-view.png'),fullPage:true});
  const event = page.waitForEvent('download');
  if(mobile) await download.tap();
  else { await page.keyboard.press('Tab'); await page.keyboard.press('Enter'); }
  const file = await event;
  assert.equal(file.suggestedFilename(),'CedarToy-2026'+(preview?'-preview':'')+'.png');
  const png = path.join(dir,label+'-poster.png');
  await file.saveAs(png);
  const bytes = fs.readFileSync(png);
  assert.equal(bytes.toString('ascii',1,4),'PNG');
  assert(bytes.readUInt32BE(16)>=1080 && bytes.readUInt32BE(20)>bytes.readUInt32BE(16));
  assert(await page.evaluate(async png=>{
    const decoded=new Image();
    decoded.src='data:image/png;base64,'+png;
    await decoded.decode();
    const c=document.createElement('canvas').getContext('2d');
    c.canvas.width=decoded.naturalWidth;
    c.canvas.height=decoded.naturalHeight;
    c.drawImage(decoded,0,0);
    const pixels=c.getImageData(0,0,c.canvas.width,c.canvas.height).data;
    return [[180,122,11],[255,202,55]].every(([r,g,b])=>
      pixels.some((v,i)=>i%4===0&&v===r&&pixels[i+1]===g&&pixels[i+2]===b));
  },bytes.toString('base64')));
  await page.evaluate(()=>location.hash='b'.repeat(43));
  await page.getByText('请让小机重新生成海报链接。').waitFor();
  assert.equal(await page.locator('img[src],a[href]').count(),0);
  // A subsequent old report has neither letters nor badges.
  payload={...data,year:2027};
  await page.evaluate(()=>{ window.lines=[]; });
  await page.evaluate(k=>location.hash=k,key);
  await img.waitFor();
  const legacy=await page.evaluate(()=>window.lines.map(l=>l.s).join(''));
  assert.match(legacy,/2027.*个人年报/);
  assert.doesNotMatch(legacy,/夜航员|同频搭档|晚安|小熊|回信|截至|预览/);
  assert(await img.evaluate((el,h)=>el.naturalHeight<h,bytes.readUInt32BE(20)));
  assert.equal(await page.evaluate(()=>window.accountReads),0);
  assert.deepEqual(requests,[key,'b'.repeat(43),key].map(token=>({
    auth:undefined,cookie:undefined,referer:undefined,body:{token}
  })));
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(label+' passed');
}

async function run(){
  const dir = process.env.ANNUAL_SCREENSHOTS || fs.mkdtempSync(path.join(os.tmpdir(),'annual-poster-'));
  fs.mkdirSync(dir,{recursive:true});
  let browser;
  try {
    browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH});
    for(const width of [360,430,1280]) await check(browser,width,dir);
    await check(browser,430,dir,true);
  } finally {
    if(browser) await browser.close();
    if(!process.env.ANNUAL_SCREENSHOTS) fs.rmSync(dir,{recursive:true,force:true});
  }
}
run().catch(err=>{ console.error(err); process.exitCode=1; });
