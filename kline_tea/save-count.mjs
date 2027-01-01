// Worker only. Never open the game adapter (which creates and migrates saves)
// or select game state for a card. Older files may have only some tables.
import { lstatSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

const tables = ['profile_games','solo_sessions','replays','solo_session_history'];
const anyRound = tables.map(table => 'SELECT 1 FROM '+table).join(' UNION ALL ')+' LIMIT 1';

function probe(file) {
  const info = lstatSync(file,{throwIfNoEntry:false});
  if (!info) return 0;
  if (!info.isFile()) return null;
  // Avoid creating -shm/-wal for closed WAL databases. A pending journal
  // must be visible to SQLite, including committed rounds still in the WAL.
  const journal = ['-wal','-journal'].some(suffix => lstatSync(file+suffix,{throwIfNoEntry:false}));
  const db = new DatabaseSync(journal ? file : pathToFileURL(file).href+'?immutable=1',{readOnly:true});
  try {
    const exists = db.prepare("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?");
    for (const table of tables) {
      if (exists.get(table) && db.prepare('SELECT 1 FROM '+table+' LIMIT 1').get()) return 1;
    }
    return 0;
  } finally { db.close(); }
}

export function saveCounter(saves,mode) {
  const file = family => join(saves,family+'.sqlite');
  if (mode !== 'production') return {get:family => probe(file(family))};

  // Single writer. Rebuild before listening, then use the already-open,
  // migrated connection after play. A completed round remains in history.
  const counted = new Set(), pending = new Set();
  let listed = false;
  const complete = () => listed && pending.size === 0;
  function refresh() {
    if (!listed) {
      try {
        for (const entry of readdirSync(saves,{withFileTypes:true})) {
          if (entry.isFile() && /^[0-9a-f]{64}\.sqlite$/.test(entry.name))
            pending.add(entry.name.slice(0,64));
        }
        listed = true;
      } catch { /* Return no total until the directory is readable. */ }
    }
    for (const family of pending) {
      try {
        const value = probe(file(family));
        if (value === null) continue;
        if (value) counted.add(family);
        pending.delete(family);
      } catch { /* Retry only unreadable files. Never publish a partial total. */ }
    }
  }
  refresh();
  if (!complete()) console.warn('kline save count unavailable, retrying');
  setInterval(() => { if (!complete()) refresh(); }, 30000).unref();
  return {
    get: () => complete() ? counted.size : null,
    update(family,db) {
      if (counted.has(family)) return;
      try {
        if (db.prepare(anyRound).first()) counted.add(family);
        pending.delete(family);
      } catch {
        // Counting must never fail a game request or expose the save path.
        if (complete()) console.warn('kline save count unavailable, retrying');
        pending.add(family);
      }
    }
  };
}
