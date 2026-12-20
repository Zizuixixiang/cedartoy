// JSDOM covers interactions. --browser additionally measures the rendered UI at three widths.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const origin = 'https://wake.invalid';
const route = '/wake/author-stats';
const read = file => fs.readFileSync(path.join(root, file), 'utf8');
const statsHtml = read('wake_author_stats.html');
const app = read('wake_author_stats.js');
const home = read('index.html');
const title = '晚安🌙\n' + '结局标题'.repeat(27);
const note = '第一行🌸\n<img onerror=alert(1)>\n'.padEnd(298, '文');
const updated = 1792400000;

function fixture() {
  const state = {role: 'author', failed: false, count: 11, feedback: []};
  state.reply = (url, data = {}) => {
    if (url === '/api/auth/me') return [200, {user: {id: 101, username: '测试作者'}, bindings: []}];
    if (url === '/api/auth/favorites') return [200, {self: {games: []}}];
    if (url === '/api/games/stats') return [200, {wake: {metric: 3, metric_label: '存档数'}}];
    if (url === '/api/candle/feedback?access=1') return [200, {allowed: true}];
    if (url.startsWith('/api/candle/feedback?page=')) return [200, {page: 1, pages: 1, total: 1,
      items: [{created_at: updated, chosen: 1, comment: '原反馈'}]}];
    if (!url.startsWith(route + '/')) return [200, {}];
    if (state.role === 'player') return [403, {}];
    if (url.endsWith('/access')) return [200, {allowed: true, author: state.role === 'author'}];
    if (state.failed) return [503, {}];
    if (url.endsWith('/stats')) return [200, {players: 7, finished: 3, endings: {last: 2, off: 1, bankrupt: 0}}];
    if (state.role !== 'author') return [403, {}];
    if (url.endsWith('/csv')) return [200, '唤醒数,通关\r\n1,否\r\n'];
    assert.equal(url, route + '/feedback');
    state.feedback.push(data);
    const items = Array.from({length: state.count}, (_, i) => ({updated: updated - i,
      title: i < 10 ? title + i : null, comment: i < 10 && !state.silent ? note + i : ''}));
    return [200, {page: data.page, pages: Math.max(1, Math.ceil(items.length / 10)),
      items: items.slice((data.page - 1) * 10, data.page * 10)}];
  };
  return state;
}

