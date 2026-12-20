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
const multiple = {players: 7, finished: 2, total_runs: 9, ongoing_runs: 6, ended_runs: 3,
  endings: {last: 2, off: 1, bankrupt: 0},
  milestones: {replica_exists: 2, sealed: 1, project_complete: 0, wake_off: 3},
  percentages: {last: 66.7, off: 33.3, bankrupt: 0, replica_exists: 66.7, sealed: 33.3, project_complete: 0, wake_off: 100},
  averages: {turn: 20.33, gig_income: 2.5, balance: -1.25}};
function smallSample(finished) {
  const fill = (group, value) => Object.fromEntries(Object.keys(multiple[group]).map(key => [key, value]));
  return {players: finished, finished, total_runs: finished, ended_runs: finished, ongoing_runs: 0,
    endings: {...fill('endings', 0), last: finished}, milestones: fill('milestones', 0),
    percentages: {...fill('percentages', finished ? 0 : null), last: finished ? 100 : null},
    averages: fill('averages', finished ? '样本不足' : null)};
}

function fixture() {
  const state = {role: 'author', failed: false, count: 11, feedback: [], summary: multiple};
  state.reply = (url, data = {}) => {
    if (url === '/api/auth/me') return [200, {user: {id: 101, username: '测试作者'}, bindings: []}];
    if (url === '/api/auth/favorites') return [200, {self: {games: []}}];
    if (url === '/api/games/stats') return [200, {wake: {metric: 3, metric_label: '存档数'}}];
    if (!url.startsWith(route + '/')) return [200, {}];
    if (state.role === 'player') return [403, {}];
    if (url.endsWith('/access')) return [200, {allowed: true, author: state.role === 'author'}];
    if (state.failed) return [503, {}];
    if (url.endsWith('/stats')) return [200, {range: data.range, ...state.summary}];
    if (state.role !== 'author') return [403, {}];
    if (url.endsWith('/csv')) {
      // Use the real formatter so the rendered labels, values and percentages are
      // compared with the same download that the server would send for this report.
      const {execFileSync} = require('node:child_process');
      const csv = execFileSync('python3', ['-B', '-c',
        'import json, sys, wake_runs; sys.stdout.write(wake_runs.export_csv(json.load(sys.stdin)))'],
        {cwd: root, input: JSON.stringify({range: data.range, ...state.summary}), encoding: 'utf8'});
      return [200, csv];
    }
    assert.equal(url, route + '/feedback');
    state.feedback.push(data);
    if (state.feedbackFailed) return [503, {}];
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
          return {ok: status === 200, status, json: async () => body, blob: async () => new w.Blob([body])};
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
      const entry = doc.querySelector(width < 600 ? '#drawerEnter' : '#enterButton');
      assert.equal(entry.style.visibility, 'hidden');
      assert.match(doc.querySelector('#detailGlyph img').src, /wake\.svg/);
      assert.equal(state.feedback.length, 0);
      state.role = 'player';
      await w.refreshGameStatsAccess(true);
      assert.ok(entries.every(entry => entry.style.display === 'none'));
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
      assert.deepEqual(state.feedback, [{range: '7d', page: 1}]);
      assert.equal(el('feedback-list').children.length, 10);
      assert.equal(el('export').hidden, false);
      assert.equal(el('runs'), null);
      assert.equal(el('ended_runs').textContent, '3');
      assert.equal(el('balance').textContent, '-1.25 元');
      let download;
      w.URL.createObjectURL = () => 'blob:fixture';
      w.URL.revokeObjectURL = () => {};
      w.HTMLAnchorElement.prototype.click = function() { download = this.download; };
      el('export').click();
      await tick();
      assert.equal(download, 'Wake-统计汇总-7d.csv');
      const list = el('feedback-list');
      assert.equal(el('feedback-heading').textContent, '结局标题与留言');
      assert.equal(el('endings').closest('section').nextElementSibling, el('private'));
      assert.equal(el('private').nextElementSibling, null);
      assert.equal(el('feedback-pages').parentElement, list.parentElement);
      assert.equal(w.document.querySelector('[role="dialog"],dialog'), null);
      state.feedbackFailed = true;
      el('range').value = '1h';
      el('range').dispatchEvent(new w.Event('change'));
      await tick();
      assert.equal(el('feedback-retry').hidden, false);
      state.feedbackFailed = false;
      el('feedback-retry').click();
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
      const calls = state.feedback.length;
      list.scrollTop = 120;
      state.refresh();
      await tick();
      assert.equal(list.querySelectorAll('details[open]').length, 10);
      assert.equal(list.scrollTop, 120);
      assert.equal(state.feedback.length, calls);
      el('feedback-next').click();
      await tick();
      assert.deepEqual(state.feedback.at(-1), {range: '1h', page: 2});
      assert.equal(list.scrollTop, 0);
      assert.equal(list.children.length, 1);
      assert.match(list.textContent, /留白未留言/);
      list.querySelector('summary').click();
      assert.equal(list.querySelector('p'), null);
      el('feedback-prev').click();
      await tick();
      assert.equal(list.children.length, 10);
      assert.equal(list.querySelectorAll('details[open]').length, 0);
      state.role = 'admin';
      state.refresh();
      await tick();
      assert.equal(list.textContent, '');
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
      assert.equal(list.children.length, 10);
      state.holdFeedback = true;
      el('feedback-next').click();
      await tick();
      state.role = 'player';
      w.localStorage.setItem('cedartoy_token', 'player');
      w.dispatchEvent(new w.StorageEvent('storage', {key: 'cedartoy_token'}));
      assert.equal(list.textContent, '');
      state.release();
      await tick();
      assert.equal(el('report').hidden, true);
      assert.equal(el('balance').textContent, '');
      assert.equal(el('milestones').textContent, '');
    } finally { stats.window.close(); }
  }
  console.log('DOM passed: 360/430/1280 viewport branches, homepage access, pagination, errors and revocation.');
}

