// node tests_toy/jungle_author_stats_ui.cjs [--browser]
// Browser mode requires Playwright + Chromium; every HTTP request is intercepted.
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const root = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(root, 'jungle_author_stats.html'), 'utf8');
const app = fs.readFileSync(path.join(root, 'jungle_author_stats.js'), 'utf8');
const url = 'https://jungle.invalid/jungle/author-stats';
const report = (range, operations = 3, current_saves = 21) => ({
  range, operations, ai_users: operations ? 1 : 0, lifecycle: {
    new: operations, death: operations ? 1 : 0, recover: 0, avg_survival_hours: operations ? 13.5 : null,
    by_difficulty: Object.fromEntries(['tourist','walk','welcome','king','green_hell','custom'].map(mode =>
      [mode, {new: mode === 'welcome' ? operations : 0, death: mode === 'welcome' && operations ? 1 : 0, recover: 0}])),
    death_causes: {dehydration: operations ? 1 : 0},
  },
  current_saves, generated_at: '2026-12-10T12:00:00+00:00',
});

async function states() {
  const {JSDOM} = require('jsdom');
  const dom = new JSDOM(html, {url, runScripts: 'outside-only', pretendToBeVisual: true});
  const win = dom.window;
  try {
    const el = id => win.document.getElementById(id);
    const requests = [];
    // Resolve even aborted fetches to verify that stale callbacks cannot repaint.
    win.fetch = (path, options) => new Promise(resolve => requests.push({path, options, resolve}));
    const settle = () => new Promise(resolve => setImmediate(resolve));
    async function answer(which, data, status = 200) {
      which.resolve({ok: status === 200, status, json: async () => data});
      await settle();
    }
    function next(endpoint) {
      const req = requests.shift();
      assert.equal(req?.path, '/jungle/author-stats/' + endpoint);
      assert.equal(req.options.cache, 'no-store');
      assert.equal(req.options.credentials, 'omit');
      return req;
    }
    function change(period) {
      el('range').value = period;
      el('range').dispatchEvent(new win.Event('change'));
    }
    function login(token) {
      win.localStorage.setItem('cedartoy_token', token);
      win.dispatchEvent(new win.StorageEvent('storage', {key: 'cedartoy_token'}));
    }
    function cleared() {
      assert.equal(el('modes').children.length, 0);
      assert.ok(el('lifecycle').hidden);
      assert.ok(el('toolbar').hidden && el('activity').hidden && el('snapshot').hidden);
      assert.equal(el('ai_users').textContent + el('current_saves').textContent, '');
    }

    win.eval(app);
    cleared();
    assert.equal(requests.length, 0);
    login('fixture-a');
    await answer(next('access'), {}, 403);
    cleared();
    assert.equal(requests.length, 0);
    login('fixture-a');
    const access = next('access');
    assert.equal(access.options.headers.Authorization, 'Bearer fixture-a');
    await answer(access, {allowed: true});
    const old = next('stats');
    change('1h');
    await answer(next('stats'), report('1h', 0, 0));
    assert.match(el('status').textContent, /暂无有效操作/);
    assert.equal(el('current_saves').textContent, '0');
    await answer(old, report('7d', 99));
    assert.equal(el('operations').textContent, '0');

    change('30d');
    await answer(next('stats'), {}, 503);
    assert.ok(el('activity').hidden && !el('retry').hidden);
    assert.doesNotMatch(el('status').textContent, /暂无有效操作/);
    el('retry').click();
    await answer(next('stats'), report('30d', 12, null));
    assert.equal(el('operations').textContent, '12');
    assert.match(el('causes').textContent, /脱水 1/);
    assert.match(el('duration').textContent, /13.5 小时/);
    assert.match(el('current_saves').textContent, /无法读取/);
    change('24h');
    const late = next('stats');
    change('14d');
    await answer(next('stats'), {}, 403);
    await answer(late, report('24h', 99));
    cleared();
    assert.match(el('status').textContent, /无权查看/);

    login('fixture-a');
    await answer(next('access'), {allowed: true});
    const oldIdentity = next('stats');
    login('fixture-b');
    await answer(next('access'), {}, 401);
    await answer(oldIdentity, report('14d'));
    cleared();
    login('fixture-a');
    const beforeLeave = next('access');
    win.dispatchEvent(new win.Event('pagehide'));
    await answer(beforeLeave, {allowed: true});
    cleared();
    assert.equal(requests.length, 0);
  } finally { win.close(); }
  console.log('DOM state, credential changes, revocation, late replies, empty/error and retry passed');
}

async function layout() {
  const {chromium} = require('playwright');
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH || undefined});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', err => errors.push(err.message));
    await page.addInitScript(() => localStorage.setItem('cedartoy_token', 'fixture-only'));
    let denied = false;
    await page.route('**/*', async route => {
      const req = route.request();
      if (req.url() === url) return route.fulfill({contentType: 'text/html', body: html});
      if (req.url() === url + '/app.js') return route.fulfill({contentType: 'text/javascript', body: app});
      if (req.url() === url + '/access') return route.fulfill({json: {allowed: true}});
      if (req.url() === url + '/stats') {
        return route.fulfill(denied ? {status: 403, json: {error: 'fixture'}} :
          {json: report(req.postDataJSON().range, 1234)});
      }
      return route.abort();
    });
    await page.goto(url);
    await page.locator('#activity').waitFor();
    for (const width of [320, 360, 390, 430, 1280]) {
      await page.setViewportSize({width, height: 844});
      const sizes = await page.evaluate(() => {
        const rect = selector => document.querySelector(selector).getBoundingClientRect();
        return {
          width: document.documentElement.scrollWidth, left: rect('main').left, right: rect('main').right,
          tableLeft: rect('table').left, tableRight: rect('table').right,
          touch: rect('select').height, link: rect('a').height,
          font: getComputedStyle(document.querySelector('table')).fontSize,
          clipped: [...document.querySelectorAll('th,td')].some(el => el.scrollWidth > el.clientWidth),
        };
      });
      assert.equal(sizes.width, width);
      assert.ok(sizes.left >= 12 && sizes.right <= width - 12);
      assert.ok(sizes.tableLeft >= sizes.left && sizes.tableRight <= sizes.right && !sizes.clipped);
      assert.ok(Math.min(sizes.touch, sizes.link) >= (width <= 520 ? 44 : 36));
      assert.equal(sizes.font, '13px');
      if (process.env.SCREENSHOT_DIR) {
        await page.screenshot({path: path.join(process.env.SCREENSHOT_DIR, 'jungle-' + width + '.png')});
      }
    }
    denied = true;
    await page.locator('#range').selectOption('1h');
    await page.locator('#toolbar').waitFor({state: 'hidden'});
    assert.equal(await page.locator('#operations').textContent(), '');
    assert.deepEqual(errors, []);
  } finally { await browser.close(); }
  console.log('Browser layout passed at 320, 360, 390, 430 and 1280px');
}

(async () => {
  await states();
  if (process.argv.includes('--browser')) await layout();
})().catch(err => { console.error(err); process.exitCode = 1; });
