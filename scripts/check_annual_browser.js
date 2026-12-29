'use strict';
// Requires an existing Playwright/Chromium installation. No live services or accounts.
const assert=require('node:assert/strict');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {spawn}=require('node:child_process');
const {chromium}=require('playwright');
const preview=process.argv.includes('--preview');
const entries=process.argv.includes('--entries');
const early=process.argv.includes('--early');
const cutoff='2026-12-30 15:42:17';
const root=path.resolve(__dirname,'..');
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'annual-browser-'));
const dir=process.env.ANNUAL_SCREENSHOTS||tmp;
fs.mkdirSync(dir,{recursive:true});
const service=spawn('python3',['-Bu','-c',`
from http.server import ThreadingHTTPServer
import json, sqlite3, sys, threading
from tests_toy.test_annual import AnnualTests, server, annual, datetime, from_bj, stats, START, END
case=AnnualTests()
try:
    case.setUp()
    case.main_games()
    case.soup_players()
    with sqlite3.connect(case.accounts) as db:
        db.execute("UPDATE toy_users SET created_at='2026-01-01 00:00:00' WHERE id=21")
    with sqlite3.connect(case.sessions) as db:
        db.executemany("INSERT INTO game_activity_events VALUES(?,?,'21','human','play')",
            [(from_bj("2026-"+d+" 12:00:00"),game) for game,dates in (
              ("garden_cat",["09-30","10-01","10-02","10-07","10-08"]),
              ("eco",["10-05","10-09","10-10"]),("duel",["11-04"])) for d in dates])
    case.collect(START,END-7*86400)
    preview = sys.argv[1]=='preview'
    if preview:
        case.prepare_preview()
        case.add_preview_machines()
        from scripts import annual_soup
        backup=case.root/'early.db'
        with sqlite3.connect(case.accounts) as db:
            db.execute("UPDATE players SET created_at='2026-01-01 00:00:00' WHERE id=5")
            db.commit()
            with sqlite3.connect(backup) as src:
                db.backup(src)
                src.execute("CREATE TABLE rooms(id PRIMARY KEY,created_by,created_at)")
                src.execute("CREATE TABLE game_logs(room_id,player_id,type,content,created_at)")
                src.executemany("INSERT INTO game_logs VALUES('a',5,'ask','',?)",
                                [(f'2026-01-{d:02} 14:00:00',) for d in (1,3,5,7,9,11)])
                src.executemany("INSERT INTO rooms VALUES(?,5,?)",
                                [(d,f'2026-02-{d:02} 14:00:00') for d in (2,4,6,8)])
                src.execute("INSERT INTO game_logs SELECT id,5,'system','游戏开始',created_at FROM rooms")
        annual_soup.extract(case.accounts,[backup],case.key,annual_soup.DEFAULT)
        case.build_preview(refresh=True,expand_bindings=True)
    else:
        with sqlite3.connect(case.accounts) as db:
            db.execute("ALTER TABLE user_bindings ADD COLUMN created_at TEXT")
            db.execute("UPDATE user_bindings SET created_at='2026-10-01 12:00:00'")
        case.publish()
    p=case.mcp(30,'report')['partners'][0]['pair']
    case.mcp(30,'submit',text="星光和软糖🌟回忆里的你"*18+"晚安",revision=0,confirm=True,year=2026,pair=p)
    case.mcp(30,'choose',favorite='market',year=2026,pair=p)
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
    const start=early||preview?'2026-12-30T23:59:30+08:00':entries?'2027-12-31T23:59:45+08:00':'2028-01-01T00:00:00+08:00';
    await page.clock.install({time:new Date(start)});
    let annualRequests=0,historyRequests=0;
    page.setDefaultTimeout(6000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(token=>{if(!localStorage.cedartoy_token)localStorage.cedartoy_token=token;},tokens[21]);
    const user={id:21,username:'小熊',is_ai:false};
    let annualOpen=early||undefined,unread=early;
    let annualYears={years:[2026],pending:null,as_of:cutoff};
    await page.route('**/*',async route=>{
      const u=new URL(route.request().url());
      if(u.origin!==origin) return route.abort();
      if(u.pathname==='/api/annual'){
        annualRequests++;
        if(early){
          const {action}=route.request().postDataJSON();
          if(action==='years') return route.fulfill({json:annualYears});
          if(action==='report'&&annualYears.pending) return route.fulfill({status:404,json:{error:'尚未在册'}});
          if(action==='report'&&annualYears.as_of){
            const response=await route.fetch(),data=await response.json();
            data.profile.days_here=364;
            return route.fulfill({response,json:{...data,as_of:cutoff}});
          }
        }
      }
      if(['/annual','/api/annual'].includes(u.pathname)) return route.continue();
      if(u.pathname==='/api/auth/history'){
        historyRequests++;
        return route.fulfill({json:{self:{username:'小熊',saves:{eco:{slots:[{slot:1,day:3}]}},
          deeptalk_history:{total:1,rounds:[{title:'日常',human_name:'小熊',ai_name:'月亮',status:'complete'}]},
          duel_history:{total:1,matches:[{game_type:'gomoku',outcome:'win',opponents:['月亮']}]}},
          machines:[{username:'月亮',saves:{}}]}});
      }
      if(u.pathname==='/') return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(root,'index.html'))});
      if(u.pathname==='/api/auth/me') return route.fulfill({json:{user,bindings:[],annual_preview:preview,annual_open:annualOpen}});
      if(early && ['/api/auth/login','/api/auth/register'].includes(u.pathname)) return route.fulfill({json:{user,token:tokens[21]}});
      if(early && u.pathname==='/api/announcements'){
        const notice={id:'annual_2026_20270101',title:'2026 年度报告',type:'notice',unread,
          content:'这一年的足迹和寄语都在这里。\n'.repeat(45)+'MCP account(action="annual",pair="'+'abcdef'.repeat(28)+'")'};
        const other={...notice,id:notice.id+'_other',title:'其他通知',content:'普通通知'};
        return route.fulfill({json:{authenticated:true,unread_count:unread?2:0,announcements:[other,notice]}});
      }
      if(early && u.pathname==='/api/announcements/read') unread=false;
      if(u.pathname==='/api/auth/favorites') return route.fulfill({json:{self:{games:[]}}});
      if(u.pathname==='/api/auth/avatar') return route.fulfill({json:{supported:true,type:'emoji'}});
      return route.fulfill({json:{}});
    });
    await page.addInitScript(()=>{
      const draw=CanvasRenderingContext2D.prototype.fillText;
      window.printed=[];
      CanvasRenderingContext2D.prototype.fillText=function(str,...args){
        if(this.canvas.width>=1080) {
          window.printed.push(str);
          if(str==='全站第') window.rankRuns=[];
          if(window.rankRuns?.length<6) {
            const [x,y]=args;
            window.rankRuns.push({str,x,y,end:x+this.measureText(str).width,font:this.font,
              color:this.fillStyle,scale:this.getTransform().a});
          }
        }
        return draw.call(this,str,...args);
      };
    });
    const click=s=>page.locator(s).click();
    const steps=page.locator('#steps');
    const step=name=>steps.getByRole('button',{name,exact:true});
    async function jump(name){
      if(width<500) await step(name).tap({position:{x:6,y:6}});
      else await step(name).click();
      assert.deepEqual(await steps.locator('[aria-current="page"]').allTextContents(),[name]);
    }
    async function shot(name){
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name);
      await page.screenshot({path:path.join(dir,width+'-'+name+'.png'),fullPage:true});
    }
    async function download(name){
      await page.evaluate(()=>{ window.printed=[]; window.rankRuns=null; });
      await click('#export');
      await page.waitForSelector('#poster[open] img');
      await page.locator('#picture').evaluate(img=>img.decode());
      if(name==='ranks'||name==='badges-only-poster') await shot(name+'-preview');
      const event=page.waitForEvent('download');
      await click('#download');
      const p=path.join(dir,width+'-'+name+'.png');
      await (await event).saveAs(p);
      const buf=fs.readFileSync(p);
      assert.equal(buf.toString('ascii',1,4),'PNG');
      assert(buf.readUInt32BE(16)>=1080&&buf.readUInt32BE(20)>buf.readUInt32BE(16));
      assert.doesNotMatch(await page.evaluate(()=>window.printed.join('')),/在册注册顺序/);
      await click('#close');
      return buf;
    }
    async function checkRanks(buf,rank,category,ai){
      const runs=await page.evaluate(()=>window.rankRuns);
      assert.deepEqual(runs.map(r=>r.str),['全站第',String(rank),'位',ai?'小机第':'人类第',String(category),'位']);
      assert(runs[0].x>=38 && runs[5].end<=382 && Math.abs(runs[0].x+runs[5].end-420)<1);
      for(const [i,r] of runs.entries()){
        assert.equal(r.y,runs[0].y);
        if(i) assert(r.x-runs[i-1].end>=(i===3?20:4));
        if(i===1||i===4){
          assert.match(r.font,/^[89]00 2\dpx/);
          assert.equal(r.color,'#694c87');
        }else assert.equal(r.color,'#70607f');
      }
      // Decode the downloaded file and check that both numbers and the gold artwork made it into the raster.
      assert(await page.evaluate(async ({png,runs})=>{
        const img=new Image();
        img.src='data:image/png;base64,'+png;
        await img.decode();
        const c=document.createElement('canvas').getContext('2d');
        c.canvas.width=img.width;
        c.canvas.height=img.height;
        c.drawImage(img,0,0);
        const pixels=c.getImageData(0,0,img.width,img.height).data;
        for(const [r,g,b] of [[180,122,11],[255,202,55]]){
          if(!pixels.some((v,i)=>i%4===0&&v===r&&pixels[i+1]===g&&pixels[i+2]===b)) return false;
        }
        return [runs[1],runs[4]].every(({x,y,end,scale})=>{
          const {data}=c.getImageData(x*scale,(y-14)*scale,(end-x)*scale,28*scale);
          return data.some((v,i)=>i%4===0&&v===105&&data[i+1]===76&&data[i+2]===135);
        });
      },{png:buf.toString('base64'),runs}));
    }
    await page.goto(origin);
    if(early){
      const mine='[data-bottom-action="mine"]';
      const button=page.getByRole('button',{name:'查看我的年度报告',exact:true});
      const list=page.locator('#announcementList');
      const close=page.locator('#announcementModal [data-close-modal]');
      const viewport=page.viewportSize();
      const annual='[data-announcement-toggle="annual_2026_20270101"]';
      const other='[data-announcement-toggle="annual_2026_20270101_other"]';
      for(const mode of ['popup','bell']){
        if(mode==='bell'){
          await page.goto(origin);
          await page.waitForSelector('#authArea .username-text');
          await click(mine);
          assert.equal(await page.getAttribute('#mineAnnual','href'),'/annual');
          await page.keyboard.press('Escape');
          // Exercise preformatted commands too, without loading the Markdown CDN.
          await page.evaluate(()=>{ window.marked={parse:s=>'<pre><code>'+s+'</code></pre>'}; });
          await click('#notificationBell');
          await page.waitForSelector(annual);
          assert.equal(await button.count(),0);
          await click(annual);
          await button.waitFor();
          await click(annual);
          assert.equal(await button.count(),0);
          await click(annual);
          await click(other);
          assert.equal(await button.count(),0);
          await click(annual);
          await close.click();
          assert(await list.isHidden());
          await click('#notificationBell');
          await page.waitForSelector(annual);
          assert.equal(await button.count(),0);
          await click(annual);
        }
        await button.waitFor();
        assert.equal(await page.locator('#announcementModal .announcement-annual').count(),1);
        assert.equal(await list.locator('.announcement-annual').count(),0);
        for(const height of [viewport.height,500]){
          await page.setViewportSize({width,height});
          assert(await list.evaluate(el=>el.scrollHeight>el.clientHeight && el.scrollTop===0));
          assert(await page.locator('#announcementList,.announcement-body:visible,.announcement-content:visible,.announcement-content pre:visible')
            .evaluateAll(nodes=>nodes.every(n=>n.scrollWidth<=n.clientWidth)));
          const a=await button.boundingBox(),c=await close.boundingBox(),r=await list.boundingBox();
          assert(a.height>=44 && a.height===c.height && a.y===c.y);
          assert(a.x>=0 && a.x+a.width<c.x && c.x+c.width<=width && a.y+a.height<=height);
          assert(r.y+r.height<=a.y && await button.evaluate(el=>el.parentElement.matches('.modal-actions')));
          await shot(height===500?mode+'-short':mode);
        }
        if(mode==='bell'){
          const before=await button.boundingBox();
          await list.evaluate(el=>{el.scrollTop=el.scrollHeight;});
          assert(await list.evaluate(el=>el.scrollTop>0 && !window.scrollY));
          assert.deepEqual(await button.boundingBox(),before);
          await list.evaluate(el=>{el.scrollTop=0;});
        }
        // Hit the visible target directly, without Playwright scrolling it into view.
        const {x,y,width:w,height:h}=await button.boundingBox();
        if(width<500) await page.touchscreen.tap(x+w/2,y+h/2);
        else await button.press('Enter');
        await page.waitForURL(origin+'/annual');
        await page.setViewportSize(viewport);
        await page.waitForSelector('.avatar');
        assert.equal(page.url(),origin+'/annual');
        assert.equal(await page.innerText('#asOf'),'截至 '+cutoff);
        assert.doesNotMatch(await page.innerText('body'),/预览|互动不带入|年末/);
        if(mode==='popup'){
          await shot('early');
          await jump('寄语');
          await page.waitForSelector('textarea');
          await download('early-poster');
          const printed=await page.evaluate(()=>window.printed.join(''));
          assert(printed.includes('截至 '+cutoff));
          assert.doesNotMatch(printed,/预览|互动不带入|年末|星光和软糖/);
        }
      }
      annualOpen=undefined;
      await page.goto(origin);
      await page.waitForSelector('#authArea .username-text');
      await click(mine);
      assert.equal(await page.locator('#mineAnnual').count(),0);
      annualOpen='true';
      await page.evaluate(()=>loadMe());
      assert.equal(await page.locator('#mineAnnual').count(),0);
      annualOpen=true;
      for(const register of [false,true]){
        await click('#mineLogout');
        await page.keyboard.press('Escape');
        await click(mine);
        if(register) await click('#loginModeRegister');
        await page.fill('#loginUser','TestHuman');
        await page.fill('#loginPass','fixture-password');
        if(register) await page.fill('#loginConfirmPass','fixture-password');
        await click('#loginSubmit');
        await page.waitForSelector('#authArea .username-text');
        await click(mine);
        await page.waitForSelector('#mineAnnual');
      }
      // Joined after the early cutoff. The batch still carries as_of during settlement.
      annualYears={years:[],pending:null,as_of:cutoff};
      const before=annualRequests;
      await click('#mineAnnual');
      await page.getByText('1 月 1 日结算后，就能看到你的 2026 年报啦！',{exact:true}).waitFor();
      assert.equal(annualRequests,before+1);
      assert.equal(await page.locator('#year:visible,#asOf:visible,#steps:visible,#share:visible').count(),0);
      assert(await page.locator('#page').evaluate(el=>el.getBoundingClientRect().bottom<=innerHeight));
      await shot('early-new');

      await page.clock.fastForward(86400000+30000); // Jan 1 in Beijing
      annualOpen=undefined;
      annualYears={years:[],pending:2026,as_of:cutoff};
      await page.reload();
      await page.getByText('2026 年足迹归档中，稍后自动刷新。',{exact:true}).waitFor();
      assert.doesNotMatch(await page.innerText('#page'),/结算后|下个元旦/);
      await shot('archiving');
      annualYears={years:[2026],pending:null};
      await page.clock.fastForward(30000);
      await page.waitForSelector('.avatar');
      assert.match(await page.innerText('.metric'),/到年末/);
      assert.equal(await page.locator('#preview:visible,#asOf:visible').count(),0);
      await download('settled-poster');
      assert.doesNotMatch(await page.evaluate(()=>window.printed.join('')),/预览|截至/);
      annualYears={years:[],pending:null}; // New account in 2027.
      await page.reload();
      await page.getByText('你加入后的第一份年报，会在下个元旦送到。',{exact:true}).waitFor();
      await shot('ordinary-empty');
      await page.goto(origin);
      await page.waitForSelector('#authArea .username-text');
      await click(mine);
      const toMidnight=await page.evaluate(()=>Date.parse('2027-01-16T00:00:00+08:00')-Date.now());
      await page.clock.fastForward(toMidnight-1000);
      assert(await page.locator('#mineAnnual').isVisible());
      await page.clock.fastForward(1000);
      assert.equal(await page.locator('#mineAnnual').count(),0);
      await page.keyboard.press('Escape');
      await click('[data-bottom-action="history"]');
      await page.waitForSelector('#historyAnnual');
      assert.deepEqual(errors,[]);
      await ctx.close();
      console.log(width+'px early release passed');
      continue;
    }
    if(entries){
      const mine='[data-bottom-action="mine"]',history='[data-bottom-action="history"]';
      const link=page.locator('#historyAnnual');
      const openHistory=async()=>{
        await click(history);
        await page.waitForSelector('.history-tab.active');
      };
      await click(mine);
      if(!preview){
        assert.equal(await page.locator('#mineAnnual').count(),0);
        await page.clock.fastForward(15000); // Jan 1, Beijing
        await page.waitForSelector('#mineAnnual');
        await page.clock.fastForward(15*86400000-60000);
      }
      await page.waitForSelector('#mineAnnual');
      await shot('entry-mine');
      await page.keyboard.press('Escape');
      await openHistory();
      assert.equal(await link.count(),0);
      if(preview){
        await page.keyboard.press('Escape');
        await click(mine);
        await click('#mineAnnual');
        await page.waitForSelector('#preview:visible');
      }else{
        await click('[data-history-fold="duel"]');
        await page.clock.fastForward(60000); // Jan 16, same open modal
        assert.equal(await page.getAttribute('[data-history-fold="duel"]','aria-expanded'),'true');
        await link.waitFor();
        assert.equal(historyRequests,1);
        assert.deepEqual(await page.locator('.history-card-list > *').evaluateAll(cards=>
          cards.map(c=>c.dataset.historySection||c.id)),['deeptalk','duel','game:eco','historyAnnual']);
        await click('[data-history-tab="machine-0"]');
        assert.equal(await link.count(),0);
        await click('[data-history-tab="self"]');
        await page.keyboard.press('Escape');
        await click(mine);
        assert.equal(await page.locator('#mineAnnual').count(),0);
        await page.keyboard.press('Escape');
        await openHistory();
        assert.equal(annualRequests,0);
        assert.equal(historyRequests,2);
        assert.equal((await link.innerText()).trim(),'年度报告');
        assert.equal(await link.getAttribute('href'),'/annual');
        await link.scrollIntoViewIfNeeded();
        assert.ok((await link.boundingBox()).height>=44);
        assert(await page.locator('#historyContent').evaluate(c=>c.scrollWidth<=c.clientWidth));
        await shot('entry-history');
        if(width<500) await link.tap();
        else {await link.focus(); await page.keyboard.press('Enter');}
        await page.waitForSelector('#year:visible');
        await page.selectOption('#year','2026');
        await page.waitForSelector('.avatar');
        assert.equal(await page.inputValue('#year'),'2026');
      }
      assert.equal(new URL(page.url()).pathname,'/annual');
      assert.deepEqual(errors,[]);
      await ctx.close();
      console.log(width+'px entry passed');
      continue;
    }
    await click('[data-bottom-action="mine"]');
    await page.waitForSelector('#mineAnnual');
    await shot('mine');
    await click('#mineAnnual');
    await page.waitForSelector('.avatar');
    if(preview){
      assert.equal(await page.locator('#year').isVisible(),false);
      const partnerNames=await page.locator('#partner option').allTextContents();
      assert.equal(new Set(partnerNames).size,5);
      assert.match(await page.innerText('#preview'),/预览.*12.30 23:59.*互动不带入正式版/);
      assert(!((await page.innerText('body')).includes('年末')));
    }else{
      assert.equal(await page.locator('#preview').isVisible(),false);
      assert.equal(await page.inputValue('#year'),'2027');
      await page.selectOption('#year','2026');
      await page.waitForSelector('.avatar');
    }
    assert.deepEqual(await steps.locator('button').allTextContents(),['初遇','足迹','高光','默契','寄语']);
    assert(await steps.locator('button').evaluateAll(ns=>ns.every(n=>n.offsetHeight>=44&&n.offsetWidth>=44)));
    assert.equal(await page.locator('#prev,#next,details,summary').count(),0);
    assert.match(await page.innerText('.ranks'),/^全站第 [\d,]+ 位 · 人类第 [\d,]+ 位$/);
    assert.doesNotMatch(await page.innerText('#page'),/在册注册顺序/);
    assert.equal(await page.locator('#page>p').first().textContent(),preview?
      '这一年记录到 24 个活跃日。':'这一年记录到 16 个活跃日。');
    assert.match(await page.innerText('#page'),/最长连续活跃 4 天（\d+ 月 \d+ 日至\d+ 月 \d+ 日）/);
    await shot('intro');
    if(width===360){
      const enlarged=await page.addStyleTag({content:'#steps button { font-size:26px }'});
      assert(await steps.locator('button').evaluateAll(ns=>ns.every(n=>n.scrollWidth<=n.clientWidth)));
      await enlarged.evaluate(n=>n.remove());
    }
    // A full-year synthetic response exercises two touch rows, long labels and
    // a month with site activity only, independently of the partial-year archive.
    const [rank,category,ai]=width===360?[1,1,false]:width===430?[123456,54321,false]:[888888,888888,true];
    const personal=['花园常客','夜航员','推理高手'], paired=['同频搭档','星光旅伴'];
    const expectedBadges=(i,prefix='')=>['夜航员',prefix+paired[i],'花园常客','推理高手',prefix+'游戏搭子'];
    const fullYear=async route=>{
      const action=route.request().postDataJSON().action;
      if(!['report','status'].includes(action)) return route.continue();
      const response=await route.fetch(), data=await response.json();
      if(action==='status'){
        delete data.choice.badge; // Deterministic mock, independent of earlier contexts.
        return route.fulfill({response,json:data});
      }
      Object.assign(data.profile,{rank,category_rank:category,is_ai:ai});
      if(data.year===2026){
        data.badges=personal.map((name,i)=>({name,reason:'个人理由 <'+name+'>',...(i===1?{gold:true,tied:true,value:7}:{})}));
        paired.forEach((name,i)=>{ data.partners[i].badges=[
          {name:'游戏搭子',reason:'搭档普通理由'},{name,reason:'搭档理由 '+name,gold:true,tied:false,value:8}
        ]; });
      }
      const months=[4,7,6,9,3,13,7,5,8,10,13,6].map((active_days,i)=>({
        month:i+1,active_days,...(i===1?{}:{top:i===11?'植物大战丧尸随机版':'双弈',days:active_days-1})
      }));
      Object.assign(data,{months,peak_month:6,active_days:months.reduce((n,m)=>n+m.active_days,0),
        game_count:2,unranked:[],moment:null,games:[
          {name:'双弈',days:months.slice(0,11).reduce((n,m)=>n+(m.days||0),0),record:'3 至 11 月，连续 9 个月最常玩'},
          {name:'植物大战丧尸随机版',days:5,record:'12 月 19 日打卡'}],
        coverage:[['2026-01-01 00:00:00',data.coverage.at(-1)[1]]]});
      await route.fulfill({response,json:data});
    };
    await page.route('**/api/annual',fullYear);
    await page.reload();
    await page.waitForSelector('.avatar');
    if(!preview){
      await page.selectOption('#year','2026');
      await page.waitForSelector('.avatar');
    }
    await checkRanks(await download('ranks'),rank,category,ai);
    const printedText=()=>page.evaluate(()=>window.printed.join(''));
    const checkBadges=async i=>{
      const text=await printedText();
      assert(text.includes(expectedBadges(i).join('')),text);
      assert(!text.includes(paired[1-i]));
      assert.doesNotMatch(text,/理由|双人 ·/);
    };
    await checkBadges(0);
    if(width!==360){
      assert(await page.isChecked('#include'));
      assert.match(await printedText(),/星光和软糖/);
      await page.uncheck('#include');
      await download('badges-without-letters');
      await checkBadges(0);
      assert.doesNotMatch(await printedText(),/星光和软糖|把今天放进口袋/);
    }
    await jump('默契');
    const tags=page.locator('.badges button'), duo=page.locator('.badges .paired.gold');
    await duo.waitFor();
    assert(await page.isVisible('#heading.title'));
    assert.deepEqual(await tags.allTextContents(),expectedBadges(0,'双人 · '));
    assert.equal(await tags.first().getAttribute('aria-label'),'夜航员，并列第一');
    assert.equal(await duo.getAttribute('aria-label'),'双人 · 同频搭档，第一');
    assert(await tags.evaluateAll(ns=>ns.every(n=>n.offsetHeight>=44&&n.scrollWidth<=n.clientWidth)));
    assert.doesNotMatch(await page.innerText('body'),/理由/);
    await shot('badges');
    assert.equal(await page.locator('.badges .gold canvas').count(),2);
    assert.equal(await tags.first().evaluate(b=>getComputedStyle(b).borderTopColor),'rgb(180, 122, 11)');
    const main=page.locator('#heading button');
    if(width<500) await main.tap();
    else { await main.hover(); assert.match(await main.getAttribute('title'),/最常玩/); await main.press('Space'); }
    assert.match(await page.innerText('#badgeReason'),/最常玩.*[0-9]+ 天/);
    await page.keyboard.press('Escape');
    const before=await tags.first().boundingBox();
    if(width<500) await tags.first().tap();
    else await tags.first().press('Enter');
    assert.equal(await page.innerText('#badgeReason'),'个人理由 <夜航员>');
    await shot('reason');
    await page.keyboard.press('Escape');
    assert(await tags.first().evaluate(n=>n===document.activeElement));
    assert.deepEqual(await tags.first().boundingBox(),before);
    await duo.click();
    assert.equal(await page.innerText('#badgeReason'),'搭档理由 '+paired[0]);
    await click('#badgeInfo button');
    await page.selectOption('#partner',{index:1});
    await duo.filter({hasText:paired[1]}).waitFor();
    assert.deepEqual(await tags.allTextContents(),expectedBadges(1,'双人 · '));
    assert(!await page.isVisible('#include'));
    await shot('badges-other');
    await download('badges-other-poster');
    await checkBadges(1);
    assert.doesNotMatch(await printedText(),/星光和软糖|把今天放进口袋/);
    await page.selectOption('#partner',{index:0});
    await duo.filter({hasText:paired[0]}).waitFor();
    assert.deepEqual(await tags.allTextContents(),expectedBadges(0,'双人 · '));
    await jump('足迹');
    await page.unroute('**/api/annual',fullYear);
    const monthButtons=page.locator('.months button');
    const activeMonth=page.locator('.months [aria-pressed=true]');
    const monthText=page.locator('.month-detail');
    assert.equal(await monthButtons.count(),12);
    assert(await monthButtons.evaluateAll(ns=>ns.every(n=>n.offsetHeight>=44&&n.offsetWidth>=44)));
    assert.equal(await activeMonth.textContent(),'6月');
    assert.match(await monthText.innerText(),/6 月活跃 13 天.*最活跃.*最常玩 双弈 · 12 天/s);
    await shot('twelve');
    for(const i of [1,11]){
      if(width<500) await monthButtons.nth(i).tap({position:{x:5,y:5}});
      else await monthButtons.nth(i).click();
      assert.equal(await activeMonth.textContent(),(i+1)+'月');
      if(i===1) assert.doesNotMatch(await monthText.innerText(),/最常玩/);
    }
    assert.match(await monthText.innerText(),/最常玩 植物大战丧尸随机版 · 5 天/);
    await shot('december');
    await monthButtons.last().press('ArrowLeft');
    assert.equal(await activeMonth.textContent(),'11月');
    assert.match(await monthText.innerText(),/并列最活跃/);
    assert(await activeMonth.evaluate(n=>n===document.activeElement));
    await monthButtons.first().press('Enter');
    assert.equal(await activeMonth.textContent(),'1月');
    if(width===360){
      const enlarged=await page.addStyleTag({content:'.months button { font-size:26px }'});
      assert(await monthButtons.evaluateAll(ns=>ns.every(n=>n.scrollWidth<=n.clientWidth)));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
      await enlarged.evaluate(n=>n.remove());
    }
    await page.reload();
    await page.waitForSelector('.avatar');
    if(!preview){
      await page.selectOption('#year','2026');
      await page.waitForSelector('.avatar');
    }
    // The 360px run submits the reply. Later contexts start with both letters unlocked.
    let initial;
    if(width!==360){
      await page.waitForSelector('#include');
      assert(await page.isChecked('#include'));
      await shot('intro-revealed');
      initial=await download('intro-default');
      await page.uncheck('#include');
    }
    let plain=await download('plain');
    if(initial) await page.check('#include');
    if(width===1280){
      // A late interactive response must not replace the new chapter.
      let release;
      const hold=new Promise(resolve=>{release=resolve;});
      await page.route('**/api/annual',async route=>{await hold; await route.continue();},{times:1});
      const pending=page.waitForRequest('**/api/annual');
      await jump('寄语');
      const pendingRequest=await pending;
      assert.equal(pendingRequest.postDataJSON().action,'status');
      await jump('足迹');
      await page.waitForSelector('#include');
      const done=page.waitForResponse(r=>r.request()===pendingRequest);
      release();
      await (await done).finished();
      assert(await page.isChecked('#include'));
      assert.equal(await page.locator('.game').count(),3);
      assert.equal(await page.locator('.letter').count(),0);
    }else{
      await jump('寄语');
      if(width===360) await page.fill('#text','还没保存的小熊🐻');
      else await page.waitForSelector('.letter.peer');
      await jump('足迹');
    }
    await page.waitForSelector('.game');
    assert.doesNotMatch(await page.innerText('#page'),/榜外足迹|排序|同天数|自然日|时段不含|\d+:\d+:\d+/);
    await jump('初遇');
    if(width===360){
      const cdp=await ctx.newCDPSession(page);
      for(const [type,x] of [['touchStart',300],['touchMove',176],['touchEnd',0]]) {
        await cdp.send('Input.dispatchTouchEvent',{type,touchPoints:x?[{x,y:380}]:[]});
      }
    }else await page.keyboard.press('ArrowRight');
    await page.waitForSelector('.game');
    assert.equal(await page.locator('.game').count(),3);
    assert.equal(await page.getByText('按游玩天数',{exact:true}).count(),1);
    assert.deepEqual(await monthButtons.allTextContents(),preview?
      ['1月','2月','9月','10月','11月','12月']:['1月','9月','10月','11月','12月']);
    assert.equal(await activeMonth.textContent(),'10月');
    assert.match(await monthText.innerText(),/10 月活跃 7 天.*最常玩 花园与猫咪 · 4 天/s);
    const expected=preview?['2 个月都有足迹','3 个月都有足迹','12 月玩了 3 天']:
      ['3 个月都有足迹','12 月玩了 4 天','12 月玩了 3 天'];
    assert.deepEqual(await page.locator('.game small').allTextContents(),expected);
    assert.match(await page.innerText('.answer'),/9 月 27 日清晨 5 点多，你在玩AI钓鱼/);
    const painted=await page.evaluate(()=>window.printed);
    if(preview) {
      assert.match(painted.join(''),/年报预览.*2026-12-30 23:59.*互动不带入正式版/);
      assert(!painted.join('').includes('年末'));
      assert.match(await page.locator('.game').first().innerText(),/海龟汤.*10 天/s);
      assert(painted.includes('海龟汤') && painted.includes('10 天') && painted.join('').includes('汤底打捞员'));
    }
    assert(!painted.join('').includes('日榜自'));
    assert(painted.includes(preview?'24 天':'16 天'));
    assert(expected.every(line=>painted.includes(line)));
    assert.equal(painted.filter(line=>line.includes('清晨')).length,1);
    assert(!painted.join('').includes('10 月活跃'));
    assert(!painted.join('').includes('星光和软糖'));
    await shot('games');
    await monthButtons.filter({hasText:/^11月$/}).press('Space');
    assert.match(await monthText.innerText(),/11 月活跃 1 天.*最常玩 双弈 · 1 天/s);
    await jump('高光');
    assert.equal(await page.locator('.highlight').count(),3);
    const highlights=await page.innerText('#page');
    for(const item of ['完成 1 种测试',preview?'完赛 2 局 · 胜 1 局':'完赛 3 局 · 胜 2 局',
                       '海龟汤 · 累计','提问 133 次','参与已破案的 7 局']){
      assert(highlights.includes(item),item);
      assert(painted.join('').includes(item),item);
    }
    assert.match(highlights,/五子棋|国际象棋/);
    const emphasized=await page.locator('.highlight strong').allTextContents();
    for(const stat of ['1 种',preview?'2 局':'3 局',preview?'1 局':'2 局','7 局','133 次']) assert(emphasized.includes(stat),stat);
    assert(await page.locator('.highlight strong').evaluateAll(ns=>ns.every(n=>{
      const a=getComputedStyle(n),b=getComputedStyle(n.parentElement);
      return a.fontSize===b.fontSize && a.color!==b.color && Number(a.fontWeight)>Number(b.fontWeight);
    })));
    await shot('highlights');
    if(width===1280){
      await page.keyboard.press('ArrowLeft');
      assert(await step('足迹').evaluate(n=>n===document.activeElement));
      await step('默契').press('Enter');
      assert.equal(await step('默契').getAttribute('aria-current'),'page');
    }else await jump('默契');
    await page.waitForSelector('.title');
    await page.waitForSelector('#export:enabled');
    const founder=page.getByRole('button',{name:'开服元老，金标',exact:true});
    assert.equal(await founder.locator('canvas').count(),1);
    if(preview) assert.deepEqual(await page.locator('.badges .gold').allTextContents(),['开服元老']);
    await founder.click();
    assert.equal(await page.innerText('#badgeReason'),'全站注册前 100 名，你是第 2 位');
    await shot('founder');
    await click('#badgeInfo button');
    if(width===360){
      await page.waitForSelector('#favorite');
      assert(await page.locator('#partner').isVisible());
      assert(!await page.locator('#solo').isVisible());
      assert.doesNotMatch(await page.innerText('#page'),/最常玩 ·/);
      await shot('favorite');
      await click('#favorite');
      await page.waitForSelector('#choices button');
      assert(await page.isDisabled('#choose'));
      assert(await page.locator('#choices button').count()>25);
      await page.fill('#search','没有这个选项');
      await page.getByText(/没有找到/).waitFor();
      await page.fill('#search','花园');
      await page.locator('#choices button').press('Space');
      assert.equal(await page.locator('#choices button').getAttribute('aria-pressed'),'true');
      await page.keyboard.press('Escape');
      assert(await page.locator('#favorite').evaluate(b=>b===document.activeElement));
      await click('#favorite');
      await page.waitForSelector('#choices button');
      assert(await page.isDisabled('#choose'));
      await shot('picker');
      await page.fill('#search','买菜');
      await page.keyboard.press('Tab');
      await page.keyboard.press('Space');
      assert(await page.isEnabled('#choose'));
      assert.match(await page.innerText('#choiceHint'),/买菜.*不可改/);
      assert(await page.locator('#choices button').evaluate(b=>b===document.activeElement));
      await shot('selected');
      await click('#choose');
    }
    await page.getByText(/选到一起了/).waitFor();
    assert.equal(await page.getByText('双人 · 默契百分百',{exact:true}).count(),1);
    if(width===360){
      const revealed=await download('revealed');
      assert(!revealed.equals(plain));
      assert.match(await printedText(),/默契百分百/);
      plain=revealed;
    }
    await shot('choice');
    await jump('寄语');
    if(width===360){
      await page.waitForSelector('#text');
      assert.equal(await page.inputValue('#text'),'还没保存的小熊🐻');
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
      assert.deepEqual(await download('draft'),plain);
      await click('#submit');
    }
    await page.waitForSelector('.letter.peer');
    assert.equal(await page.locator('.letter p').evaluateAll(ns=>ns.every(n=>Array.from(n.textContent).length===200)),true);
    await shot('letters');
    assert(await page.isChecked('#include'));
    const both=await download('default');
    assert(!both.equals(plain));
    if(initial) assert.deepEqual(initial,both);
    const letterTexts=await page.locator('.letter p').allTextContents();
    const printed=await page.evaluate(()=>window.printed.join(''));
    for(const letter of letterTexts) assert(printed.includes(letter));
    assert(await page.isChecked('#include'));
    await page.uncheck('#include');
    assert.deepEqual(await download('without-letters'),plain);
    if(width===1280){
      const polled=page.waitForResponse('**/api/annual');
      await page.clock.fastForward(6100);
      assert.equal((await polled).request().postDataJSON().action,'status');
      assert(!await page.isChecked('#include'));
    }
    await jump('默契');
    await page.waitForSelector('#include');
    assert(!await page.isChecked('#include'));
    await jump('寄语');
    await page.waitForSelector('.letter.peer');
    assert(!await page.isChecked('#include'));
    await page.check('#include');
    for(const name of ['初遇','足迹','高光','默契']){
      // The peer submits while this non-polling chapter is already open.
      if(width===430&&name==='初遇'){
        await page.route('**/api/annual',route=>route.fulfill({json:{
          letter:{submitted:true,peer_submitted:false,unlocked:false,text:'尚未揭晓'}
        }}),{times:1});
        await jump(name);
        await page.waitForSelector('#export:enabled');
        assert(!await page.isVisible('#include'));
      }else{
        await jump(name);
        await page.waitForSelector('#include');
      }
      assert.deepEqual(await download(name),both);
      assert(await page.isChecked('#include'));
      if(name!=='默契'){
        const selected=await page.locator('#partner option:checked').textContent();
        assert((await page.innerText('#consent')).includes(selected));
        if(width===1280){
          const requests=[];
          const log=r=>requests.push(r.url());
          page.on('request',log);
          await page.clock.fastForward(13000);
          page.off('request',log);
          assert.deepEqual(requests,[]);
        }
      }
    }
    await jump('寄语');
    await page.waitForSelector('.letter.peer');
    if(width===430){
      // A revoked pair must never fall through to a different partner during export.
      const original=await page.inputValue('#partner');
      await jump('高光');
      await page.waitForSelector('#include');
      await page.route('**/api/annual',route=>route.fulfill({
        status:403,json:{error:'绑定已变化，请重新打开年报。'}
      }),{times:1});
      const check=page.waitForRequest('**/api/annual');
      await click('#export');
      assert.deepEqual((await check).postDataJSON(),{action:'status',year:2026,pair:original});
      if(preview){
        await page.waitForSelector('#partner');
        assert.equal(await page.inputValue('#partner'),'');
        assert(await page.isDisabled('#export'));
      }else await page.getByText(/绑定已变化/).waitFor();
      assert(!await page.isVisible('#include'));
      assert.equal(await page.locator('#poster[open],#picture[src],.letter').count(),0);
      await page.reload();
      await page.waitForSelector('.avatar');
      if(!preview){
        await page.selectOption('#year','2026');
        await page.waitForSelector('.avatar');
      }
      await jump('寄语');
      await page.waitForSelector('.letter.peer');
    }
    if(preview){
      const select=page.locator('#partner');
      const original=await select.inputValue();
      await page.check('#include');
      await select.selectOption({index:1});
      await page.waitForSelector('#text');
      assert(!await page.isChecked('#include'));
      assert.equal(await page.inputValue('#text'),'');
      await page.fill('#text','只给第二位的草稿');
      await jump('默契');
      await page.waitForSelector('#favorite');
      assert.equal(await select.evaluate(s=>s.selectedIndex),1);
      assert.doesNotMatch(await page.innerText('#page'),/选到一起了/);
      await jump('寄语');
      await page.waitForSelector('#text');
      assert.equal(await page.inputValue('#text'),'只给第二位的草稿');
      // An unlocked response arrives after switching to another machine.
      let release, started;
      const hold=new Promise(resolve=>{release=resolve;});
      const waiting=new Promise(resolve=>{started=resolve;});
      await page.route('**/api/annual',async route=>{
        const response=await route.fetch();
        started();
        await hold;
        await route.fulfill({response});
      },{times:1});
      await select.selectOption(original);
      await waiting;
      await select.selectOption({index:2});
      await page.waitForSelector('#text');
      const done=page.waitForResponse(r=>r.url().endsWith('/api/annual') && r.request().postDataJSON().pair===original);
      release();
      await (await done).finished();
      for(const i of [2,3,4]){
        if(i!==2) await select.selectOption({index:i});
        await page.waitForSelector('#text');
        assert.equal(await page.inputValue('#text'),'');
        assert.equal(await page.locator('.letter').count(),0);
        assert(!await page.locator('#include').isVisible());
      }
      await shot('other');
      await download('other-default');
      assert.doesNotMatch(await printedText(),/默契百分百|星光和软糖/);
      await select.selectOption({index:1});
      await page.waitForSelector('#text');
      assert.equal(await page.inputValue('#text'),'只给第二位的草稿');
      await select.selectOption(original);
      await page.waitForSelector('.letter.peer');
      assert(await page.isChecked('#include'));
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
        assert.equal(await page.locator('.metric').textContent(),'到年末，已相识365天');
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
    await page.fill('#text','第二位搭档的草稿');
    await jump('默契');
    await page.waitForSelector('#favorite');
    await shot('other');
    await page.selectOption('#partner',{index:2});
    await page.waitForSelector('#favorite');
    await click('#favorite');
    await page.waitForSelector('#choices button');
    await shot('other-picker');
    await click('#cancelChoice');
    assert(!((await page.locator('body').innerText()).includes('选到一起了')));
    await shot('available');
    await jump('寄语');
    await page.waitForSelector('#text');
    assert.equal(await page.inputValue('#text'),'');
    await page.fill('#text','今年也可以寄信');
    assert.equal(await page.isEnabled('#submit'),true);
    await page.selectOption('#partner',{index:1});
    await page.waitForSelector('#text');
    assert.equal(await page.inputValue('#text'),'第二位搭档的草稿');
    await page.selectOption('#partner',{index:0});
    await page.waitForSelector('.letter.peer');
    assert.equal(await page.locator('#include').isChecked(),true);
    // The regular fixture has a game on New Year's Day. Also test an empty paired
    // report and an unbound player with a coverage gap, using browser-only data.
    const variants=async route=>{
      if(route.request().postDataJSON().action!=='report') return route.continue();
      const response=await route.fetch(),data=await response.json();
      if(data.year===2027){
        Object.assign(data,{games:[],game_count:0,title:null,talk_days:0,active_days:0,highlights:{},active_streak:0,unranked:[],months:[],moment:null});
        data.profile.tests=0;
      }else{
        data.partners=[];
        data.coverage.unshift(['2026-09-01 00:00:00','2026-09-10 00:00:00']);
      }
      await route.fulfill({response,json:data});
    };
    await page.route('**/api/annual',variants);
    await page.selectOption('#year','2027');
    await page.waitForSelector('.avatar');
    assert.deepEqual(await steps.locator('button').allTextContents(),['初遇','默契','寄语']);
    await jump('默契');
    await page.waitForSelector('#favorite');
    await jump('寄语');
    await page.waitForSelector('#text');
    assert.equal(await page.inputValue('#text'),'');
    assert.equal(await page.locator('#include').isVisible(),false);
    await shot('short');
    await page.selectOption('#year','2026');
    await page.waitForSelector('.avatar');
    await page.unroute('**/api/annual',variants);
    assert.match(await page.innerText('#page'),/部分时段缺少记录/);
    assert.deepEqual(await steps.locator('button').allTextContents(),['初遇','足迹','高光','称号']);
    await jump('称号');
    await page.waitForSelector('.title');
    assert.equal(await page.locator('#partner').isVisible(),false);
    await shot('unbound');
    await page.evaluate(t=>{localStorage.cedartoy_token=t;},tokens[16]);
    await page.reload();
    await page.waitForSelector('.avatar');
    assert.equal(await steps.isVisible(),false);
    assert.equal(await steps.locator('button').count(),0);
    assert.match(await page.innerText('#page'),/暂无活跃记录/);
    await shot('single');
    await download('single-poster');
    const many=[...Array.from({length:60},(_,i)=>'足迹收藏家'+(i+1)),'星星'.repeat(20)+'终点'];
    const specialOnly=async route=>{
      if(route.request().postDataJSON().action!=='report') return route.continue();
      const response=await route.fetch(), data=await response.json();
      data.badges=many.map(name=>({name,reason:'特别理由'}));
      await route.fulfill({response,json:data});
    };
    await page.route('**/api/annual',specialOnly);
    await page.reload();
    await step('称号').waitFor();
    await page.unroute('**/api/annual',specialOnly);
    await jump('称号');
    assert.deepEqual(await tags.allTextContents(),many);
    assert(!await page.isVisible('#partner'));
    assert.equal(await page.innerText('#heading'),'年度称号');
    await shot('badges-only');
    if(width===360){
      const enlarged=await page.addStyleTag({content:'.badges button { font-size:26px }'});
      assert(await tags.evaluateAll(ns=>ns.every(n=>n.scrollWidth<=n.clientWidth)));
      await enlarged.evaluate(n=>n.remove());
    }
    await download('badges-only-poster');
    assert((await printedText()).includes(many.join('')));
    assert.doesNotMatch(await printedText(),/特别理由|下一次冒险/);
    await page.selectOption('#year','2026');
    await page.waitForSelector('.avatar');
    assert.doesNotMatch(await page.innerText('body'),/足迹收藏家/);
    assert.deepEqual(await steps.locator('button').allTextContents(),['初遇','高光','称号']);
    await jump('高光');
    assert.equal(await page.locator('.highlight').count(),1);
    assert.match(await page.innerText('#page'),/提问 133 次/);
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
