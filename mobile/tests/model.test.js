'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
if (!globalThis.crypto) globalThis.crypto = require('node:crypto').webcrypto;
require('../src/model.js');
const { create, parse, stringify, importText, toText, uid, newNode } = globalThis.Manuscript;

function outline() {
  const doc = create('outline', '例');
  const parent = doc.nodes[doc.roots[0]];
  const child = newNode('本文\n続き');
  const other = newNode('終章');
  Object.assign(parent, { text: '章', collapsed: true, children: [child.id] });
  Object.assign(child, { parent: parent.id, completed: true, note: '資料\n参考' });
  doc.nodes[child.id] = child;
  doc.nodes[other.id] = other;
  doc.roots.push(other.id);
  doc.focus_id = other.id;
  doc.selected_id = other.id;
  return doc;
}

test('new manuscripts in both directions use the desktop schema', () => {
  for (const kind of ['plain', 'outline']) {
    for (const vertical of [true, false]) {
      const doc = create(kind, '草稿', vertical);
      const raw = stringify(doc);
      assert.equal(JSON.parse(raw).kind, kind === 'plain' ? 'plain' : undefined);
      assert.equal(doc.appearance.writing_mode, vertical ? 'vertical' : 'horizontal');
      assert.deepEqual(parse(raw), doc);
      assert.match(doc.roots[0], /^[a-f0-9]{12}4[a-f0-9]{3}[89ab][a-f0-9]{15}$/);
      assert.notEqual(uid(), doc.roots[0]);
    }
  }
  assert.throws(() => create('thinkdraw'));
});

test('UTF-8 text import follows desktop BOM and newline handling, export adds no newline', () => {
  const text = '　冒頭\r\n\r空行𠮷🌱\tか\u3099  \n\n';
  const doc = importText('\ufeff' + text, '横書き', false);
  assert.equal(toText(parse(stringify(doc))), '　冒頭\n\n空行𠮷🌱\tか\u3099  \n\n');
  assert.equal(toText(importText('末尾')), '末尾');
  assert.equal(toText(importText('')), '');
  // JSON bodies already are manuscript contents; do not normalize them.
  doc.nodes[doc.selected_id].text = text;
  assert.equal(toText(parse(stringify(doc))), text);
});

test('all outline branches and notes survive a focused or collapsed view', () => {
  const doc = outline();
  doc.root_level_origins = {
    [doc.roots[1]]: { parent_id: 'removed', index: 3, focus_id: 'past', next_sibling_id: null }
  };
  doc.bookmark_export = { version: 1, id: 'saved', copied_ids: ['removed'] };
  doc.appearance.future = true;
  doc.nodes[doc.roots[0]].extra = ['変更しない'];
  doc.future = { values: [null, 1, false] };
  assert.deepEqual(parse('\ufeff' + stringify(doc)), doc);
  assert.equal(toText(doc), '章\n\t本文\n\t続き\n\t\t※ 資料\n\t\t※ 参考\n終章');
});

test('legacy files receive defaults for absent fields only', () => {
  const doc = create('outline');
  delete doc.kind;
  delete doc.appearance;
  delete doc.focus_id;
  const legacy = parse(JSON.stringify(doc));
  assert.equal(legacy.kind, 'outline');
  assert.equal(legacy.focus_id, null);
  assert.equal(legacy.appearance.writing_mode, 'horizontal');
  doc.kind = 'plain';
  assert.equal(parse(JSON.stringify(doc)).appearance.wrap_lines, true);
  doc.appearance = { font_size: 8, writing_mode: 'vertical', wrap_lines: false };
  assert.deepEqual(parse(JSON.stringify(doc)).appearance, doc.appearance);
});

test('reject malformed data on import and after changes, before writing', () => {
  assert.throws(() => parse('{"nodes":'));
  for (const mutate of [
    d => { d.version = true; },
    d => { d.kind = 'plain'; },
    d => { d.kind = 'thinkdraw'; },
    d => { d.selected_id = 'constructor'; },
    d => { d.focus_id = 'absent'; },
    d => { d.roots.push(d.roots[0]); },
    d => { d.roots.pop(); },
    d => { d.appearance = null; },
    d => { d.appearance.font_size = 73; },
    d => { d.appearance.wrap_lines = 1; },
    d => { d.appearance.writing_mode = 'left'; },
    d => { d.bookmark_export = { version: 1, id: 'a', copied_ids: ['b', 'b'] }; },
    d => { d.root_level_origins = { unknown: { parent_id: 'a', index: 1 } }; },
    (d, n) => { n.parent = n.id; },
    (d, n) => { n.children.push(n.id); },
    (d, n) => { n.children.push('missing'); },
    (d, n) => { n.id = 'wrong'; },
    (d, n) => { delete n.note; },
    (d, n) => { n.completed = 0; },
    (d, n) => { n.collapsed = null; }
  ]) {
    const doc = outline();
    mutate(doc, doc.nodes[doc.roots[0]]);
    assert.throws(() => parse(JSON.stringify(doc)), String(mutate));
    assert.throws(() => stringify(doc), String(mutate));
  }
});

test('plain manuscripts never hide outline-only data', () => {
  for (const mutate of [
    (d, n) => { n.note = '消さない'; },
    (d, n) => { n.completed = true; },
    (d, n) => { n.collapsed = true; },
    (d, n) => { d.focus_id = n.id; },
    (d, n) => { d.root_level_origins = { [n.id]: { parent_id: 'a', index: 1 } }; },
    d => { d.bookmark_export = { version: 1, id: 'a', copied_ids: [] }; }
  ]) {
    const doc = create('plain');
    mutate(doc, doc.nodes[doc.roots[0]]);
    assert.throws(() => parse(JSON.stringify(doc)));
  }
});

test('arbitrary desktop IDs are treated as data', () => {
  for (const id of ['__proto__', 'constructor', 'toString']) {
    const doc = create('outline');
    doc.roots = [id];
    doc.selected_id = id;
    doc.nodes = { [id]: { ...newNode('本文'), id } };
    assert.deepEqual(parse(stringify(doc)), doc);
  }
});

test('a deeply nested manuscript is validated without recursion', () => {
  const doc = create('outline');
  let current = doc.nodes[doc.selected_id];
  for (let i = 1; i < 12000; i++) {
    const next = { ...current, id: String(i), parent: current.id, children: [] };
    doc.nodes[next.id] = next;
    current.children.push(next.id);
    current = next;
  }
  const raw = stringify(doc);
  assert.ok(Buffer.byteLength(raw) < 8 * 1024 * 1024);
  assert.equal(Object.keys(parse(raw).nodes).length, 12000);
  assert.throws(() => toText(doc), /JSON/);
  assert.equal(stringify(doc), raw);
});

test('multiline notes cannot amplify indentation past the text-export budget', () => {
  const doc = outline();
  doc.nodes[doc.roots[0]].note = '\n'.repeat(3500000);
  assert.throws(() => toText(doc), /JSON/);
});
