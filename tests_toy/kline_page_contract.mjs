// Read-only template checks. No bundle, worker, browser or network.
import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
import {join} from 'node:path';
import {webPage} from '../kline_tea/web.mjs';

for (const [mode, root] of [['production',process.argv[2]],['review',process.argv[3]]]) {
  const read=path=>readFileSync(join(root,path));
  const assets={'site-wordmark':read('art/tiles/site-wordmark.webp').toString('base64')};
  const cards=JSON.parse(read('preview/catalog.json')).flatMap(([,rows])=>rows);
  const heads=cards.filter(row=>row[3]).map(([id])=>id);
  assert.deepEqual(heads.sort(),['LB01','LL01','LL03','PP01','PP02']);
  for (const id of [...heads,'original-LB01']) assets['duel-'+id]='fixture';
  let source=read('index.html').toString();
  const versions={};
  const production=mode==='production';
  if (production) {
    const solo=JSON.parse(source.match(/const gallerySoloCards=(\[[\s\S]*?\]);/)[1].replace(/,\s*\]/g,']'));
    const keys=cards.filter(row=>!row[3]).map(([id])=>'duo-'+id);
    assert.equal(keys.length,31);
    assert.equal(solo.length,24);
    for (const [id] of solo) keys.push('human-'+id,'agent-'+id);
    for (const key of keys)
      versions[key]=createHash('sha256').update(read('art/phone/'+key+'.webp'))
        .update(read('art/agent/'+key+'.webp')).digest('hex').slice(0,16);
    assert.equal(Object.keys(versions).length,79);
    source=source.replace('/* %%CARD_COLLECTION%% */ {}',JSON.stringify({versions}));
  }
  const {page,art}=webPage(source,assets,root,mode,!production);
  assert.ok(!page.includes('/art/settlement/') && !page.includes('warmAwardArt'));
  assert.equal(page.includes('id="gallery-original"'),!production);
  assert.equal(page.includes('id="market-sources"'),production);
  assert.equal(page.includes('隔离试用 · 模拟行情'),!production);
  assert.ok(page.includes("connect-src 'none'") && page.includes('id="feedback-open"'));
  for (const key of Object.keys(assets).filter(k=>k.startsWith('duel-')))
    assert.equal(art['phone-'+key],read('art/phone/'+key+'.webp').toString('base64'));
  if (!production) continue;
  assert.ok(page.includes('return teaArtUrl((thumb?"phone-thumb-":"phone-")+key);'));
  assert.ok(page.includes('href:sceneUrl(key,thumb)') && page.includes('image.src=full;'));
  assert.ok(!Object.hasOwn(art,'phone-human-extremewin'));
  for (const key of Object.keys(versions)) {
    for (const [prefix,dir] of [['phone-thumb-','agent'],['phone-','phone']]) {
      const expected=read('art/'+dir+'/'+key+'.webp').toString('base64');
      assert.equal(art[prefix+key],expected);
      assert.ok(!page.includes(expected));
    }
  }
  assert.throws(()=>webPage(source.replace(versions['human-extremeWin'],'invalid'),assets,root,mode,false),
    /Gallery version mismatch/);
}