async function domTests() {
  const {JSDOM} = require('jsdom');
  for (const width of [360, 430, 1280]) {
    const state = fixture();
    const options = {url: origin, runScripts: 'dangerously', pretendToBeVisual: true,
      beforeParse(w) {
        const interval = w.setInterval.bind(w);
        w.setInterval = (fn, ms) => {
          if (ms === 60000) state.refresh = fn;
          return interval(fn, ms);
        };
        w.localStorage.setItem('cedartoy_token', 'fixture');
        w.matchMedia = query => ({matches: width < 600 && query.includes('max-width: 599px'), addEventListener() {}});
        w.fetch = async (url, opts = {}) => {
          const [status, body] = state.reply(url, JSON.parse(opts.body || '{}'));
          if (state.holdFeedback && url === route + '/feedback') {
            await new Promise(resolve => { state.release = resolve; });
          }
          return {ok: status === 200, status, json: async () => body};
        };
      }};
    const tick = () => new Promise(resolve => setTimeout(resolve, 20));
    const catalog = new JSDOM(home, options);
    try {
      await tick();
      const w = catalog.window, doc = w.document;
      w.eval(app + '\nwindow.createWakeFeedback = createWakeFeedback;');
      w.selectGame('wake', true);
      await tick();
      const entries = [...doc.querySelectorAll('[data-game-stats-entry]')];
      assert.ok(entries.every(entry => entry.style.display !== 'none'));
      const entry = doc.querySelector(width < 600 ? '#drawerEnter' : '#enterButton');
      assert.equal(entry.style.visibility, '');
      assert.equal(entry.textContent, '查看反馈');
      assert.match(doc.querySelector('#detailGlyph img').src, /wake\.svg/);
      assert.equal(state.feedback.length, 0);
      state.count = 1;
      entry.focus();
      entry.click();
      await tick();
      const list = doc.querySelector('#candleFeedbackContent');
      assert.equal(doc.querySelector('#candleFeedbackTitle').textContent, '《Wake》· 反馈');
      assert.deepEqual(state.feedback.at(-1), {range: 'all', page: 1});
      assert.equal(list.children.length, 1);
      assert.equal(doc.querySelector('#candleFeedbackNext').disabled, true);
      assert.equal(list.firstChild.open, false);
      list.querySelector('summary').click();
      assert.equal(list.firstChild.open, true);
      assert.equal(list.querySelector('p').textContent, note + '0');
      await state.refresh();
      await tick();
      assert.equal(list.firstChild.open, true);
      list.querySelector('summary').click();
      assert.equal(list.firstChild.open, false);
      doc.querySelector('#candleFeedbackClose').click();
      assert.equal(doc.activeElement, entry);
      state.silent = true;
      entry.click();
      await tick();
      list.querySelector('summary').click();
      assert.equal(list.querySelector('details[open] strong').textContent, title + '0');
      assert.equal(list.querySelector('p'), null);
      state.silent = false;
      state.role = 'admin';
      await w.refreshGameStatsAccess(true);
      assert.equal(list.textContent, '');
      assert.equal(entry.style.visibility, 'hidden');
      assert.ok(entries.every(entry => entry.style.display !== 'none'));
      state.role = 'author';
      await w.refreshGameStatsAccess(true);
      state.holdFeedback = true;
      entry.click();
      await tick();
      state.role = 'player';
      w.localStorage.setItem('cedartoy_token', 'player');
      w.dispatchEvent(new w.StorageEvent('storage', {key: 'cedartoy_token'}));
      state.release();
      state.holdFeedback = false;
      await tick();
      assert.equal(list.textContent, '');
      assert.equal(doc.querySelector('#candleFeedbackModal').classList.contains('show'), false);
      assert.ok(entries.every(entry => entry.style.display === 'none'));
      w.selectGame('candle', true);
      await tick();
      entry.click();
      await tick();
      assert.equal(doc.querySelector('#candleFeedbackTitle').textContent, '《烛》· 反馈');
      list.querySelector('summary').click();
      assert.equal(list.querySelector('details[open] p').textContent, '原反馈');
    } finally { catalog.window.close(); }
    state.role = 'author';
    state.count = 11;
    state.feedback = [];
    const stats = new JSDOM(statsHtml, {...options, url: origin + route});
    try {
      const w = stats.window, el = id => w.document.getElementById(id);
      w.eval(app);
      await tick();
      assert.equal(el('players').textContent, '7');
      assert.match(el('endings').textContent, /66\.7%/);
      assert.equal(state.feedback.length, 0);
      assert.equal(el('export').hidden, false);
      const list = el('candleFeedbackContent'), modal = el('candleFeedbackModal');
      el('range').value = '1h';
      el('range').dispatchEvent(new w.Event('change'));
      await tick();
      state.failed = true;
      el('private').click();
      await tick();
      assert.equal(el('candleFeedbackRetry').hidden, false);
      state.failed = false;
      el('candleFeedbackRetry').click();
      await tick();
      assert.deepEqual(state.feedback.at(-1), {range: '1h', page: 1});
      assert.equal(list.children.length, 10);
      assert.equal(list.querySelector('img'), null);
      assert.equal(list.querySelectorAll('details[open]').length, 0);
      for (const [i, entry] of [...list.children].entries()) {
        entry.querySelector('summary').click();
        assert.equal(entry.open, true);
        assert.equal(entry.querySelector('strong').textContent, title + i);
        assert.equal(entry.querySelector('p').textContent, note + i);
        assert.equal(entry.querySelector('time').dateTime, new Date((updated-i)*1000).toISOString());
      }
      list.scrollTop = 120;
      state.refresh();
      await tick();
      assert.equal(list.querySelectorAll('details[open]').length, 10);
      assert.equal(list.scrollTop, 120);
      assert.equal(state.feedback.length, 1);
      el('candleFeedbackNext').click();
      await tick();
      assert.deepEqual(state.feedback.at(-1), {range: '1h', page: 2});
      assert.equal(list.scrollTop, 0);
      assert.equal(list.children.length, 1);
      assert.match(list.textContent, /留白未留言/);
      list.querySelector('summary').click();
      assert.equal(list.querySelector('p'), null);
      el('candleFeedbackPrev').click();
      await tick();
      assert.equal(list.children.length, 10);
      assert.equal(list.querySelectorAll('details[open]').length, 0);
      state.role = 'admin';
      state.refresh();
      await tick();
      assert.equal(list.textContent, '');
      assert.equal(modal.classList.contains('show'), false);
      assert.equal(el('private').hidden, true);
      state.failed = true;
      el('range').dispatchEvent(new w.Event('change'));
      await tick();
      assert.equal(el('report').hidden, true);
      assert.equal(el('retry').hidden, false);
      state.failed = false;
      state.role = 'admin';
      el('retry').click();
      await tick();
      assert.equal(el('report').hidden, false);
      assert.equal(el('private').hidden, true);
      assert.equal(el('export').hidden, true);
      assert.equal(list.textContent, '');
      state.role = 'author';
      state.refresh();
      await tick();
      el('private').click();
      await tick();
      assert.equal(list.children.length, 10);
      state.role = 'player';
      w.localStorage.setItem('cedartoy_token', 'player');
      w.dispatchEvent(new w.StorageEvent('storage', {key: 'cedartoy_token'}));
      assert.equal(list.textContent, '');
      assert.equal(modal.classList.contains('show'), false);
      await tick();
      assert.equal(el('report').hidden, true);
    } finally { stats.window.close(); }
  }
  console.log('DOM passed: 360/430/1280 viewport branches, homepage access, pagination, errors and revocation.');
}