async function checkRenderedFeedback(page, width) {
  const panel = page.locator('#private'), list = panel.locator('#feedback-list');
  const first = list.locator('details').first(), titleBox = first.locator('strong');
  await list.locator('details:nth-child(10)').waitFor();
  assert.ok(await titleBox.evaluate(n => n.scrollWidth > n.clientWidth && getComputedStyle(n).textOverflow === 'ellipsis'));
  await first.locator('summary').focus();
  await page.keyboard.press('Enter');
  assert.equal(await first.locator('p').innerText(), note + '0');
  assert.ok(await titleBox.evaluate(n => n.scrollWidth <= n.clientWidth && getComputedStyle(n).whiteSpace === 'pre-wrap'));
  if (process.env.SCREENSHOT_DIR) await panel.screenshot({path: path.join(process.env.SCREENSHOT_DIR, 'feedback-' + width + '.png')});
  await first.locator('summary').click();
  assert.equal(await first.getAttribute('open'), null);
  for (const summary of await list.locator('summary').all()) await summary.click();
  const footer = panel.locator('nav'), before = await footer.boundingBox();
  assert.ok(await list.evaluate(n => {
    n.scrollTop = n.scrollHeight;
    return n.scrollTop > 0 && n.scrollWidth <= n.clientWidth;
  }));
  const pos = await list.evaluate(n => n.scrollTop);
  await page.evaluate(() => window.refreshStats());
  assert.equal(await list.locator('details[open]').count(), 10);
  assert.equal(await list.evaluate(n => n.scrollTop), pos);
  assert.deepEqual(await footer.boundingBox(), before);
  await footer.getByText('下一页', {exact: true}).click();
  await list.getByText('未留言').waitFor();
  assert.equal(await list.evaluate(n => n.scrollTop), 0);
  assert.equal(await list.locator('details').count(), 1);
  await list.locator('summary').click();
  assert.equal(await list.locator('p').count(), 0);
  await footer.getByText('上一页', {exact: true}).click();
  await list.locator('details:nth-child(10)').waitFor();
  assert.equal(await list.locator('details[open]').count(), 0);
}

