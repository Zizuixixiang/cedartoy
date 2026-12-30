// Node 22 + jsdom, or --browser with Playwright Chromium. All responses are local fixtures.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const read = name => readFileSync(join(__dirname,'../kline_tea',name),'utf8');
const url = 'https://tea.invalid/kline-tea/author-stats';

function fixture(window) {
  window.localStorage.setItem('cedartoy_token','fixture');
  window.confirm = () => true;
  const log = window.log = [];
  const visits = {rate:null};
  const counts = {active:2,first:1,next_day:visits,day7:visits};
  const summary = {...counts,human:counts,ai:counts,started:3,done:1,completion:'33.3%'};
  const tables = ['每日游玩','按玩法','按局长','连续 7 天未推进','功能使用情况','小机 MCP 通信']
    .map(title => ({title,columns:[],rows:[],rounds_by_tool:{}}));
  const communication = {calls:30,bytes:1234567,bytes_per_call:41152.2,rounds:4,per_round:7.5};
  const book = Array.from({length:12},(_,i) => ({
    ref:String(i),revision:0,can_reply:true,updated:1767283200-i,closed:null,
    body:'意见 '+i+' '+ '很长的内容'.repeat(15),replies:[],status:'待回复'
  }));
  book[11].closed = 1767283280;
  book[11].status = '已结单';
  window.fetch = async (path,init) => {
    const body = JSON.parse(init.body);
    log.push({path,...body});
    const respond = data => ({ok:true,json:async () => data});
    if (window.deny) return {ok:false,status:403};
    if (path.endsWith('/access')) return respond({allowed:true,stats:true,feedback:true,handle:true});
    if (path.endsWith('/stats')) {
      if (!body.trend) return respond({tables,summary,communication,missing:'— 表示无数据或样本不足。'});
      const length = 1 + (Date.parse(body.end_date)-Date.parse(body.start_date))/86400000;
      const days = Array.from({length},(_,i) => i);
      const values = days.map(i => body.trend === 'completion' ? (i%2 ? null : '33.3%') :
        body.trend === 'bytes' ? 123456789+i : i+1);
      const series = ['active','first'].includes(body.trend) ? {human:values,ai:days.map(i=>i%3)} : {[body.trend]:values};
      if (window.holdMetric === body.trend) await new Promise(resolve => {window.releaseTrend = resolve;});
      return respond({...body,series});
    }
    if (path.endsWith('/feedback')) {
      if (body.action) {
        const item = book.find(i => i.ref===body.ref);
        if (body.action==='reply') {
          item.replies.push({body:body.body,sent:1767283300});
          item.status = '已回复';
        } else {
          item.closed = 1767283500;
          item.status = '已结单';
          delete item.ref;
        }
        return respond({ok:true});
      }
      const filtered = book.filter(i => body.status === 'all' ||
        body.status === (i.closed ? 'closed' : i.replies.length ? 'replied' : 'pending'));
      const pages = Math.max(1,Math.ceil(filtered.length/10)), page = Math.min(pages,body.page);
      if (window.hold === body.status) await new Promise(resolve => {window.release = resolve;});
      return respond({items:filtered.slice((page-1)*10,page*10),page,pages});
    }
    throw Error('Unexpected endpoint');
  };
}