async function checkRenderedFeedback(page, opener, width, count, surface) {
  await opener.click();
  const modal = page.locator('#candleFeedbackModal');
  const list = modal.locator('#candleFeedbackContent');
  const rows = list.locator('details');
  await page.waitForFunction(n => document.querySelectorAll('#candleFeedbackContent details').length === n, count);
  assert.equal(await modal.locator('h2').innerText(), '《Wake》· 反馈');
  const first = rows.first();
  const titleBox = first.locator('.ending-title');
  assert.ok(await titleBox.evaluate(n => n.scrollWidth > n.clientWidth && getComputedStyle(n).textOverflow === 'ellipsis'));
  const box = await modal.locator('.modal-box').boundingBox();
  assert.ok(box.x >= 16 && Math.abs(2 * box.x + box.width - width) <= 2);
  assert.ok(Math.abs(2 * box.y + box.height - page.viewportSize().height) <= 2);
  const head = await modal.locator('h2').boundingBox(), footer = await modal.locator('nav').boundingBox();
  await first.locator('summary').focus();
  await page.keyboard.press('Enter');
  assert.equal(await first.locator('p').innerText(), note + '0');
  assert.ok(await titleBox.evaluate(n => n.scrollWidth <= n.clientWidth && getComputedStyle(n).whiteSpace === 'pre-wrap'));
  if (process.env.SCREENSHOT_DIR) await page.screenshot({path: path.join(process.env.SCREENSHOT_DIR, surface + '-feedback-' + width + '.png')});
  await first.locator('summary').click();
  assert.equal(await first.getAttribute('open'), null);
  if (count === 10) {
    for (const summary of await rows.locator('summary').all()) await summary.click();
    assert.equal(await rows.locator('p:visible').count(), 10);
    assert.ok(await list.evaluate(n => {
      n.scrollTop = n.scrollHeight;
      return n.scrollTop > 0 && n.scrollWidth <= n.clientWidth;
    }));
    assert.deepEqual(await modal.locator('h2').boundingBox(), head);
    assert.deepEqual(await modal.locator('nav').boundingBox(), footer);
    await modal.getByText('下一页', {exact: true}).click();
    await list.getByText('未留言').waitFor();
    assert.equal(await list.evaluate(n => n.scrollTop), 0);
    assert.equal(await rows.count(), 1);
    await rows.locator('summary').click();
    assert.equal(await rows.locator('p').count(), 0);
    await modal.getByText('上一页', {exact: true}).click();
    await list.locator('details:nth-child(10)').waitFor();
    assert.equal(await list.locator('details[open]').count(), 0);
  }
  await modal.getByText('关闭', {exact: true}).click();
  assert.equal(await modal.isVisible(), false);
  assert.equal(await opener.evaluate(n => n === document.activeElement), true);
}

