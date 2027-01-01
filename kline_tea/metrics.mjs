// This database is separate from household saves. No RPC payloads, names, seat
// tokens, chat or review data. Only the explicit guestbook has a text column.
import { DatabaseSync } from 'node:sqlite';
import { createHash, randomBytes } from 'node:crypto';

const hash = value => createHash('sha256').update(JSON.stringify(value)).digest('hex');
const features = {game_review:'review', tea_training:'training', tea_notes:'notes', tea_gallery:'gallery'};
const modes = new Set(['human_solo','agent_solo','sync','independent']);

export function snapshot(db) {
  const rooms = new Map();
  for (const table of ['profile_games', 'solo_sessions']) {
    for (const {state} of db.prepare('SELECT state FROM ' + table).all().results) {
      const g = JSON.parse(state), turns = g.turns ?? 30;
      const counts = Object.values(g.seats).map(s => s.history.length);
      const progress = counts.reduce((a,b) => a+b, 0);
      const mode = g.mode === 'solo' ? (table === 'solo_sessions' ? 'agent_solo' : 'human_solo') : g.mode;
      rooms.set(g.id, {mode, turns, progress, pending:Object.keys(g.pending ?? {}).length,
                       days:Math.min(...counts), done:Number(counts.every(n => n === turns))});
    }
  }
  return rooms;
}

// Only an engine-confirmed address, a validated seat, or an actual transition
// can associate a call. A general tool never inherits a household's last mode.
function socialCall({cmd,args}) {
  return cmd === 'tea_social' &&
    !['board','settings','inbox','people'].includes(args?.action);
}

function scopedMode(info, response) {
  const {cmd,args} = info;
  // Only use the engine's own scope. Generic social actions may silently
  // ignore extra request fields, even a real round in the same household.
  if (socialCall(info) || cmd === 'game_review') {
    if (modes.has(response?.share_mode)) return response.share_mode;
    if (modes.has(response?.mode)) return response.mode;
  }
  if (cmd === 'game_review') return args.mode;
  if (cmd === 'tea_training') return args.kind==='duel' ? args.mode : args.kind ?? 'agent_solo';
}

function attributed(game, who, info, response, changed, rooms) {
  const {cmd, args, ticket} = info;
  if (changed.length === 1) return [changed[0][0],changed[0][1].mode];
  const board = /^game_(start|state|move|wait|chat|mark|review)$/.test(cmd);
  const social = socialCall(info);
  if (!board && !social) return;
  const seat = board && cmd !== 'game_review' && ticket?.user === who.family &&
    ticket.args.profile_id === who.profile ? ticket.args : null;
  const address = cmd === 'game_review' ? args?.round : null;
  const raw = response?.round ?? seat?.round ?? address;
  const match = resolveRound(game,rooms,raw,cmd === 'game_review' || social);
  if (!match) return;
  const scope = scopedMode(info,response);
  if (modes.has(scope) && scope !== match[1]) return [null,'unlinked'];
  return match;
}

function resolveRound(game, rooms, raw, includeHistory) {
  if (typeof raw !== 'string' || !/^(?:[a-f0-9]{8}|[a-f0-9-]{36})$/i.test(raw)) return;
  const id = raw.toLowerCase();
  if (id.length === 36 && rooms.has(id)) return [id,rooms.get(id).mode];
  const possible = new Map();
  for (const [key,g] of rooms) if (key.startsWith(id)) possible.set(key,g.mode);
  // A short replay code must resolve unambiguously, including archived games.
  if (includeHistory || !possible.size) {
    const history = game.prepare(`SELECT id,CASE WHEN kind='solo' THEN 'human_solo'
      ELSE json_extract(state,'$.mode') END AS mode FROM replays WHERE id GLOB ?
      UNION ALL SELECT id,'agent_solo' FROM solo_session_history WHERE id GLOB ?`)
      .bind(id+'*',id+'*').all().results;
    for (const row of history) possible.set(row.id,row.mode);
  }
  if (possible.size === 1) return possible.entries().next().value;
}

const usageSchema = `CREATE TABLE IF NOT EXISTS usage (
  minute INTEGER, actor TEXT, role TEXT, cmd TEXT, feature TEXT, calls INTEGER, bytes INTEGER,
  active INTEGER, mode TEXT NOT NULL DEFAULT 'unlinked', round_key TEXT NOT NULL DEFAULT '',
  PRIMARY KEY(minute,actor,cmd,feature,mode,round_key))`;

