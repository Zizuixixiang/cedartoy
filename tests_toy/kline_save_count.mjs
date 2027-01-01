// Isolated worker probes, without a release bundle, sockets or player data.
import assert from 'node:assert/strict';
import { mkdirSync, readdirSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { mock } from 'node:test';
import { saveCounter } from '../kline_tea/save-count.mjs';

const root = process.argv[2];
const saves = join(root,'production/saves'), review = join(root,'review/saves');
for (const dir of [saves,review]) mkdirSync(dir,{recursive:true});
const id = n => n.toString(16).padStart(64,'0');
const file = (n,dir=saves) => join(dir,id(n)+'.sqlite');
const tables = ['profile_games','solo_sessions','replays','solo_session_history'];
function seed(path,table) {
  const db = new DatabaseSync(path);
  db.exec(`PRAGMA journal_mode=WAL; CREATE TABLE ${table}(state); INSERT INTO ${table} VALUES('opaque'),('old')`);
  db.close();
}

mock.timers.enable({apis:['setInterval']});
seed(file(1,review),'replays');
seed(join(saves,'backup.sqlite'),'replays');
seed(file(2)+'.bak','replays');
seed(file(3),'agent_profiles');
writeFileSync(file(4),'');
mkdirSync(file(5));
const preview = saveCounter(review,'review');
assert.equal(preview.get(id(1)),1);
assert.equal(preview.get(id(2)),0);
assert.equal(saveCounter(saves,'production').get(),0);

// Old archives can predate any of the other three tables or analytics.
tables.forEach((table,i) => seed(file(10+i),table));
const before = readdirSync(saves);
const original = readFileSync(file(10));
const counter = saveCounter(saves,'production');
assert.equal(counter.get(id(10)),4);
assert.equal(counter.get(id(99)),4);
assert.deepEqual(readdirSync(saves),before);
assert.deepEqual(readFileSync(file(10)),original);
assert.equal(preview.get(id(1)),1);

// A failed incremental probe must neither throw into gameplay nor report 4.
counter.update(id(3),{prepare() { throw Error('busy'); }});
assert.equal(counter.get(),null);
mock.timers.tick(30000);
assert.equal(counter.get(),4);

const db = new DatabaseSync(file(20));
db.exec('PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0');
for (const table of tables) db.exec('CREATE TABLE '+table+'(state)');
const adapter = {prepare: sql => ({first: () => db.prepare(sql).get()})};
counter.update(id(20),adapter);
assert.equal(counter.get(),4);
for (const table of tables) {
  db.exec(`INSERT INTO ${table} VALUES ('opaque')`);
  counter.update(id(20),adapter);
  assert.equal(counter.get(),5);
}
// A new worker also sees committed records still in the WAL.
assert.equal(saveCounter(saves,'production').get(),5);
db.close();
assert.equal(saveCounter(saves,'production').get(),5);

writeFileSync(file(30),'invalid sqlite');
const broken = saveCounter(saves,'production');
assert.equal(broken.get(),null);
assert.equal(counter.get(),5); // No disk scan on a card request.
assert.equal(readFileSync(file(30),'utf8'),'invalid sqlite');
unlinkSync(file(30));
mock.timers.tick(30000);
assert.equal(broken.get(),5);
mock.timers.reset();