async function browserTests() {
  const {chromium} = require('playwright');
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH, args: ['--no-sandbox']});
  try {
    for (const width of [360, 430, 1280]) {
      const page = await browser.newPage({viewport: {width, height: 844}});
      const fixtureState = fixture();
      await page.addInitScript(() => localStorage.setItem('cedartoy_token', 'fixture'));
      await page.route('**/*', async r => {
        const url = new URL(r.request().url()).pathname;
        if (url === '/') return r.fulfill({contentType: 'text/html', body: home});
        if (url === route) return r.fulfill({contentType: 'text/html', body: statsHtml});
        if (url === route + '/app.js') return r.fulfill({contentType: 'text/javascript', body: app});
        if (/^\/assets\/icons\/[a-zA-Z0-9_.-]+$/.test(url) && fs.existsSync(path.join(root, url))) {
          return r.fulfill({path: path.join(root, url)});
        }
        const [status, body] = fixtureState.reply(url, r.request().postDataJSON() || {});
        if (url.endsWith('/csv')) return r.fulfill({status, contentType: 'text/csv', body});
        return r.fulfill({status, json: body});
      });
      await page.goto(origin);
      await page.evaluate(() => selectGame('wake', true));
      const entry = page.locator('[data-game-stats]:visible').first();
      await entry.waitFor();
      if (process.env.SCREENSHOT_DIR) await page.screenshot({path: path.join(process.env.SCREENSHOT_DIR, 'wake-home-' + width + '.png')});
      fixtureState.count = 1;
      const feedbackEntry = page.getByRole('button', {name: '查看反馈', exact: true}).filter({visible: true}).first();
      await checkRenderedFeedback(page, feedbackEntry, width, 1, 'home');
      fixtureState.count = 11;
      await entry.click();
      await page.locator('#private').waitFor();
      assert.equal(await page.locator('#export').isVisible(), true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.ok((await page.locator('#range').boundingBox()).height >= (width < 521 ? 44 : 36));
      if (process.env.SCREENSHOT_DIR) await page.screenshot({fullPage: true, path: path.join(process.env.SCREENSHOT_DIR, 'wake-stats-' + width + '.png')});
      await page.locator('#range').selectOption('1h');
      await checkRenderedFeedback(page, page.locator('#private'), width, 10, 'stats');
      assert.deepEqual(fixtureState.feedback.at(-1), {range: '1h', page: 1});
      const download = page.waitForEvent('download');
      await page.locator('#export').click();
      assert.equal((await download).suggestedFilename(), 'wake-runs.csv');
      await page.close();
    }
  } finally { await browser.close(); }
  console.log('Browser passed: homepage and author view at 360, 430 and 1280px, CSV download.');
}

(async () => {
  await domTests();
  if (process.argv.includes('--browser')) await browserTests();
})().catch(err => { console.error(err); process.exitCode = 1; });