async function browserTests() {
  const {chromium} = require('playwright');
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_PATH, args: ['--no-sandbox']});
  try {
    for (const width of [360, 430, 1280]) {
      const page = await browser.newPage({viewport: {width, height: 844}});
      const fixtureState = fixture();
      await page.addInitScript(() => {
        localStorage.setItem('cedartoy_token', 'fixture');
        const interval = window.setInterval.bind(window);
        window.setInterval = (fn, ms, ...args) => {
          if (ms === 60000) window.refreshStats = fn;
          return interval(fn, ms, ...args);
        };
      });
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
      assert.equal(await page.getByRole('button', {name: '查看反馈', exact: true}).count(), 0);
      await entry.click();
      await page.locator('#private').waitFor();
      assert.equal(await page.locator('#export').isVisible(), true);
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), width);
      assert.ok((await page.locator('#range').boundingBox()).height >= (width < 521 ? 44 : 36));
      const summary = page.getByRole('region', {name: '结局统计'});
      assert.equal(await summary.locator('tbody tr').count(), 7);
      assert.equal(await page.locator('#runs').count(), 0);
      assert.equal(await page.locator('#balance').innerText(), '-1.25 元');
      assert.ok(await summary.evaluate(n => n.scrollWidth <= n.clientWidth));
      if (process.env.SCREENSHOT_DIR) await page.screenshot({fullPage: true, path: path.join(process.env.SCREENSHOT_DIR, 'wake-stats-' + width + '.png')});
      fixtureState.summary = smallSample(0);
      fixtureState.count = 0;
      await page.locator('#range').selectOption('all');
      await page.locator('#turn').getByText('—', {exact: true}).waitFor();
      assert.deepEqual(await summary.locator('tbody tr td:last-child').allTextContents(), Array(7).fill('—'));
      await page.locator('#feedback-status').getByText('所选时段暂无结局标题与留言。').waitFor();
      assert.equal(await page.locator('#feedback-list details').count(), 0);
      assert.equal(await page.locator('#feedback-pages').isVisible(), false);
      fixtureState.summary = smallSample(1);
      fixtureState.count = 1;
      fixtureState.silent = true;
      await page.locator('#range').selectOption('24h');
      await page.locator('#turn').getByText('样本不足').waitFor();
      assert.deepEqual(await summary.locator('dd').allTextContents(), Array(3).fill('样本不足'));
      await page.locator('#feedback-list summary').waitFor();
      assert.equal(await page.locator('#feedback-list details').count(), 1);
      assert.equal(await page.locator('#feedback-pages').isVisible(), false);
      const single = page.locator('#feedback-list details');
      await single.locator('summary').click();
      assert.equal(await single.locator('strong').innerText(), title + '0');
      assert.equal(await single.locator('p').count(), 0);
      fixtureState.summary = multiple;
      fixtureState.count = 11;
      fixtureState.silent = false;
      await page.locator('#range').selectOption('1h');
      await checkRenderedFeedback(page, width);
      assert.deepEqual(fixtureState.feedback.at(-1), {range: '1h', page: 1});
      const download = page.waitForEvent('download');
      await page.locator('#export').click();
      const csv = await download;
      assert.equal(csv.suggestedFilename(), 'Wake-统计汇总-1h.csv');
      const csvRows = fs.readFileSync(await csv.path(), 'utf8').trimEnd().split('\r\n').map(r => r.split(','));
      assert.deepEqual(csvRows.shift(), ['统计时段', '指标', '统计值', '占已结束局比例']);
      const display = await page.evaluate(() => {
        const metrics = [...document.querySelectorAll('.metrics > div')].map(n => [n.firstElementChild.innerText, n.lastElementChild.innerText, '']);
        const table = [...document.querySelectorAll('#endings tr, #milestones tr')].map(tr => [...tr.cells].map(c => c.innerText));
        const averages = [...document.querySelectorAll('.averages > div')].map(n => {
          const [value, unit] = n.lastElementChild.innerText.split(' ');
          return [n.firstElementChild.innerText + '（' + unit + '）', value, ''];
        });
        return [...metrics, ...table, ...averages];
      });
      assert.deepEqual(csvRows, display.map(row => ['1 小时', ...row]));
      await page.close();
    }
  } finally { await browser.close(); }
  console.log('Browser passed: homepage and author view at 360, 430 and 1280px, CSV download.');
}

(async () => {
  await domTests();
  if (process.argv.includes('--browser')) await browserTests();
})().catch(err => { console.error(err); process.exitCode = 1; });