function initialize(db) {
  db.exec('PRAGMA busy_timeout=3000; PRAGMA journal_mode=WAL; BEGIN IMMEDIATE');
  try {
    db.exec(`CREATE TABLE IF NOT EXISTS rounds (
        key TEXT PRIMARY KEY, owner TEXT, mode TEXT, turns INTEGER, started INTEGER,
        advanced INTEGER, days INTEGER, done INTEGER);
      CREATE INDEX IF NOT EXISTS starts ON rounds(started);
      ${usageSchema};
      CREATE TABLE IF NOT EXISTS web_activity (
        day INTEGER, actor TEXT, feature TEXT, first_minute INTEGER, last_minute INTEGER,
        PRIMARY KEY(day,actor,feature)) WITHOUT ROWID;
      CREATE TABLE IF NOT EXISTS feedback (key TEXT PRIMARY KEY, submitted INTEGER, body TEXT);
      CREATE INDEX IF NOT EXISTS submissions ON feedback(submitted);`);
    const column = (table,name) => db.prepare('PRAGMA table_info('+table+')').all().some(c=>c.name===name);
    if (!column('usage','mode')) {
      db.exec(`ALTER TABLE usage RENAME TO usage_v1;
        ${usageSchema};
        INSERT INTO usage(minute,actor,role,cmd,feature,calls,bytes,active)
          SELECT minute,actor,role,cmd,feature,calls,bytes,active FROM usage_v1;
        DROP TABLE usage_v1;`);
    }
    if (!column('feedback','owner')) {
      db.exec(`ALTER TABLE feedback ADD COLUMN owner TEXT;
        ALTER TABLE feedback ADD COLUMN ref TEXT;
        ALTER TABLE feedback ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE feedback ADD COLUMN closed INTEGER;
        UPDATE feedback SET ref=lower(hex(randomblob(16)));`);
    }
    db.exec(`CREATE INDEX IF NOT EXISTS visits ON usage(actor,minute);
      CREATE INDEX IF NOT EXISTS modes ON usage(mode,minute);
      CREATE UNIQUE INDEX IF NOT EXISTS refs ON feedback(ref);
      CREATE INDEX IF NOT EXISTS inbox ON feedback(owner,submitted);
      CREATE TABLE IF NOT EXISTS feedback_actions (
        request TEXT PRIMARY KEY, ref TEXT NOT NULL, revision INTEGER NOT NULL,
        sent INTEGER NOT NULL, body TEXT, UNIQUE(ref,revision));
      COMMIT`);
  } catch (e) { db.exec('ROLLBACK'); throw e; }
}

// Only the gateway can reach this on the private socket. No game or iframe
// parameters are dispatched as staff operations.
function moderate(db, {actor,ref,revision,action,body,client_id}) {
  const conflict = message => { throw Object.assign(Error(message),{status:409}); };
  if (!['reply','close'].includes(action) || !Number.isSafeInteger(revision) || revision<0 ||
      !/^[a-f0-9]{32}$/.test(ref) || !/^[a-f0-9]{64}$/.test(actor) ||
      !/^[\w-]{1,64}$/.test(client_id) ||
      (action==='reply' ? typeof body!=='string' || !body.trim() || [...body].length>600 : body!==undefined))
    conflict('处理参数无效');
  const request=hash([actor,client_id]), text=body??null, now=Math.floor(Date.now()/1000);
  db.exec('BEGIN IMMEDIATE');
  try {
    const previous=db.prepare('SELECT ref,revision,body FROM feedback_actions WHERE request=?').get(request);
    if (previous) {
      if (previous.ref!==ref || previous.revision!==revision+1 || previous.body!==text)
        conflict('请求编号已使用，请刷新后核对');
    } else {
      const update=db.prepare(`UPDATE feedback SET revision=revision+1,closed=?
        WHERE ref=? AND revision=? AND closed IS NULL AND (owner IS NOT NULL OR ? IS NULL)`)
        .run(action==='close'?now:null,ref,revision,text);
      if (!update.changes) conflict('意见已变化、不可回复或已结单，请刷新核对');
      db.prepare('INSERT INTO feedback_actions VALUES(?,?,?,?,?)').run(request,ref,revision+1,now,text);
    }
    db.exec('COMMIT');
    return {ok:true,duplicate:Boolean(previous),revision:revision+1};
  } catch(e) { db.exec('ROLLBACK'); throw e; }
}

