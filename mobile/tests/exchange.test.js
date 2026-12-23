'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
if (!globalThis.crypto) globalThis.crypto = require('node:crypto').webcrypto;
require('../src/model.js');
require('../src/exchange.js');
const M = globalThis.Manuscript, X = globalThis.Exchange;

function peer() {
  const id = M.uid(), device = {id: M.uid(), name: 'Android'};
  const desktop = {id: M.uid(), name: '机の端末'};
  const original = M.importText('初稿🌱', '原稿', true);
  const files = new Map(), commits = [];
  const state = {
    id, device, files, original, commits,
    read: async rev => files.get(rev),
    write: async (rev, packet) => {
      assert.ok(!files.has(rev), 'a published revision was overwritten');
      files.set(rev, packet);
    },
    commit: async (link, incoming) => {
      commits.push(link.base);
      state.link = link;
      if (incoming) state.local = {id: link.local, title: incoming.title, doc: incoming.doc};
    },
    add: async (text, parents = [], title = '原稿') => {
      const doc = structuredClone(original);
      doc.nodes[doc.selected_id].text = text;
      const {meta, packet} = await X.create(id, desktop, title, await X.snapshot(doc), parents);
      await state.write(meta.rev, packet);
      return meta.rev;
    },
    edit: text => { state.local.doc.nodes[state.local.doc.selected_id].text = text; },
    text: () => M.toText(state.local.doc),
    sync: overrides => X.reconcile({...state, revs: [...files.keys()], ...overrides})
  };
  return state;
}

test('canonical JSON sorts by Unicode scalar, counts UTF-8 bytes and keeps titles in the manifest', async () => {
  assert.equal(X.canonical({'🌱': 0, '\ue000': false, '2': '二', '10': '十'}),
    '{"10":"十","2":"二","\ue000":false,"🌱":0}');
  assert.throws(() => X.canonical('\ud800'));
  const p = peer();
  const rev = await p.add('𠮷か\u3099🌱');
  const packet = p.files.get(rev);
  const {meta, doc} = await X.verify(p.id, rev, packet);
  assert.equal(meta.files['document.json'].size, Buffer.byteLength(packet.payload));
  assert.equal(meta.title, '原稿');
  assert.equal(doc.title, undefined);
  assert.equal(M.toText(doc), '𠮷か\u3099🌱');
});

test('selection and focus are local, but manuscript edits change the semantic digest', async () => {
  const doc = M.create('outline');
  const item = M.newNode('第二章');
  doc.nodes[item.id] = item;
  doc.roots.push(item.id);
  const first = await X.snapshot(doc);
  doc.selected_id = doc.focus_id = item.id;
  const next = await X.snapshot(doc);
  assert.notEqual(first.payload, next.payload);
  assert.equal(first.digest, next.digest);
  item.note = '改訂';
  assert.notEqual(first.digest, (await X.snapshot(doc)).digest);
});

test('reject wrong identities, inconsistent content, duplicate parents and noncanonical manifests', async () => {
  const p = peer();
  const rev = await p.add('本文');
  const packet = p.files.get(rev);
  await assert.rejects(X.verify(M.uid(), rev, packet));
  await assert.rejects(X.verify(p.id, '0'.repeat(64), packet));
  await assert.rejects(X.verify(p.id, rev, {...packet, payload: packet.payload.replace('本文', '変更')}));
  const h = JSON.parse(packet.manifest);
  for (const manifest of [
    packet.manifest + '\n',
    X.canonical({...h, digest: 'f'.repeat(64)}),
    X.canonical({...h, parents: [rev, rev]}),
    X.canonical({...h, files: {...h.files, other: {}}}),
    X.canonical({...h, created: '2026-04-01'}),
    X.canonical({...h, title: '一行目\n二行目'})
  ]) {
    await assert.rejects(X.verify(p.id, await X.sha(manifest), {...packet, manifest}));
  }
  // A consistent raw SHA and size still need to match the semantic digest.
  const payload = packet.payload.replace('本文', '変更');
  const manifest = X.canonical({...h, files: {'document.json': {
    sha256: await X.sha(payload), size: Buffer.byteLength(payload)
  }}});
  await assert.rejects(X.verify(p.id, await X.sha(manifest), {manifest, payload}));
});

