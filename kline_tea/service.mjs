// Private local worker host. No TCP listener, upstream credentials or diagnostics.
import { createServer } from 'node:http';
import { readFileSync, mkdirSync, chmodSync, statSync, lstatSync, existsSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { networkInterfaces } from 'node:os';
import { join, isAbsolute } from 'node:path';
import { pathToFileURL } from 'node:url';
import { gunzipSync } from 'node:zlib';
import { createHash, randomUUID } from 'node:crypto';
import { metrics, snapshot } from './metrics.mjs';
import { webPage } from './web.mjs';

if (process.versions.node.split('.')[0] !== '22' || !process.permission)
  throw Error('Use a permission-restricted Node 22 worker');
process.umask(0o077);
const {KLINE_TEA_RELEASE:release, KLINE_TEA_RUNTIME:runtime, KLINE_TEA_MODE:mode} = process.env;
const privatePreview = process.env.KLINE_PREVIEW_WORKER === '1';
if (privatePreview && mode !== 'review') throw Error('Preview requires the review package');
const approved = {review:'494ec02b701d977e3d10319dbd843dbbebb347f0',
  production:'889bfb0009de94b5179d75806ca3ad9558a4f67d'};
if (!isAbsolute(runtime) || !isAbsolute(release) || !Object.hasOwn(approved,mode) || !approved[mode])
  throw Error('Unapproved release mode');
if (mode === 'review' && Object.keys(networkInterfaces()).some(k => k !== 'lo'))
  throw Error('Review requires a private network namespace');
const meta = JSON.parse(readFileSync(join(release,'cedar.json')));
if (meta.mode !== mode || meta.commit !== approved[mode]) throw Error('Release mismatch');
const bundle = join(release,'dist/server/index.js');
if (mode === 'production' && createHash('sha256').update(readFileSync(bundle)).digest('hex') !== meta.bundle_sha256)
  throw Error('Production bundle mismatch');
const {default:worker, PAGE, SETTLEMENT_ASSETS} = await import(pathToFileURL(bundle));
const {openDatabase} = await import(pathToFileURL(join(release,'sqlite-adapter.mjs')));
const {page,art:pageArt} = webPage(PAGE, SETTLEMENT_ASSETS, release, mode, privatePreview);
const context = join(release,'market-context.pack.json');
const packed = mode === 'review' && existsSync(context) ? JSON.parse(readFileSync(context)) : {};
const dailyContext = symbol => Object.hasOwn(packed,symbol) ?
  JSON.parse(gunzipSync(Buffer.from(packed[symbol],'base64'))) : undefined;

mkdirSync(runtime,{recursive:true,mode:0o700});
if (statSync(runtime).mode & 0o007) throw Error('Runtime must be private');
const home = join(runtime,mode);
// The gateway group can traverse to the read-only report but not household files.
process.umask(0o027);
mkdirSync(home,{recursive:true,mode:0o750});
const {record,moderate,checkSubmission} = metrics(join(home,'analytics.sqlite'));
process.umask(0o077);
const saves = join(home,'saves');
mkdirSync(saves,{recursive:true,mode:0o700});
const seats = new Map(), queues = new Map();
const routes = new Set(['profiles','tea-notes','human-card-color','marker-style','tea-social',
  'review-thread','notifications','agent-movement','duel-gallery','training','replays',
  'round-chat','solo/watch','player/v3','solo'].map(p=>'/api/'+p));
const tools = new Set(['player_profiles','game_start','game_state','game_move','game_wait',
  'game_chat','game_mark','game_review','tea_scene']);
const origin = 'https://tea.invalid';
const denied = () => {throw Object.assign(Error('当前身份或操作不可用'),{status:403});};
const object = v => v && typeof v === 'object' && !Array.isArray(v);

async function roster(db, who) {
  // The TEMP view lasts exactly one request. Dormant profiles and their saves
  // remain in main, never in the engine's current household roster.
  const statements = [
    db.prepare('CREATE TEMP TABLE permitted(id TEXT PRIMARY KEY)'),
    db.prepare('INSERT INTO family_settings(user_id,human_name) VALUES(?,?) ON CONFLICT(user_id) DO UPDATE SET human_name=excluded.human_name').bind(who.family,who.human)
  ];
  const names = new Set();
  for (const p of who.members) {
    let name = p.name, i = 1;
    while (names.has(name.toLowerCase())) name = p.name.slice(0,15)+'·'+(++i);
    names.add(name.toLowerCase());
    statements.push(db.prepare('INSERT INTO permitted VALUES(?)').bind(p.id),
      db.prepare("UPDATE main.agent_profiles SET name='inactive-'||id WHERE user_id=? AND name=? AND id<>?").bind(who.family,name,p.id),
      db.prepare(`INSERT INTO main.agent_profiles(user_id,id,name,created_at) VALUES(?,?,?,?)
        ON CONFLICT(user_id,id) DO UPDATE SET name=excluded.name WHERE name<>excluded.name COLLATE BINARY`)
        .bind(who.family,p.id,name,new Date().toISOString()));
  }
  statements.push(db.prepare('CREATE TEMP VIEW agent_profiles AS SELECT * FROM main.agent_profiles WHERE id IN (SELECT id FROM permitted)'));
  await db.batch(statements);
}

function operation(who,req) {
  const ai = who.role === 'ai';
  const valid = id => who.members.some(p => p.id === id);
  if (ai) {
    if (!valid(who.profile) || !tools.has(req.tool) || !object(req.args)) denied();
    const scene = req.tool === 'tea_scene';
    const args = scene ? req.args.args : req.args;
    let cmd = scene && args !== undefined ? req.args.op : req.tool;
    if (args?.profile_id !== undefined && args.profile_id !== who.profile) denied();
    if (req.tool === 'player_profiles' && (args.action ?? 'list') !== 'list') denied();
    if (who.solo && (req.tool === 'game_start' && args.mode !== 'agent_solo' ||
        req.tool === 'game_wait' || args?.target_profile_id !== undefined)) denied();
    const feedback = cmd === 'tea_board' && args?.action === 'feedback';
    if (feedback) { args.client_id ??= randomUUID(); cmd='tea_board.feedback'; }
    return {cmd, args, feedback, url:new URL('/mcp?profile_id='+who.profile,origin),
      body:{jsonrpc:'2.0',id:1,method:'tools/call',params:{name:req.tool,arguments:req.args}}};
  }
  if (who.role !== 'human' || typeof req.path !== 'string' || !req.path.startsWith('/api/')) denied();
  const url = new URL(req.path,origin), path=url.pathname, args=req.body;
  if (url.origin !== origin || !routes.has(path) || url.hash || (args !== undefined && !object(args))) denied();
  for (const key of ['profile_id','target_profile_id','comment_profile_id']) {
    for (const id of [...url.searchParams.getAll(key),args?.[key]]) {
      if (id != null && !(key === 'target_profile_id' && id === 'human') && !valid(id)) denied();
    }
  }
  if (args && (path === '/api/profiles' || path === '/api/marker-style')) denied();
  if (path === '/api/tea-social' && args?.action === 'settings' && args.settings !== undefined &&
      (args.target_profile_id ?? 'human') !== 'human') denied();
  const feedback = path === '/api/tea-social' && args?.action === 'board' && args.board_action === 'feedback';
  if (feedback) args.client_id ??= randomUUID();
  const play = Boolean(args && (path === '/api/solo' || path === '/api/player/v3'));
  if (play && args.turns !== undefined && ![15,20,30,40].includes(args.turns)) denied();
  const features = {
    '/api/replays':['gallery','review','training'], '/api/solo/watch':['gallery','review','training'],
    '/api/duel-gallery':['gallery'], '/api/tea-notes':['notes'], '/api/training':['training']
  };
  // Opening a feature carries a UI intent. A reminder update can follow much later.
  const feature = path === '/api/tea-notes' && args ? 'notes' :
    features[path]?.includes(req.intent) ? req.intent : undefined;
  return {play,args,feature,feedback,url,body:args};
}

// One household shares one save. Opening the game adapter would create
// and migrate a database even for a homepage visit. Probe only actual rounds.
function householdSaveCount(family) {
  const file=join(saves,family+'.sqlite');
  const info=lstatSync(file,{throwIfNoEntry:false});
  if (!info) return 0;
  if (!info.isFile()) return null;
  const db=new DatabaseSync(file,{readOnly:true});
  try {
    const exists=db.prepare("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?");
    for (const table of ['profile_games','solo_sessions','replays','solo_session_history']) {
      if (exists.get(table) && db.prepare('SELECT 1 FROM '+table+' LIMIT 1').get()) return 1;
    }
    return 0;
  } finally { db.close(); }
}

async function play(who,req) {
  const ai = who.role === 'ai';
  if (!ai && req.path === '/' && !req.body) return {page};
  // Web-only read through the normal authenticated /play channel. No file paths,
  // household database, gameplay bookkeeping or arbitrary worker routes.
  if (who.role==='human' && typeof req.path==='string' && req.path.startsWith('/api/tea-art/')) {
    const key=req.path.slice('/api/tea-art/'.length);
    if (Object.keys(req).length!==1 || !/^[\w-]{1,96}$/.test(key) || !Object.hasOwn(pageArt,key)) denied();
    const data=pageArt[key], type=data.startsWith('iVBOR')?'png':'webp';
    return {image:'data:image/'+type+';base64,'+data};
  }
  const info=operation(who,req);
  if (info.feedback) checkSubmission(who,info.args);
  if (ai && info.args?.seat) info.ticket=seats.get(info.args.seat);
  const db=openDatabase(join(saves,who.family+'.sqlite'));
  try {
    await roster(db,who);
    const before=ai || info.play ? snapshot(db) : new Map();
    const headers={'oai-authenticated-user-id':who.family,Origin:origin,'Content-Type':'application/json'};
    const request=new Request(info.url,{headers,method:info.body?'POST':'GET',body:JSON.stringify(info.body)});
    let art;
    const response=await worker.fetch(request,{DB:db,seats,dailyContext,PLAYTEST:false,
      issueImage(key) {
        if (/^[a-zA-Z0-9-]+$/.test(key)) {
          const file=join(release,'art/agent',key+'.webp');
          if (existsSync(file)) art=readFileSync(file).toString('base64');
        }
      }});
    const data=await response.json();
    const result=ai ? data.result : data;
    if (!ai && !response.ok && data.restartConfirmation)
      return {restartConfirmation:data.restartConfirmation,error:data.error};
    if (!response.ok || !result || data.error) {
      throw Object.assign(Error(typeof data.error === 'string' ? data.error : '操作未完成'),{status:400});
    }
    if (mode === 'review' && info.cmd === 'tea_credits' && !result.isError)
      result.content = [{type:'text', text:JSON.stringify({credits:'西宁、徵远 · 小红书号 3814222800 · 隔离试用仅含模拟行情'})}];
    if (!result.isError && ai) {
      // CEDAR delivers unlocked cards inline, without the standalone server's signed URL.
      if (info.cmd === 'tea_guide' || (info.cmd === 'tea_scene' && req.args.op === 'tea_gallery')) {
        const text = result.content[0];
        if (text?.type === 'text') text.text = text.text
          .replace('直接看图，附5分钟备用链接，', '直接看图，')
          .replace('直接看图并获取短时备用链接，不转发', '直接看图，请勿转发');
      }
      const body=result.content.filter(x=>x.type==='text').map(x=>x.text).join('');
      let parsed;
      try { parsed=JSON.parse(body); } catch { parsed={}; }
      record(who,req,info,before,info.cmd==='game_wait'?before:snapshot(db),parsed,body,db);
      if (art) result.content.push({type:'image',mimeType:'image/webp',data:art});
    } else if (!result.isError && (info.play || info.feature || info.feedback)) {
      const signal = info.feedback ? {feedback:true, args:info.args} : {feature:info.feature};
      const {saved, duplicate, moveStatus} = result;
      record(who,undefined,signal,before,info.play?snapshot(db):before,{saved,duplicate,moveStatus});
    }
    return result;
  } finally { db.close(); }
}

// Serialize mutations for each household. A wait must never hold up its partner.
async function dispatch({commit,identity:who,request:req}) {
  if (commit !== meta.commit || !/^[0-9a-f]{64}$/.test(who.family) || !object(req)) denied();
  if ((privatePreview || mode === 'production') && who.role === 'human' && req.save_count === true)
    return {save_count:householdSaveCount(who.family)};
  if (req.tool === 'game_wait' && who.role === 'ai') return play(who,req);
  const prev=queues.get(who.family) || Promise.resolve();
  const current=prev.catch(()=>{}).then(()=>play(who,req));
  queues.set(who.family,current);
  try { return await current; }
  finally { if (queues.get(who.family) === current) queues.delete(who.family); }
}

const server=createServer(async (req,res)=>{
  res.setHeader('Content-Type','application/json');
  try {
    if (!['/play','/feedback'].includes(req.url) || req.method !== 'POST') denied();
    const parts=[]; let size=0;
    for await (const chunk of req) {
      size+=chunk.length;
      if (size>262144) denied();
      parts.push(chunk);
    }
    const payload=JSON.parse(Buffer.concat(parts));
    if (payload.commit!==meta.commit || Boolean(payload.preview)!==privatePreview) denied();
    if (privatePreview && (payload.identity?.solo ||
        (req.url==='/feedback' && payload.preview_feedback_write!==true))) denied();
    res.end(JSON.stringify(req.url==='/feedback' ? moderate(payload.mutation) : await dispatch(payload)));
  } catch (e) {
    res.statusCode=e.status || 500;
    if (!e.status) console.error('kline request failed',e.code || e.name);
    res.end(JSON.stringify({error:e.status ? e.message : '茶桌暂时不可用'}));
  }
});
const socket=join(runtime,'game.sock');
server.listen(socket,()=>chmodSync(socket,0o660));
for (const signal of ['SIGINT','SIGTERM']) process.once(signal,()=>server.close());