export function metrics(filename) {
  const db = new DatabaseSync(filename);
  initialize(db);
  const recent = new Map();
  function record(who, req, info, before, after, response, text, game) {
    const now = Math.floor(Date.now()/1000);
    const {cmd, args, feedback, feature} = info;
    const mcp = who.role === 'ai';
    if ((mcp && !cmd) || (feedback && !response?.saved) || response?.duplicate || response?.moveStatus === 'duplicate') return;
    const changed = [];
    for (const [id, g] of after) {
      const old = before.get(id);
      if (!old || old.progress !== g.progress || old.pending !== g.pending ||
          old.turns !== g.turns || old.mode !== g.mode) changed.push([id,g,old]);
    }
    const moved = changed.some(([,g,old]) => !old || old.progress < g.progress || old.pending < g.pending);
    if (!mcp && !changed.length && !feature && !feedback) return;
    let mode, roundKey, key;
    if (mcp) {
      if (['game_start','game_move'].includes(cmd) && !changed.length) return;
      const [round,scope]=attributed(game,who,info,response,changed,after) ?? [null,scopedMode(info,response)];
      mode=modes.has(scope) ? scope : 'unlinked';
      roundKey=round && mode!=='unlinked' ? hash([who.family,round]) : '';
      key = hash([who.family,who.actor,mode,roundKey,req]);
      if (!moved && (recent.get(key) ?? 0) > now) return;
    }
    const minute = now-now%60;
    db.exec('BEGIN IMMEDIATE');
    try {
      for (const [id,g,old] of changed) {
        db.prepare(`INSERT INTO rounds VALUES(?,?,?,?,?,?,?,?)
          ON CONFLICT(key) DO UPDATE SET mode=excluded.mode, turns=excluded.turns,
          advanced=CASE WHEN ? THEN excluded.advanced ELSE advanced END, days=excluded.days, done=excluded.done`)
          .run(hash([who.family,id]),who.actor,g.mode,g.turns,now,now,g.days,g.done,
               Number(!old || old.progress < g.progress || old.pending < g.pending));
      }
      if (feedback) {
        const inserted = db.prepare('INSERT OR IGNORE INTO feedback(key,submitted,body,owner,ref) VALUES(?,?,?,?,?)')
          .run(hash([who.actor,args.client_id]),now,args.body.trim(),who.actor,randomBytes(16).toString('hex'));
        if (!inserted.changes) { db.exec('ROLLBACK'); return; }
      }
      if (mcp) {
        let use = (args !== undefined && features[cmd]) || '';
        // Both max_days and Chinese commands yield followResult. Require a
        // board change: zero days can mean sync acceptance or an unread chat.
        if (cmd === 'game_move' && moved) use = response?.followResult ? 'move_follow' : 'move_plain';
        const active = !feedback && !['game_wait','player_profiles','tea_scene','tea_credits','tea_guide','game_notifications'].includes(cmd);
        db.prepare(`INSERT INTO usage VALUES(?,?,?,?,?,1,?,?,?,?)
          ON CONFLICT(minute,actor,cmd,feature,mode,round_key) DO UPDATE SET calls=calls+1,bytes=bytes+excluded.bytes`)
          .run(minute,who.actor,who.role,cmd,use,Buffer.byteLength(text,'utf8'),Number(active),mode,roundKey);
      } else if (changed.length || feature) {
        // One signal per Beijing day, account and feature. The two endpoints
        // distinguish first play from a repeat in a rolling 1h/24h window.
        db.prepare(`INSERT INTO web_activity VALUES(?,?,?,?,?)
          ON CONFLICT(day,actor,feature) DO UPDATE SET last_minute=excluded.last_minute
          WHERE last_minute<excluded.last_minute`)
          .run(Math.floor((minute+28800)/86400),who.actor,feature || '',minute,minute);
      }
      db.exec('COMMIT');
      if (!mcp) return;
      if (recent.size >= 8192) recent.delete(recent.keys().next().value);
      recent.set(key, now+3);
    } catch (e) { db.exec('ROLLBACK'); throw e; }
  }
  function checkSubmission(who,args) {
    const row=db.prepare('SELECT body FROM feedback WHERE key=?').get(hash([who.actor,args.client_id]));
    if (row && row.body!==args.body?.trim?.())
      throw Object.assign(Error('该编号已提交不同意见'),{status:409});
  }
  return {record,checkSubmission,moderate: input=>moderate(db,input)};
}