test('wait for missing parents, then import a complete history in any order exactly once', async () => {
  const p = peer();
  const base = await p.add('初稿');
  const child = await p.add('二稿', [base]);
  const last = await p.add('三稿', [child]);
  await assert.rejects(p.sync({revs: [base, last]}));
  await assert.rejects(p.sync({revs: [base, child, child]}));
  assert.deepEqual(p.commits, []);
  const result = await p.sync({revs: [last, child, base]});
  assert.equal(result.pulled, 1);
  assert.equal(p.text(), '三稿');
  await p.sync();
  assert.deepEqual(p.commits, [last]);
  p.edit('未送信');
  await assert.rejects(p.sync({revs: [base, child]}));
  assert.equal(p.text(), '未送信');
  assert.equal(p.files.size, 3);
});

test('skip a ThinkDraw project, never silently skip a mixed or bound history', async () => {
  const p = peer();
  const skip = 'a'.repeat(64);
  p.files.set(skip, {skip: true});
  assert.equal((await p.sync()).skipped, true);
  const base = await p.add('本文');
  await assert.rejects(p.sync());
  assert.deepEqual(p.commits, []);
  await p.sync({revs: [base]});
  await assert.rejects(p.sync({revs: [skip]}));
  assert.equal(p.text(), '本文');
});

test('a stale pull leaves local state untouched, and identical edits need no new branch', async () => {
  const p = peer();
  const base = await p.add('初稿');
  await p.sync();
  const next = await p.add('二稿', [base]);
  await assert.rejects(p.sync({guard: () => { throw Error('edited'); }}), /edited/);
  assert.equal(p.text(), '初稿');
  assert.equal(p.link.base, base);
  p.edit('二稿');
  const result = await p.sync();
  assert.equal(result.pushed, 0);
  assert.deepEqual(result.conflicts, []);
  assert.equal(p.link.base, next);
  p.local.title = '改題';
  assert.equal((await p.sync()).pushed, 1);
  const h = JSON.parse(p.files.get(p.link.base).manifest);
  assert.equal(h.title, '改題');
  assert.deepEqual(h.parents, [next]);
});

test('a failed upload or interrupted commit does not lose an edit or duplicate the revision on retry', async () => {
  const p = peer();
  const base = await p.add('初稿');
  await p.sync();
  p.edit('送信待ち');
  await assert.rejects(p.sync({write: async () => { throw Error('offline'); }}), /offline/);
  assert.equal(p.link.base, base);
  assert.equal(p.text(), '送信待ち');
  assert.equal(p.files.size, 1);
  await assert.rejects(p.sync({commit: async () => { throw Error('storage'); }}), /storage/);
  assert.equal(p.link.base, base);
  assert.equal(p.files.size, 2);
  assert.equal((await p.sync()).pushed, 0);
  assert.notEqual(p.link.base, base);
  assert.equal(p.files.size, 2);
});

test('edits made during publication remain local and descend from the completed upload', async () => {
  const p = peer();
  p.local = {id: M.uid(), title: '原稿', doc: structuredClone(p.original)};
  p.link = {id: p.id, local: p.local.id};
  const result = await p.sync({write: async (rev, packet) => {
    p.edit('送信中の変更');
    await p.write(rev, packet);
  }});
  assert.equal(result.pushed, 1);
  assert.equal(p.text(), '送信中の変更');
  assert.equal((await p.sync()).pushed, 1);
  const {meta, doc} = await X.verify(p.id, p.link.base, p.files.get(p.link.base));
  assert.deepEqual(meta.parents, [result.link.base]);
  assert.equal(M.toText(doc), '送信中の変更');
});

test('stale conflict choices are rejected, a fresh resolution names every head and keeps all files', async () => {
  const p = peer();
  const base = await p.add('初稿');
  await p.sync();
  p.edit('手元');
  const remote = await p.add('机', [base]);
  const first = await p.sync();
  assert.equal(first.conflicts.length, 2);
  assert.equal(p.text(), '手元');
  const expected = first.conflicts.map(h => h.rev);
  const later = await p.add('机で追記', [remote]);
  await assert.rejects(p.sync({resolve: {rev: first.link.base, expected}}));
  assert.equal(p.files.size, 4);
  assert.equal(p.text(), '手元');
  const current = (await p.sync()).conflicts.map(h => h.rev);
  const resolved = await p.sync({resolve: {rev: later, expected: current.slice().reverse()}});
  assert.equal(resolved.pushed, 1);
  assert.deepEqual(resolved.conflicts, []);
  assert.equal(p.text(), '机で追記');
  assert.equal(p.files.size, 5);
  const merged = JSON.parse(p.files.get(p.link.base).manifest);
  assert.deepEqual(merged.parents, current.sort());
  assert.equal((await p.sync()).pushed, 0);
});
