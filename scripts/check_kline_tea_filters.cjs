// Run with the project's jsdom and Node 22. The fixture contains only synthetic counts.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {JSDOM} = require('jsdom');

process.env.TZ = 'America/Los_Angeles';
const read = name => readFileSync(join(__dirname, '../kline_tea', name), 'utf8');
const dom = new JSDOM(read('stats.html'), {
  url:'https://tea.invalid/kline-tea/author-stats', runScripts:'outside-only', pretendToBeVisual:true
});
const {window} = dom;
const {document} = window;
const queries = [], downloads = [];
const modes = ['all', 'human_solo', 'agent_solo', 'sync', 'independent'];
const tick = () => new Promise(resolve => setImmediate(resolve));
function report(query) {
  const all = query.mode === 'all';
  const visits = {eligible:0,returned:null,rate:null};
  const summary = {active:1, first:1, human:{active:1,first:1}, ai:{active:0,first:0},
    started:0, done:0, completion:null, next_day:visits, day7:visits, note:'按账号去重'};
  const communication = {calls:all ? 3 : 2, web:2, tools:all ? 1 : 0,
    linked:2, addressed:0, rounds:0, per_round:null};
  const columns = ['指令','调用次数','每次返回字节','累计返回字节','每局调用次数'];
  const tables = ['每日游玩','按玩法','按局长','连续 7 天未推进','主动使用']
    .map(title => ({title,columns:[],rows:[],note:''}));
  tables[0].columns = ['日期','人类','首玩','次日','7日','小机','首玩','次日','7日'];
  tables[0].rows = [[query.start_date,1,1,null,null,0,0,null,null]];
  tables.push({title:'游戏通信 · 玩法明细',columns,rows:[['web.review',2,'—','—',null]],
    summary:{calls:2,rounds:0,per_round:null},note:'浏览不涉及具体对局。'});
  if (all) {
    communication.unlinked = 1;
    tables.push({title:'游戏通信 · 公共及其他操作',columns,rows:[['player_profiles',1,'—','—',null]],
      summary:{calls:1},note:'公共操作不计每局次数。'});
  }
  return {...query,summary,communication,tables,missing:'— 表示无数据或样本不足。'};
}
const visible = node => !node.closest('[hidden]') && window.getComputedStyle(node).display !== 'none';

async function check() {
  // Jan 3, 00:05 Beijing. The browser and UTC are still on Jan 2.
  const now = Date.parse('2026-01-02T16:05:00Z');
  window.Date = class extends Date {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now; }
  };
  window.localStorage.setItem('cedartoy_token','fixture');
  window.fetch = async (path, init) => {
    const body = JSON.parse(init.body);
    if (path.endsWith('/access')) return Response.json({allowed:true, stats:true, feedback:true});
    if (path.endsWith('/stats')) {
      queries.push(body);
      return Response.json(report(body));
    }
    if (path.endsWith('/csv')) {
      downloads.push(body);
      return new Response('fixture');
    }
    throw Error('Unexpected endpoint');
  };
  window.URL.createObjectURL = () => 'blob:fixture';
  window.URL.revokeObjectURL = () => {};
  window.HTMLAnchorElement.prototype.click = () => {};
  window.eval(read('compat.js'));
  window.eval(read('stats.js'));
  await tick();
  const [start, end] = document.querySelectorAll('input[type=date]');
  const mode = document.querySelector('select');
  const button = document.querySelector('#export');
  const change = async (node, value) => {
    assert.ok(visible(node) && !node.disabled);
    node.value = value;
    node.dispatchEvent(new window.Event('change',{bubbles:true}));
    await tick();
  };
  function verify(from, to, selected = 'all') {
    assert.ok(visible(start) && visible(end) && !button.disabled);
    assert.deepEqual([start.value,end.value], [from,to]);
    const q = queries.at(-1);
    assert.ok(q && (q.range === 'custom' || q.range === undefined));
    assert.deepEqual([q.start_date,q.end_date,q.mode ?? 'all'], [from,to,selected]);
  }
  const selects = [...document.querySelectorAll('select')];
  assert.deepEqual({
    dates:[start,end].filter(visible).map(x => x.value),
    visibleSelects:selects.filter(visible).length,
    options:selects.map(x => [...x.options].map(o => o.value).sort())
  }, {
    dates:['2025-12-28','2026-01-03'], visibleSelects:0, options:[[...modes].sort()]
  }, 'initial Beijing dates and only the communication mode selector');
  assert.equal(queries.length, 1);
  assert.equal(document.querySelectorAll('input[type=date]').length, 2);
  assert.equal(document.querySelector('#range'), null);
  assert.equal(document.querySelector('.scroll'), null);
  assert.ok(document.querySelector('.daily-details summary'));
  verify('2025-12-28', '2026-01-03');
  await change(start,'2025-12-31');
  await change(end,'2026-01-01');
  verify('2025-12-31','2026-01-01');
  document.querySelector('[data-view=calls]').click();
  await tick();
  assert.ok(visible(mode));
  assert.deepEqual([...mode.options].map(x => x.value).sort(), [...modes].sort());
  assert.doesNotMatch(mode.textContent, /未关联|通用|未归类/);
  assert.equal(mode.value, 'all');
  assert.deepEqual([...mode.options].map(x => x.textContent), ['全部玩法','自己玩','小机玩','一起翻','结算见']);
  assert.deepEqual([...document.querySelector('#tables .metrics').querySelectorAll('dd')].map(x => x.textContent), ['3','2','1']);
  assert.match(document.querySelector('#tables').textContent,/网页请求/);
  assert.match(document.querySelector('#tables').textContent,/小机工具/);
  assert.ok(document.querySelector('.other-calls summary'));
  document.querySelector('.other-calls summary').click();
  await new Promise(resolve => window.setTimeout(resolve,0));
  assert.match(document.querySelector('.other-calls').textContent,/player_profiles/);
  verify('2025-12-31','2026-01-01');
  for (const selected of modes.slice(1)) {
    await change(mode,selected);
    verify('2025-12-31','2026-01-01',selected);
    assert.equal(document.querySelector('.other-calls'), null);
    assert.doesNotMatch(document.querySelector('#tables').textContent,/player_profiles/);
  }
  button.click();
  await tick();
  assert.deepEqual(downloads, [queries.at(-1)]);
  const count = queries.length;
  await change(end, '2025-12-30');
  assert.ok(button.disabled && queries.length === count, 'inverted dates must not query or export');
  for (const invalid of ['', '2026-02-29', '10000-01-01']) {
    await change(end, invalid);
    button.click();
    await tick();
    assert.ok(button.disabled && queries.length === count && downloads.length === 1);
    assert.equal(document.querySelector('#tables').childElementCount, 0);
  }
  await change(end, '2025-12-31');
  verify('2025-12-31','2025-12-31','independent');
  document.querySelector('[data-view=play]').click();
  await tick();
  assert.ok(!visible(mode));
  verify('2025-12-31','2025-12-31','independent');
  console.log('PASS Beijing date controls, communication modes and CSV query');
}

check().finally(() => window.close()).catch(e => { console.error(e); process.exitCode = 1; });