async function domTest() {
  const {JSDOM} = require('jsdom');
  const dom = new JSDOM(read('stats.html'),{url,runScripts:'outside-only',pretendToBeVisual:true});
  const w = dom.window, d = w.document;
  const $ = selector => d.querySelector(selector);
  const tick = () => new Promise(resolve => setTimeout(resolve,10));
  const click = async selector => { $(selector).click(); await tick(); };
  const change = async (selector,value) => {
    $(selector).value = value;
    $(selector).dispatchEvent(new w.Event('change'));
    await tick();
  };
  const key = value => $('[role=slider]').dispatchEvent(new w.KeyboardEvent('keydown',{key:value,bubbles:true}));
  try {
    fixture(w);
    let chartWidth = 328;
    Object.defineProperty($('#chart'),'clientWidth',{get:() => chartWidth});
    w.eval(read('compat.js'));
    w.eval(read('stats.js'));
    await tick();
    assert.ok(!$('#trend').hidden && !$('#trend summary') && $('#chart svg'));
    assert.deepEqual(w.log.filter(q=>q.trend).map(q=>q.trend),['active']);
    await change('#start','2025-12-01');
    await change('#end','2025-12-30');
    assert.equal(w.log.at(-1).trend,'active');
    assert.equal(d.querySelectorAll('#chart path').length,2);
    assert.ok(d.querySelectorAll('#chart text').length<10);
    for (chartWidth of [328,384,850]) {
      w.dispatchEvent(new w.Event('resize'));
      const labels = [...d.querySelectorAll('#chart text[y="176"]')];
      assert.equal(labels[0].textContent,'12-01');
      assert.equal(labels.at(-1).textContent,'12-30');
      assert.ok(labels.every((node,i) => !i || node.getAttribute('x') - labels[i-1].getAttribute('x') >= 40));
      const slider = $('[role=slider]');
      slider.onpointerdown({pointerType:'touch',clientX:chartWidth-1});
      assert.match($('#chart .tip').textContent,/2025-12-30/);
      slider.onpointermove({pointerType:'mouse',clientX:0});
      assert.match($('#chart .tip').textContent,/2025-12-01/);
      slider.onpointerleave({pointerType:'mouse'});
      assert.ok($('#chart .tip').hidden);
    }
    $('[role=slider]').focus();
    key('End');
    assert.match($('#chart .tip').textContent,/2025-12-30\n人类 30 · 小机 2/);
    key('ArrowLeft');
    assert.match($('#chart .tip').textContent,/2025-12-29/);
    key('Escape');
    assert.ok($('#chart .tip').hidden);
    w.holdMetric = 'first';
    await change('#metric select','first');
    await change('#metric select','completion');
    w.releaseTrend();
    await tick();
    assert.equal($('#metric select').value,'completion');
    assert.equal(d.querySelectorAll('#chart path').length,1);
    assert.ok(!$('#chart path').getAttribute('d').includes('L'),'null days break the line');
    key('ArrowRight');
    assert.match($('#chart .tip').textContent,/对局完成率 —/);
    await change('#start','2025-12-30');
    assert.match($('#legend').textContent,/33.3%/);
    await click('[data-view=calls]');
    assert.ok(!$('#trend').hidden && $('#chart svg'));
    assert.equal(w.log.at(-1).trend,'calls');
    await change('#mode','sync');
    assert.equal(w.log.at(-1).mode,'sync');
    await change('#metric select','bytes');
    assert.match($('#legend').textContent,/123456789/);
    await click('[data-view=feedback]');
    assert.ok($('#trend').hidden && !$('#chart svg'));
    assert.equal(w.log.at(-1).status,'all');
    await click('#feedback-list summary');
    const draft = $('textarea');
    draft.value = '保留草稿';
    draft.dispatchEvent(new w.Event('input'));
    w.hold = 'closed';
    await click('[data-status=closed]');
    await click('[data-status=pending]');
    w.release();
    w.hold = '';
    await tick();
    assert.equal($('textarea').value,'保留草稿');
    assert.equal(d.querySelectorAll('#feedback-list details').length,10);
    await click('#feedback-next');
    assert.equal(w.log.at(-1).page,2);
    await click('#feedback-list summary');
    $('textarea').value = '已收到';
    await click('.send');
    assert.equal($('#feedback-page').textContent,'第 1 / 1 页');
    assert.equal($('textarea').value,'保留草稿');
    await click('[data-status=replied]');
    assert.equal(w.log.at(-1).page,1);
    assert.match($('.reply').textContent,/已收到/);
    await click('#feedback-list summary');
    await click('#feedback-list button[type=button]');
    assert.equal(d.querySelectorAll('#feedback-list details').length,0);
    await click('[data-status=closed]');
    assert.equal(d.querySelectorAll('#feedback-list details').length,2);
    w.deny = true;
    await click('[data-status=all]');
    assert.ok($('#report').hidden && !$('#feedback-list details') && !$('#chart svg'));
    console.log('PASS always-visible trends, keyboard, stale responses, filtered pages, drafts, reply, close and revocation');
  } finally {w.close();}
}

