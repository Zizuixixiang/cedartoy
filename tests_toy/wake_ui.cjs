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
const title = '标题'.repeat(60);
const note = '<img onerror=alert(1)>'.padEnd(300, '文');

function fixture() {
  const state = {role: 'author', failed: false};
  state.reply = (url, data = {}) => {
    if (url === '/api/auth/me') return [200, {user: {id: 101, username: '测试作者'}, bindings: []}];
    if (url === '/api/auth/favorites') return [200, {self: {games: []}}];
    if (url === '/api/games/stats') return [200, {wake: {metric: 3, metric_label: '存档数'}}];
    if (!url.startsWith(route + '/')) return [200, {}];
    if (state.role === 'player') return [403, {}];
    if (url.endsWith('/access')) return [200, {allowed: true, author: state.role === 'author'}];
    if (state.failed) return [503, {}];
    if (url.endsWith('/stats')) return [200, {players: 7, finished: 3, endings: {last: 2, off: 1, bankrupt: 0}}];
    if (state.role !== 'author') return [403, {}];
    if (url.endsWith('/csv')) return [200, 'turn,ended\r\n1,0\r\n'];
    return [200, {page: data.page, pages: 2, items: [{title: data.page === 1 ? title : null, comment: note}]}];
  };
  return state;
}

async function domTests() {
  const {JSDOM} = require('jsdom');
  for (const width of [360, 430, 1280]) {
    const state = fixture();
    const options = {url: origin, runScripts: 'dangerously', pretendToBeVisual: true,
      beforeParse(w) {
        w.localStorage.setItem('cedartoy_token', 'fixture');
        w.matchMedia = query => ({matches: width < 600 && query.includes('max-width: 599px'), addEventListener() {}});
        w.fetch = async (url, opts = {}) => {
          const [status, body] = state.reply(url, JSON.parse(opts.body || '{}'));
          return {ok: status === 200, status, json: async () => body};
        };
      }};
    const tick = () => new Promise(resolve => setTimeout(resolve, 20));
    const catalog = new JSDOM(home, options);
    try {
      await tick();
      const w = catalog.window, doc = w.document;
      w.selectGame('wake', true);
      await tick();
      const entries = [...doc.querySelectorAll('[data-game-stats-entry]')];
      assert.ok(entries.every(entry => entry.style.display !== 'none'));
      assert.equal(doc.querySelector('#enterButton').style.visibility, 'hidden');
      assert.match(doc.querySelector('#detailGlyph img').src, /wake\.svg/);
      state.role = 'player';
      await w.refreshGameStatsAccess(true);
      assert.ok(entries.every(entry => entry.style.display === 'none'));
    } finally { catalog.window.close(); }
    state.role = 'author';
    const stats = new JSDOM(statsHtml, options);
    try {
      const w = stats.window, el = id => w.document.getElementById(id);
      w.eval(app);
      await tick();
      assert.equal(el('players').textContent, '7');
      assert.match(el('endings').textContent, /66\.7%/);
      assert.equal(el('items').querySelector('img'), null);
      assert.ok(el('items').textContent.includes(title));
      assert.equal(el('export').hidden, false);
      el('next').click();
      await tick();
      assert.match(el('items').textContent, /留白/);
      el('range').value = '1h';
      el('range').dispatchEvent(new w.Event('change'));
      await tick();
      assert.match(el('page').textContent, /第 1/);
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
      assert.equal(el('items').textContent, '');
      state.role = 'player';
      el('range').dispatchEvent(new w.Event('change'));
      await tick();
      assert.equal(el('report').hidden, true);
    } finally { stats.window.close(); }
  }
  console.log('DOM passed: 360/430/1280 viewport branches, homepage access, pagination, errors and revocation.');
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
      await entry.click();
      await page.locator('#private').waitFor();
      assert.equal(await page.locator('#export').isVisible(), true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.ok((await page.locator('#range').boundingBox()).height >= (width < 521 ? 44 : 36));
      if (process.env.SCREENSHOT_DIR) await page.screenshot({fullPage: true, path: path.join(process.env.SCREENSHOT_DIR, 'wake-stats-' + width + '.png')});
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
