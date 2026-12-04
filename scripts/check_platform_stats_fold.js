// DOM semantics and data preservation; real browser layout is a separate check.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM, VirtualConsole} = require('jsdom');
const html = fs.readFileSync(path.join(__dirname, '..', 'index.html'), 'utf8');
const errors=[];
const vc=new VirtualConsole(); vc.on('jsdomError', e=>errors.push(e.message));
const dom=new JSDOM(html,{url:'https://fixture.invalid/',runScripts:'dangerously',virtualConsole:vc,
  beforeParse(w){w.matchMedia=()=>({matches:false,addEventListener(){}});w.fetch=async()=>({ok:true,json:async()=>({announcements:[],unread_count:0})});}});
const w=dom.window, d=w.document;
(async () => {
try {
  await new Promise(resolve=>setTimeout(resolve,20));
  const rows=[{result:'a',count:2},{result:'b',count:8},{result:'c',count:0}];
  w.fixtureRows=rows;
  w.fixtureResearch={aidep:{status:'ready',sample_size:10,dimensions:[{label:'全量表均分',buckets:[{result:'1.0–1.8',count:2},{result:'1.8–2.6',count:8}]}]},bsr:{status:'insufficient',dimensions:[]}};
  w.eval(`platformStatsState={loading:false,error:'',data:{save_counts:{},test_result_distributions:Object.fromEntries(Object.keys(platformTestLabels).map(k=>[k,fixtureRows])),research_score_distributions:fixtureResearch}};renderPlatformStats();`);
  const blocks=[...d.querySelectorAll('details.platform-dist-block')];
  const oldCount=w.eval('Object.keys(platformTestLabels).length');
  const newCount=w.eval('Object.keys(platformResearchLabels).length');
  assert.equal(newCount,19,'18 research scales plus the five-dimensional IPIP raw scores');
  assert.equal(blocks.length,oldCount+newCount);
  assert.ok(blocks.length>0);
  for(const block of blocks.slice(0,oldCount)){
    assert.equal(block.open,false);
    const title=block.firstElementChild;
    assert.equal(title.tagName,'SUMMARY');
    assert.equal(w.getComputedStyle(title).minHeight,'44px');
    assert.deepEqual([...block.querySelectorAll('.platform-dist-row b')].map(n=>n.textContent),['8','2','0']);
    assert.deepEqual([...block.querySelectorAll('.platform-dist-track span')].map(n=>n.style.width),['100%','25%','4%']);
    title.click(); assert.equal(block.open,true);
    block.querySelector('.platform-dist-body').click(); assert.equal(block.open,true);
    title.click(); assert.equal(block.open,false);
  }
  for(const block of blocks.slice(oldCount)) assert.equal(block.open,false);
  const scored=d.querySelector('.platform-dist-aidep');
  assert.match(scored.querySelector('summary').textContent,/学习时，你有多依赖 AI？.*10份/);
  assert.deepEqual([...scored.querySelectorAll('.platform-dist-row b')].map(x=>x.textContent),['2','8']);
  assert.deepEqual([...scored.querySelectorAll('.platform-dist-track span')].map(x=>x.style.width),['25%','100%']);
  assert.match(d.querySelector('.platform-dist-bsr').textContent,/样本不足/);
  assert.match(d.querySelector('.platform-dist-irrc').textContent,/暂无数据/);
  assert.equal(d.querySelectorAll('.platform-dist-aidep').length,1);
  assert.ok([...d.querySelectorAll('.platform-stat-card,.platform-stat-note')].every(n=>!n.closest('details')));
  assert.match(d.querySelector('.platform-stat-note').textContent,/仅展示聚合/);
  const empty=d.createElement('div');empty.innerHTML=w.renderDistribution('mbti',[]);
  assert.equal(empty.querySelector('details').open,false);assert.match(empty.textContent,/暂无数据/);
  assert.deepEqual(rows,[{result:'a',count:2},{result:'b',count:8},{result:'c',count:0}]);
  // Open the real homepage entry against an empty API response, then retry with data.
  const games = Array.from(w.eval('personalityTests'), ([id, name]) => ({id, name}));
  assert.equal(games.length, 5);
  let requests = 0;
  const data = {test_result_distributions: {}, research_score_distributions: {}};
  let available = false;
  w.fetch = async url => {
    assert.equal(url, '/soup/api/leaderboard/platform-stats');
    requests++;
    return {ok: available, json: async () => data};
  };
  async function openFromHome() {
    d.querySelector('[data-bottom-action="leaderboard"]').click();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.ok(d.querySelector('#leaderboardModal').classList.contains('show'));
  }
  w.eval('platformStatsState.data = null');
  await openFromHome();
  assert.match(d.querySelector('#leaderboardMsg').textContent, /平台统计暂时不可用/);
  w.closeModals();
  available = true;
  await openFromHome();
  for (const {id, name} of games) {
    const blocks = d.querySelectorAll('.platform-dist-' + id);
    assert.equal(blocks.length, 1);
    assert.ok(blocks[0].querySelector('summary').textContent.startsWith(name));
    blocks[0].querySelector('summary').click();
    assert.equal(blocks[0].open, true);
    assert.equal(blocks[0].querySelector('.history-empty').textContent, '暂无数据');
  }
  w.closeModals();
  await openFromHome();
  assert.equal(requests, 2);
  Object.assign(data.test_result_distributions, {
    twelve_affection: [{result: '首位并列', count: 2}, {result: '十二系同分', count: 1}],
    lbti: [{result: '薛定谔的暧昧', count: 1}],
    fwti: [{result: '恋爱绝缘体', count: 1}],
    kuma: [{result: '爱做梦熊', count: 1}],
  });
  data.research_score_distributions.ipip_big_five = {
    status: 'ready', sample_size: 1, dimensions: ['外向性','宜人性','尽责性','情绪稳定性','智力／想象力']
      .map(label => ({label, buckets: [{result: '42–50', count: 1}]})),
  };
  w.eval('platformStatsState.data = null');
  await openFromHome();
  for (const [id, results] of Object.entries(data.test_result_distributions)) {
    const block = d.querySelector('.platform-dist-' + id);
    assert.deepEqual([...block.querySelectorAll('.platform-dist-label')].map(n => n.textContent),
      results.map(row => row.result));
  }
  const bigFive = d.querySelector('.platform-dist-ipip_big_five');
  assert.match(bigFive.querySelector('summary').textContent, /五维原始分分布.*1份/);
  assert.equal(bigFive.querySelectorAll('.platform-dist-dimension').length, 5);
  const admin = new JSDOM(fs.readFileSync(path.join(__dirname, '..', 'admin.html'), 'utf8'),
    {url:'https://fixture.invalid/admin', runScripts:'dangerously', virtualConsole:vc});
  try {
    const overview = games.map(({id, name}) => ({game:id, name, active_users:1, human_users:1, ai_users:0}));
    const visibleNames = () => [...admin.window.document.querySelectorAll('#gameOverviewContent [role="cell"]:first-child')]
      .map(cell => cell.textContent);
    admin.window.renderGameOverview({ok:true, games:overview}, '24h');
    assert.deepEqual(visibleNames(), games.map(g => g.name));
    overview.find(g => g.game === 'ipip_big_five').active_users = 0;
    admin.window.renderGameOverview({ok:true, games:overview}, '1h');
    assert.deepEqual(visibleNames(), games.filter(g => g.id !== 'ipip_big_five').map(g => g.name));
  } finally { admin.window.close(); }
  assert.deepEqual(errors,[]);
  console.log('PASS: native independent closed details; title-only toggle, 44px summaries, unchanged counts/order/bar widths, summary/privacy outside folds, empty state.');
} finally {w.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
