'use strict';
// Requires an existing Playwright/Chromium installation. No live services or accounts.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {chromium}=require('playwright');
const preview=process.argv.includes('--preview');
const root=path.resolve(__dirname,'..');
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'annual-browser-'));
const dir=process.env.ANNUAL_SCREENSHOTS||tmp;
fs.mkdirSync(dir,{recursive:true});
const service=spawn('python3',['-Bu','-c',`
from http.server import ThreadingHTTPServer
import json, sys, threading
from tests_toy.test_annual import AnnualTests, server, annual, datetime, from_bj, stats
case=AnnualTests()
try:
    case.setUp()
    case.main_games()
    preview = sys.argv[1]=='preview'
    if preview:
        case.prepare_preview()
    else:
        case.publish()
    p=case.mcp(30,'report')['partners'][0]['pair']
    case.mcp(30,'submit',text="星光和软糖🌟回忆里的你"*18+"晚安",revision=0,confirm=True,year=2026,pair=p)
    case.mcp(30,'choose',favorite='eco',year=2026,pair=p)
    if not preview:
        end=from_bj('2028-01-01')
        case.collect(end-60,end)
        case.generate(2027,end)
        annual.datetime.now.return_value=datetime.fromtimestamp(end,stats.BJ)
    httpd=ThreadingHTTPServer(('127.0.0.1',0),server.CedarToyHandler)
    print(json.dumps([httpd.server_port,case.tokens]))
    threading.Thread(target=httpd.serve_forever,daemon=True).start()
    if sys.stdin.readline().strip() == 'rollover' and preview:
        end=from_bj('2027-01-01')
        case.collect(case.cutoff,end)
        case.generate(2026,end)
        annual.datetime.now.return_value=datetime.fromtimestamp(end,stats.BJ)
        print('published')
        sys.stdin.readline()
    httpd.shutdown()
finally:
    case.doCleanups()
`,preview?'preview':'formal'],{cwd:root,env:{...process.env,TURTLE_SOUP_DB:tmp+'/a.db',SESSIONS_DB:tmp+'/s.db',STATISTICS_DB:tmp+'/stats.db'}});
let stderr='',browser;
service.stderr.on('data',s=>stderr+=s);
const exited=new Promise(resolve=>service.once('exit',resolve));
async function check(){
  const [port,tokens]=await new Promise((resolve,reject)=>{
    service.stdout.once('data',s=>resolve(JSON.parse(s)));
    service.once('exit',()=>reject(Error(stderr)));
  });
  const origin='http://127.0.0.1:'+port;
  browser=await chromium.launch({headless:true,...(process.env.CHROMIUM_PATH?{executablePath:process.env.CHROMIUM_PATH}:{})});
  for(const width of [360,430,1280]){
    const ctx=await browser.newContext({viewport:{width,height:width===360?740:900},hasTouch:width<500,isMobile:width<500,reducedMotion:'reduce'});
    const page=await ctx.newPage(),errors=[];
    if(preview&&width===1280) await page.clock.install();
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(token=>{if(!localStorage.cedartoy_token)localStorage.cedartoy_token=token;},tokens[21]);
    await page.route('**/*',route=>{
      const u=new URL(route.request().url());
      if(u.origin!==origin) return route.abort();
      if(['/annual','/api/annual'].includes(u.pathname)) return route.continue();
      if(u.pathname==='/') return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(root,'index.html'))});
      if(u.pathname==='/api/auth/me') return route.fulfill({json:{user:{id:21,username:'小熊',is_ai:false},bindings:[]}});
      if(u.pathname==='/api/auth/avatar') return route.fulfill({json:{supported:true,type:'emoji'}});
      return route.fulfill({json:{}});
    });
    await page.addInitScript(()=>{
      const draw=CanvasRenderingContext2D.prototype.fillText;
      window.printed=[];
      CanvasRenderingContext2D.prototype.fillText=function(str,...args){
        if(this.canvas.width>=1080) window.printed.push(str);
        return draw.call(this,str,...args);
      };
    });
    const click=s=>page.locator(s).click();
    async function shot(name){
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
      await page.screenshot({path:path.join(dir,width+'-'+name+'.png'),fullPage:true});
    }
    async function download(name){
      await click('#export');
      await page.waitForSelector('#poster[open] img');
      await page.locator('#picture').evaluate(img=>img.decode());
      const event=page.waitForEvent('download');
      await click('#download');
      const p=path.join(dir,width+'-'+name+'.png');
      await (await event).saveAs(p);
      const buf=fs.readFileSync(p);
      assert.equal(buf.toString('ascii',1,4),'PNG');
      assert(buf.readUInt32BE(16)>=1080&&buf.readUInt32BE(20)>buf.readUInt32BE(16));
      await click('#close');
      return buf;
    }
    await page.goto(origin);
    await click('[data-bottom-action="mine"]');
    await page.waitForSelector('#mineAnnual');
    await shot('mine');
    await click('#mineAnnual');
    await page.waitForSelector('.avatar');
    if(preview){
      assert.equal(await page.locator('#year').isVisible(),false);
      assert.equal(await page.locator('#partner option').count(),1);
      assert.match(await page.innerText('#preview'),/预览.*12.30 23:59.*互动不带入正式版/);
      assert(!((await page.innerText('body')).includes('年末')));
    }else{
      assert.equal(await page.locator('#preview').isVisible(),false);
      assert.equal(await page.inputValue('#year'),'2027');
      await page.selectOption('#year','2026');
      await page.waitForSelector('.avatar');
    }
    await shot('intro');
    const plain=await download('plain');
    if(width===360){
      const cdp=await ctx.newCDPSession(page);
      for(const [type,x] of [['touchStart',300],['touchMove',176],['touchEnd',0]]) {
        await cdp.send('Input.dispatchTouchEvent',{type,touchPoints:x?[{x,y:380}]:[]});
      }
    }else await page.keyboard.press('ArrowRight');
    await page.waitForSelector('.game');
    assert.equal(await page.locator('.game').count(),3);
    const expected=preview?['最长连续 3 天来花园','最长连续 3 天到访池塘','年内完赛 2 局 · 胜 1 局']:
      ['最长连续 4 天来花园','最长连续 4 天到访池塘','年内完赛 3 局 · 胜 2 局'];
    assert.deepEqual(await page.locator('.game small').allTextContents(),expected);
    const painted=await page.evaluate(()=>window.printed);
    if(preview) {
      assert.match(painted.join(''),/年报预览.*2026-12-30 23:59.*互动不带入正式版/);
      assert(!painted.join('').includes('年末'));
    }
    assert(expected.every(line=>painted.includes(line)));
    assert(!painted.join('').includes('星光和软糖'));
    await shot('games');
    await click('#next');
    await page.waitForSelector('.title');
    if(width===360){
      await page.selectOption('#favorite','eco');
      await click('#choose');
    }
    await page.getByText(/选到一起了/).waitFor();
    await shot('choice');
    await click('#next');
    if(width===360){
      await page.waitForSelector('#text');
      assert.equal(await page.locator('#include').isVisible(),false);
      assert(!((await page.locator('body').innerText()).includes('星光和软糖')));
      await page.fill('#text','熊'.repeat(201));
      assert(await page.isDisabled('#submit'));
      await page.fill('#text','把今天放进口袋🐻'.repeat(25));
      await shot('writing');
      await page.route('**/api/annual',r=>r.abort(),{times:1});
      await click('#save');
      await page.getByText(/连接暂时中断/).waitFor();
      assert.equal(await page.inputValue('#text'),'把今天放进口袋🐻'.repeat(25));
      await click('#save');
      await page.getByText(/草稿已保存/).waitFor();
      await click('#submit');
    }
    await page.waitForSelector('.letter.peer');
    assert.equal(await page.locator('.letter p').evaluateAll(ns=>ns.every(n=>Array.from(n.textContent).length===200)),true);
    await shot('letters');
    assert.deepEqual(await download('default'),plain);
    await page.check('#include');
    assert(!(await download('both')).equals(plain));
    if(preview){
      if(width===1280){
        await page.check('#include');
        await click('#export');
        await page.waitForSelector('#poster[open] img');
        const ready=new Promise((resolve,reject)=>{
          service.stdout.once('data',resolve);
          service.once('exit',()=>reject(Error(stderr)));
        });
        service.stdin.write('rollover\n');
        await ready;
        await page.clock.fastForward(86432000);
        await page.waitForSelector('.avatar');
        assert.equal(await page.locator('.metric').textContent(),'到年末，已相识96天');
        assert.equal(await page.locator('#poster[open],#picture[src],.letter').count(),0);
        assert.equal(await page.locator('#preview').isVisible(),false);
      }else{
        await page.evaluate(t=>{localStorage.cedartoy_token=t;},tokens[16]);
        await page.reload();
        await page.getByText(/零点开放/).waitFor();
        assert.equal(await page.locator('#preview,#share,.letter').evaluateAll(ns=>ns.every(n=>!n.offsetHeight)),true);
      }
      assert.deepEqual(errors,[]);
      await ctx.close();
      console.log(width+'px preview passed');
      continue;
    }
    await page.selectOption('#partner',{index:1});
    await page.waitForSelector('#text');
    assert.equal(await page.inputValue('#text'),'');
    assert.equal(await page.locator('#include').isVisible(),false);
    assert.equal(await page.locator('.letter').count(),0);
    await click('#prev');
    await page.waitForSelector('#choose');
    await shot('other');
    await page.selectOption('#partner',{index:2});
    await page.getByText(/今年无法互选最爱/).waitFor();
    assert.equal(await page.locator('#choose,#favorite').count(),0);
    assert(!((await page.locator('body').innerText()).includes('选到一起了')));
    await shot('unavailable');
    await click('#next');
    await page.waitForSelector('#text');
    assert.equal(await page.inputValue('#text'),'');
    await page.fill('#text','今年也可以寄信');
    assert.equal(await page.isEnabled('#submit'),true);
    await page.selectOption('#partner',{index:0});
    await page.waitForSelector('.letter.peer');
    assert.equal(await page.locator('#include').isChecked(),false);
    await page.selectOption('#year','2027');
    await page.waitForSelector('.avatar');
    for(let i=1;i<5 && await page.locator('#next').isVisible();i++) await click('#next');
    assert.equal(await page.locator('#next').isVisible(),false);
    await page.waitForSelector('#text');
    assert.equal(await page.inputValue('#text'),'');
    assert.equal(await page.locator('#include').isVisible(),false);
    await page.evaluate(t=>{localStorage.cedartoy_token=t;},tokens[16]);
    await page.reload();
    await page.waitForSelector('.avatar');
    assert.equal(await page.locator('nav').isVisible(),false);
    await page.selectOption('#year','2026');
    await page.waitForSelector('.avatar');
    await shot('empty');
    await download('empty-poster');
    assert.deepEqual(errors,[]);
    await ctx.close();
    console.log(width+'px passed');
  }
}
check().catch(e=>{console.error(e,stderr.slice(-1200));process.exitCode=1;}).finally(async()=>{
  if(browser) await browser.close();
  service.stdin.end();
  await exited;
  fs.rmSync(tmp,{recursive:true,force:true});
});
