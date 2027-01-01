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
  const summary = {active:1, first:1, human:{active:1,first:1,next_day:visits,day7:visits}, ai:{active:0,first:0,next_day:visits,day7:visits},
    started:0, done:0, completion:null, next_day:visits, day7:visits, note:'按账号去重'};
  const communication = {calls:all ? 6 : 0, addressed:0, rounds:0, per_round:null, bytes_per_call:all?78.7:null, bytes:all?472:null};
  const columns = ['工具','调用次数','每次返回字节','累计返回字节','每局调用次数'];
  const tables = ['每日游玩','按玩法','按局长','连续 7 天未推进','主动使用']
    .map(title => ({title,columns:[],rows:[],note:''}));
  tables[0].columns = ['日期','人类','首玩','次日','7日','小机','首玩','次日','7日'];
  tables[0].rows = [[query.start_date,1,1,null,null,0,0,null,null]];
  tables[4] = {title:'功能使用情况（活跃玩家 1 人）',columns:['功能','使用人数','使用率'],
    rows:[['复盘',1,'100.0%'],['成绩单',0,'0.0%'],['个人笔记',0,'0.0%'],['图鉴',0,'0.0%'],['连续委托',null,null]],
    note:'连续委托以期内成功落子的小机为分母，自新版上线起算。其他功能按活跃账号计算。'};
  const rows = all ? [['player_profiles',3,100,300,null],['tea_board.feedback',3,57.3,172,null]] : [];
  tables.push({title:'小机 MCP 通信',columns,rows,rounds_by_tool:Object.fromEntries(rows.map(r=>[r[0],0])),
    summary:{calls:communication.calls,rounds:0,per_round:null},note:'每局只计能确认对局的调用。'});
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
      if (body.trend) {
        const size = 1 + (Date.parse(body.end_date) - Date.parse(body.start_date))/86400000;
        const values = Array(size).fill(0);
        const series = body.trend === 'active' ? {human:values,ai:values} : {[body.trend]:values};
        return Response.json({...body,series});
      }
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
  const selects = [...document.querySelectorAll('#toolbar select')];
  assert.ok(visible(document.querySelector('#metric select')));
  assert.deepEqual({
    dates:[start,end].filter(visible).map(x => x.value),
    visibleSelects:selects.filter(visible).length,
    options:selects.map(x => [...x.options].map(o => o.value).sort())
  }, {
    dates:['2025-12-28','2026-01-03'], visibleSelects:0, options:[[...modes].sort()]
  }, 'initial Beijing dates and toolbar mode selector');
  assert.equal(queries.length, 1);
  assert.equal(document.querySelectorAll('input[type=date]').length, 2);
  assert.equal(document.querySelector('#range'), null);
  assert.equal(document.querySelector('.scroll'), null);
  assert.equal(document.querySelector('#tables details'), null);
  assert.equal(document.querySelector('#tables .players h2').textContent, '玩家统计');
  assert.deepEqual([...document.querySelectorAll('.players thead th')].map(n=>n.textContent),
                   ['身份','活跃人数','新增人数','次日回访率','第7日回访率']);
  assert.deepEqual([...document.querySelectorAll('.players tbody th')].map(n=>n.textContent), ['人类','小机','合计']);
  assert.equal(document.querySelectorAll('.features tbody tr').length, 5);
  assert.deepEqual([...document.querySelectorAll('.features tbody tr:last-child > *')].map(n=>n.textContent),
                   ['连续委托','—','—']);
  assert.match(document.querySelector('.features .note').textContent,/成功落子的小机.*上线/);
  document.querySelector('[aria-label="使用率说明"]').click();
  assert.match(document.querySelector('#metric-help').textContent,/连续委托.*受理/);
  assert.equal(document.querySelectorAll('.rounds td').length, 3);
  assert.ok(button.closest('.heading') && !button.closest('#toolbar'));
  const help = document.querySelector('[aria-label="第7日回访率说明"]');
  help.click();
  assert.match(document.querySelector('#metric-help').textContent,/超出结束日期/);
  document.dispatchEvent(new window.KeyboardEvent('keydown',{key:'Escape'}));
  assert.equal(document.querySelector('#metric-help'),null);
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
  const figures = () => [...document.querySelectorAll('.calls .total td')].map(x => x.lastChild.textContent);
  assert.deepEqual(figures(), ['6','0','—','78.7','472']);
  const table = document.querySelector('#tables');
  assert.doesNotMatch(table.textContent,/网页请求|web\.|未关联|公共及其他操作/);
  assert.equal(table.querySelectorAll('.calls').length, 1);
  assert.equal(table.querySelector('details'), null);
  assert.match(table.textContent,/查档案player_profiles/);
  assert.match(table.textContent,/提交意见tea_board\.feedback/);
  assert.deepEqual([...table.querySelectorAll('tbody tr:not(.total)')].map(r =>
    [...r.cells].slice(1).map(c=>c.lastChild.textContent)), [['3','0','—','100','300'],['3','0','—','57.3','172']]);
  verify('2025-12-31','2026-01-01');
  for (const selected of modes.slice(1)) {
    await change(mode,selected);
    verify('2025-12-31','2026-01-01',selected);
    assert.deepEqual(figures(), ['0','0','—','—','—']);
    assert.equal(table.querySelectorAll('.calls tbody tr').length, 1);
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
