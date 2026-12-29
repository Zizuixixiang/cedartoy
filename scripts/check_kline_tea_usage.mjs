// Standalone offline check. Run from the repo root with Node 22.13+.
// No worker, accounts, engine, saves or network. Exercise the successful-call
// boundary of service.mjs with synthetic replies and a household in memory.
import assert from 'node:assert/strict';
import {execFileSync} from 'node:child_process';
import {mkdtempSync, rmSync} from 'node:fs';
import {join} from 'node:path';
import {DatabaseSync} from 'node:sqlite';
import {metrics, snapshot} from '../kline_tea/metrics.mjs';

const dir = mkdtempSync(join(process.cwd(), '.tea-usage-'));
try {
  const file = join(dir, 'analytics.sqlite');
  const {record} = metrics(file);
  const db = new DatabaseSync(file, {readOnly:true});
  const memory = new DatabaseSync(':memory:');
  const game = {prepare(sql) {
    const stmt = memory.prepare(sql);
    return {bind:(...values) => ({all:() => ({results:stmt.all(...values)})}),
            all:() => ({results:stmt.all()})};
  }};
  const current = 'aaaaaaaa-1111-1111-1111-111111111111';
  const archive = 'bbbbbbbb-2222-2222-2222-222222222222';
  const collision = 'aaaaaaaa-3333-3333-3333-333333333333';
  const watch = 'cccccccc-4444-4444-4444-444444444444';
  memory.exec(`CREATE TABLE profile_games(state);
    CREATE TABLE solo_sessions(state);
    CREATE TABLE replays(id,kind,state);
    CREATE TABLE solo_session_history(id);`);
  memory.prepare('INSERT INTO profile_games VALUES(?)').run(JSON.stringify({
    id:current, mode:'sync', seats:{one:{history:[]}, two:{history:[]}}
  }));
  memory.prepare("INSERT INTO replays VALUES(?,'duel',?), (?,'solo','{}')")
    .run(archive,JSON.stringify({mode:'sync'}),collision);
  memory.prepare('INSERT INTO solo_session_history VALUES(?)').run(watch);
  const rooms = snapshot(game);
  const midnight = Date.parse('2026-01-03T00:00:00+08:00');
  let time = midnight;
  Date.now = () => time;
  const human = {family:'test-family', actor:'h',role:'human'};
  const ai = {family:'test-family', actor:'a',role:'ai',profile:'test-profile'};
  const secret = '测试正文不能出现在统计中';
  function call(cmd, path, args, response, extra={}) {
    const web = cmd.startsWith('web.');
    const req = web ? {path,body:args} : {tool:cmd,args};
    const info = {cmd,args,url:new URL(path,'https://tea.invalid'),...extra};
    record(web ? human : ai, req, info, rooms, rooms, response, JSON.stringify(response), game);
  }
  const social = '/api/tea-social';
  const forged = {round:current,share_mode:'sync',mode:'sync',body:secret};
  // Reproduce the reported distribution with synthetic generic traffic. An
  // unrelated field, nested message, profile or arbitrary seat cannot claim it.
  for (let i=0; i<10; i++) call('web.tea-social',social,
    {...forged,action:'board',board_action:'post',client_id:i},{saved:true});
  call('web.tea-social',social,forged,{saved:true});
  call('web.tea-social',social+'?round='+current,forged,{items:[{round:current}]});
  for (const web of [true,false]) {
    for (const client_id of ['one','two']) {
      const args = {client_id,body:'explicit fixture feedback',action:'feedback'};
      if (web) Object.assign(args,{action:'board',board_action:'feedback'});
      for (let i=0; i<2; i++) {
        call(web?'web.feedback':'tea_board.feedback',web?social:'/mcp',args,{saved:true},{feedback:true});
        time += 4000; // retry outside the short read dedup window
      }
    }
  }
  call('player_profiles','/mcp',{}, {});
  call('player_profiles','/mcp',{action:'list'}, {});
  call('web.notes','/api/tea-notes',forged,{}, {feature:'notes'});
  call('web.gallery','/api/duel-gallery?round='+current,undefined,{}, {feature:'gallery'});

  time += 60000;
  call('web.notes','/api/tea-notes',forged,{}, {feature:'notes'});
  const signals = db.prepare('SELECT * FROM web_activity ORDER BY feature').all();
  assert.deepEqual(signals.map(r=>r.feature), ['gallery','notes']);
  assert.deepEqual(Object.keys(signals[0]), ['day','actor','feature','first_minute','last_minute']);
  assert.equal(signals[1].last_minute-signals[1].first_minute,60);
  const share = {round:current,share_mode:'sync'};
  for (let i=0; i<2; i++) call('web.tea-social',social,share,share);
  call('tea_social','/mcp',share,share);
  call('game_review','/mcp',{mode:'sync',round:archive.slice(0,8)},{mode:'sync'});
  time = midnight+86400000-1000;
  call('web.review-thread','/api/review-thread',{body:secret},{share_mode:'independent'});
  assert.equal(db.prepare('SELECT sum(calls) n FROM usage').get().n,6);
  assert.equal(db.prepare('SELECT count(*) n FROM feedback').get().n,4);
  assert.equal(db.prepare('SELECT count(*) n FROM rounds').get().n,0);

  time = midnight+86400000;
  call('tea_social','/mcp',{round:archive},{round:'BBBBBBBB'});
  call('web.review','/api/replays?kind=watch',undefined,{round:watch},{feature:'review'});
  call('web.tea-social',social,{round:collision},{round:collision});
  call('tea_social','/mcp',{}, {share_mode:'sync'});
  const ticket = {user:ai.family,args:{profile_id:ai.profile,round:current}};
  call('tea_social','/mcp',forged,{}, {ticket});
  call('web.tea-social',social,{round:'aaaaaaaa'},{round:'aaaaaaaa'});
  call('web.tea-social',social,{round:'ffffffff'},{round:'ffffffff'});
  call('web.tea-social',social,{}, {round:current,share_mode:'independent'});
  call('web.tea-social',social,{action:'settings',settings:{}},share);
  call('tea_board','/mcp',forged,share);
  call('tea_notes','/mcp',forged,share);
  call('tea_gallery','/mcp',forged,share);
  call('web.review','/api/solo/watch?round='+current,undefined,{}, {feature:'review'});
  call('web.tea-social',social,{round:watch},{round:watch,duplicate:true});
  time = midnight+2*86400000;
  call('web.review','/api/replays?kind=duel&mode=sync&round='+current,undefined,
    {history:[{round:current}]},{feature:'review'});
  call('game_review','/mcp',{mode:'sync',seat:'ignored'},{history:[]},{ticket});
  call('game_chat','/mcp',{seat:'valid'},{},{ticket});
  call('game_chat','/mcp',{seat:'foreign'},{},{ticket:{...ticket,user:'other'}});
  const last = db.prepare('SELECT cmd,mode,round_key FROM usage WHERE minute=? ORDER BY cmd,mode')
    .all(time/1000).map(r => [r.cmd,r.mode,Boolean(r.round_key)]);
  assert.deepEqual(last, [
    ['game_chat','sync',true], ['game_chat','unlinked',false],
    ['game_review','sync',false]
  ]);
  const rows = db.prepare('SELECT * FROM usage').all();
  for (const row of rows) {
    assert.equal(row.role, 'ai');
    assert.ok(!row.cmd.startsWith('web.'));
    if (row.round_key) assert.match(row.round_key,/^[a-f0-9]{64}$/);
    if (row.mode==='unlinked') assert.equal(row.round_key,'');
  }
  for (const value of [secret, current, archive, watch, collision, human.family, ai.profile])
    assert.ok(!JSON.stringify([rows,signals]).includes(value));
  db.close();
  memory.close();
  execFileSync('python3',['-B','scripts/check_kline_tea_usage.py',file], {stdio:'inherit'});
} finally {
  rmSync(dir, {recursive:true,force:true});
}
