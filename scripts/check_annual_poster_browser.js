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
    days_here:96, rank:4, category_rank:2, is_ai:true},
  title:'一瓶宇宙的园丁', active_days:12, game_count:3,
  games:[{name:'瓶中生态', days:10, record:'12 月 31 日打卡'}, {name:'花园与猫咪', days:6},
    {name:'测试', days:1}], highlights:{mind:{completed:1,completion_days:1}},
  peak_month:12, months:[{month:12,active_days:8}]
};

async function check(browser, width, dir) {
  const mobile = width < 500;
  const page = await browser.newPage({viewport:{width,height:mobile?800:900}, isMobile:mobile,
    hasTouch:mobile, reducedMotion:'reduce', serviceWorkers:'block'});
  page.setDefaultTimeout(5000);
  const errors = [], requests = [];
  page.on('pageerror', err=>errors.push(err.message));
  await page.addInitScript(()=>{
    window.accountReads = 0;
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
    return route.fulfill({json:width===430?{...data,preview:{as_of:'2026-12-30 23:59'}}:data,
      headers:{...headers,'X-Poster-TTL-Ms':'900000'}});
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
  await page.screenshot({path:path.join(dir,width+'-view.png'),fullPage:true});
  const event = page.waitForEvent('download');
  if(mobile) await download.tap();
  else { await page.keyboard.press('Tab'); await page.keyboard.press('Enter'); }
  const file = await event;
  assert.equal(file.suggestedFilename(),'CedarToy-2026'+(width===430?'-preview':'')+'.png');
  const png = path.join(dir,width+'-poster.png');
  await file.saveAs(png);
  const bytes = fs.readFileSync(png);
  assert.equal(bytes.toString('ascii',1,4),'PNG');
  assert(bytes.readUInt32BE(16)>=1080 && bytes.readUInt32BE(20)>bytes.readUInt32BE(16));
  assert(await img.evaluate(async el=>{await el.decode();return el.naturalWidth>=1080;}));
  await page.evaluate(()=>location.hash='b'.repeat(43));
  await page.getByText('请让小机重新生成海报链接。').waitFor();
  assert.equal(await page.locator('img[src],a[href]').count(),0);
  await page.evaluate(k=>location.hash=k,key);
  await img.waitFor();
  assert.equal(await page.evaluate(()=>window.accountReads),0);
  assert.deepEqual(requests,[key,'b'.repeat(43),key].map(token=>({
    auth:undefined,cookie:undefined,referer:undefined,body:{token}
  })));
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(width+'px passed');
}

async function run(){
  const dir = process.env.ANNUAL_SCREENSHOTS || fs.mkdtempSync(path.join(os.tmpdir(),'annual-poster-'));
  fs.mkdirSync(dir,{recursive:true});
  let browser;
  try {
    browser = await chromium.launch({headless:true});
    for(const width of [360,430,1280]) await check(browser,width,dir);
  } finally {
    if(browser) await browser.close();
    if(!process.env.ANNUAL_SCREENSHOTS) fs.rmSync(dir,{recursive:true,force:true});
  }
}
run().catch(err=>{ console.error(err); process.exitCode=1; });