async function browserTest() {
  const browser = await require('playwright').chromium.launch();
  try {
    for (const width of [360,430,1280]) {
      const phone = width < 500;
      const page = await browser.newPage({viewport:{width,height:900},hasTouch:phone,isMobile:phone,
        timezoneId:'America/Los_Angeles',reducedMotion:'reduce'});
      const errors = [];
      page.on('pageerror',e=>errors.push(e.message));
      await page.route('**/*',route=>{
        const asset = {[url]:'stats.html',[url+'/app.js']:'stats.js',[url+'/compat.js']:'compat.js'}[route.request().url()];
        return asset ? route.fulfill({body:read(asset),contentType:asset.endsWith('js')?'text/javascript':'text/html'}) : route.abort();
      });
      await page.addInitScript('('+fixture.toString()+')(window)');
      await page.goto(url);
      const loc = selector => page.locator(selector).first();
      async function check(name) {
        assert.ok(await page.evaluate(phone => document.documentElement.scrollWidth<=innerWidth &&
          [...document.querySelectorAll('.panel,#chart,.actions,button,summary,select')].filter(n=>n.offsetWidth)
            .every(n=>n.scrollWidth<=n.clientWidth+1 && (!phone || !n.matches('button,summary,select') || n.offsetHeight>=44)),phone),name);
        if (process.env.TEA_SHOTS) await page.screenshot({path:join(process.env.TEA_SHOTS,name+width+'.png'),fullPage:true});
      }
      await loc('#export:enabled').waitFor();
      await loc('#start').fill('2025-12-01');
      await loc('#end').fill('2025-12-30');
      await loc('#trend h2').waitFor();
      assert.equal(await page.locator('#trend summary').count(),0);
      const plot = loc('[role=slider]');
      await plot.scrollIntoViewIfNeeded();
      const box = await plot.boundingBox();
      const pos = {x:box.width-5,y:64};
      if (phone) await plot.tap({position:pos});
      else await plot.hover({position:pos});
      await loc('#chart .tip').waitFor();
      assert.match(await loc('#chart .tip').textContent(),/2025-12-30/);
      assert.deepEqual(await plot.boundingBox(),box);
      await check('play');
      await plot.press('Home');
      assert.match(await loc('#chart .tip').textContent(),/2025-12-01/);
      await plot.press('Escape');
      assert.ok(await loc('#chart .tip').isHidden());
      await loc('[data-view=calls]').click();
      await loc('#mode').selectOption('sync');
      await loc('#trend h2').waitFor();
      assert.equal(await page.locator('#trend summary').count(),0);
      await loc('#metric select').selectOption('bytes');
      await plot.press('End');
      assert.match(await loc('#chart .tip').textContent(),/123456818/);
      await check('calls');
      await loc('#start').fill('2025-12-30');
      await page.getByText('累计返回字节 123456789',{exact:true}).first().waitFor();
      await check('single');
      await loc('[data-view=feedback]').click();
      await loc('[data-status=pending]').click();
      await loc('#feedback-list summary').click();
      await loc('textarea').fill('保留草稿');
      await loc('[data-status=closed]').click();
      await loc('[data-status=all]').click();
      assert.equal(await loc('textarea').inputValue(),'保留草稿');
      await check('feedback');
      assert.deepEqual(errors,[]);
      await page.close();
      console.log('PASS browser',width);
    }
  } finally {await browser.close();}
}

(process.argv.includes('--browser') ? browserTest() : domTest()).catch(e=>{console.error(e);process.exitCode=1;});
