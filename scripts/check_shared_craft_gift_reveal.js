/* Real adapted UI + ASGI handlers, disposable accounts/stores only.
 * Set PLAYWRIGHT_MODULE / SHARED_CRAFT_TEST_PYTHON for local dependencies.
 * Optional SHARED_CRAFT_SCREENSHOTS is caller-owned; default runs leave no images.
 */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const {bridge} = require('./shared_craft_test_bridge');

(async () => {
  const api = bridge();
  let browser;
  const decode = r => JSON.parse(Buffer.from(r.body, 'base64'));
  const request = async (...args) => {
    const r = await api.request(...args);
    assert.equal(r.status, 200, Buffer.from(r.body, 'base64').toString());
    return decode(r);
  };
  const create = async () => {
    const {board} = await request('api/bead-boards', 'POST', {title:'人类的惊喜礼物', mode:'gift', size:8});
    await request(`api/bead-boards/${board.id}`, 'POST', {action:'place', beads:[{x:1,y:1,color:'F14'}]});
    return board.id;
  };
  try {
    await api.ready;
    browser = await chromium.launch({headless:true, args:['--no-sandbox']});
    for (const width of [360, 430, 1280]) {
      const page = await browser.newPage({viewport:{width,height:900}, hasTouch:width<600,
        reducedMotion:'reduce'});
      const errors = [];
      let uid = 1, failReveal = false, delayReveal = false, revealPosts = 0;
      page.on('pageerror', e => errors.push(e.message));
      await page.route('**/*', async route => {
        const r = route.request(), url = new URL(r.url());
        if (url.hostname !== 'craft.test') return route.abort();
        const body = r.postData() ? JSON.parse(r.postData()) : undefined;
        if (body?.action === 'reveal') {
          revealPosts++;
          if (failReveal) return route.fulfill({status:503, contentType:'application/json',
            body:JSON.stringify({ok:false,error:'测试：暂时不可用'})});
          if (delayReveal) await new Promise(resolve => setTimeout(resolve, 500));
        }
        const result = await api.request(url.pathname.replace('/shared-craft/', ''), r.method(), body, uid);
        return route.fulfill({status:result.status, contentType:result.contentType,
          body:Buffer.from(result.body, 'base64')});
      });
      const bid = await create(), boardPath = `api/bead-boards/${bid}`;
      await page.goto(`https://craft.test/shared-craft/beads/#${bid}`);
      await page.locator('#studio').waitFor();
      const reveal = page.locator('#reveal');
      const snapshot = async label => {
        if (!process.env.SHARED_CRAFT_SCREENSHOTS) return;
        fs.mkdirSync(process.env.SHARED_CRAFT_SCREENSHOTS, {recursive:true});
        await page.screenshot({path:path.join(process.env.SHARED_CRAFT_SCREENSHOTS, `${width}-gift-${label}.png`),fullPage:true});
      };
      const checkStage = async stage => {
        await page.waitForFunction(s => document.querySelector('#studio').dataset.stage === s, stage);
        assert.equal(await reveal.count(), 1);
        assert(await reveal.isVisible(), `${width}/${stage}: reveal hidden by an ancestor`);
        assert(await reveal.isEnabled());
        await reveal.click({trial:true}); // Includes hit testing and ancestor clipping.
        const geometry = await page.evaluate(() => {
          const buttons = [...document.querySelectorAll('.finish-actions button')]
            .filter(b => b.getBoundingClientRect().height > 0);
          return {overflow:document.documentElement.scrollWidth > innerWidth+1,
            buttons:buttons.map(b => {const r=b.getBoundingClientRect(), s=getComputedStyle(b);
              return {id:b.id,x:r.x,y:r.y,w:r.width,h:r.height,font:s.font,border:s.border,shadow:s.boxShadow};})};
        });
        assert(!geometry.overflow, `${width}/${stage}: horizontal overflow`);
        for (const b of geometry.buttons) {
          assert(b.x >= 0 && b.x+b.w <= width+1 && b.h >= 44, JSON.stringify(b));
          for (const other of geometry.buttons.filter(o => o.id !== b.id))
            assert(b.x+b.w <= other.x+1 || other.x+other.w <= b.x+1 ||
              b.y+b.h <= other.y+1 || other.y+other.h <= b.y+1, 'finishing buttons overlap');
        }
        if (stage !== 'beading') assert(!(await page.locator('[data-tool="place"]').isVisible()));
        console.log(JSON.stringify({width,stage,...geometry}));
      };
      await checkStage('beading');
      await page.locator('#cover').click();
      await checkStage('covered');
      await snapshot('covered');
      await page.locator('#heat').click();
      await checkStage('heating');
      await page.waitForFunction(() => !document.querySelector('#press-iron').disabled);
      await page.locator('#press-iron').hover();
      await page.mouse.down();
      await page.waitForFunction(() => document.querySelector('#studio').dataset.stage === 'ironing');
      await page.waitForTimeout(3000);
      // Do not release the captured pointer by trial-clicking another control mid-press.
      assert(await reveal.isVisible());
      assert(await reveal.isEnabled());
      await snapshot('ironing');
      await page.mouse.up();
      await checkStage('cooling');
      await page.waitForFunction(() => !document.querySelector('#lift').disabled);
      await page.locator('#lift').click();
      await checkStage('finished');
      // Save through the existing framer and gallery UI, then reopen the same gift.
      await page.locator('#save').click();
      await page.locator('#framer-export').click();
      await page.locator('#framer-gallery').waitFor();
      await page.locator('#framer-gallery').click();
      await page.waitForURL('**/crafts/**');
      const items = (await request('api/gallery')).items;
      assert(items.some(item => item.source_id === bid));
      assert.equal((await request(boardPath)).board.revealed, false);
      await page.goto(`https://craft.test/shared-craft/beads/#${bid}`);
      await checkStage('finished');
      assert(await page.locator('#exhibit').isVisible());
      await snapshot('gallery-saved');
      assert.equal(revealPosts, 0, 'finishing/gallery must not automatically reveal');
      const denied = await api.request('play','POST', {action:'reveal_bead_gift',params:{board_id:bid}},2);
      assert.equal(denied.status, 400);
      assert.match(decode(denied).error, /only the maker/);
      assert.equal((await request(boardPath)).board.revealed, false);

      const activate = () => width<600 ? reveal.tap() : reveal.click();
      failReveal = true;
      await activate();
      await page.waitForFunction(() => document.querySelector('#status').textContent.includes('还没送出去'));
      assert(await reveal.isEnabled());
      assert(await reveal.isVisible());
      assert.equal((await request(boardPath)).board.revealed, false);
      failReveal = false;
      delayReveal = true;
      await activate();
      assert(!(await reveal.isEnabled()), 'pending request must stay disabled across renderCraft ticks');
      await reveal.waitFor({state:'hidden'});
      assert.equal((await request(boardPath, 'GET', undefined, 2)).board.revealed, true);
      assert.equal(revealPosts, 2);
      uid = 2;
      await page.reload();
      await page.locator('#studio').waitFor();
      assert(!(await reveal.isVisible()), 'receiver has no reveal operation');

      // The single reused button must recover after success, even without a reload.
      uid = 1;
      await page.reload();
      await page.locator('#studio').waitFor();
      const next = await create();
      await page.evaluate(id => openBoard(id), next);
      await checkStage('beading');
      // Defensive visibility/handler check using only the disposable page's state.
      await page.evaluate(() => {current.owner='2';render();});
      assert(!(await reveal.isVisible()));
      await reveal.evaluate(b => b.click());
      assert.equal(revealPosts, 2);
      await page.evaluate(() => {current.owner=me.id;render();});
      await reveal.focus();
      await page.keyboard.press('Enter');
      await reveal.waitFor({state:'hidden'});
      assert.equal((await request(`api/bead-boards/${next}`)).board.revealed, true);
      const third = await create();
      await page.evaluate(id => openBoard(id), third);
      assert(await reveal.isEnabled(), 'successful reveal must not disable the next gift');
      for (const mode of ['together', 'separate']) {
        await page.evaluate(m => {current.mode=m;render();}, mode);
        assert(!(await reveal.isVisible()));
      }
      assert.deepEqual(errors, []);
      await page.close();
    }
    console.log('PASS: gift finishing/gallery/reveal, receiver denial, retry, reuse, touch and keyboard at 360/430/1280');
  } finally {
    await browser?.close();
    await api.close();
  }
})().catch(error => {console.error(error);process.exitCode=1;});
