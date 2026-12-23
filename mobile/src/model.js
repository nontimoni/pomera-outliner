// Pomera Outliner 0.7.87, format version 1. Keep the original objects so that
// editing a field does not discard metadata this editor does not use.
(function () {
  'use strict';

  const isObject = value => value !== null && typeof value === 'object' && !Array.isArray(value);
  const isId = value => typeof value === 'string' && value.length > 0;
  const has = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

  function check(valid, message) {
    if (!valid) throw new Error(message);
  }

  function uid() {
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 15) | 64;
    bytes[8] = (bytes[8] & 63) | 128;
    return Array.from(bytes, byte => byte.toString(16).padStart(2, '0')).join('');
  }

  function newNode(text = '') {
    check(typeof text === 'string', '本文は文字列で指定してください。');
    return {
      id: uid(), text, note: '', parent: null, children: [],
      collapsed: false, completed: false
    };
  }

  function appearance(kind, vertical = false) {
    return {
      font_size: 14, writing_mode: vertical ? 'vertical' : 'horizontal',
      wrap_lines: kind === 'plain'
    };
  }

  function checkKind(kind) {
    check(kind === 'plain' || kind === 'outline', '通常原稿またはアウトラインを指定してください。');
  }

  function create(kind, title = '', vertical = false) {
    checkKind(kind);
    const node = newNode();
    return {
      version: 1, kind, title, nodes: { [node.id]: node }, roots: [node.id],
      focus_id: null, selected_id: node.id, appearance: appearance(kind, vertical)
    };
  }

  function checkMetadata(doc) {
    const style = doc.appearance;
    if (style !== undefined) {
      check(isObject(style) && Number.isInteger(style.font_size) &&
        style.font_size >= 8 && style.font_size <= 72 &&
        ['horizontal', 'vertical'].includes(style.writing_mode) &&
        (!has(style, 'wrap_lines') || typeof style.wrap_lines === 'boolean'),
      '文字サイズ、書字方向、または折り返しの設定が不正です。');
    }
    const bookmarks = doc.bookmark_export;
    if (bookmarks != null) {
      check(isObject(bookmarks) && bookmarks.version === 1 && isId(bookmarks.id) &&
        Array.isArray(bookmarks.copied_ids) && bookmarks.copied_ids.every(isId) &&
        new Set(bookmarks.copied_ids).size === bookmarks.copied_ids.length,
      'ブックマークの書き出し情報が不正です。');
    }
    // Previous parents and siblings can have moved or been deleted since
    // promotion. Only the promoted item itself must still be a root.
    const origins = doc.root_level_origins;
    if (origins !== undefined) {
      check(isObject(origins), '階層の復元情報が不正です。');
      for (const [id, origin] of Object.entries(origins)) {
        check(has(doc.nodes, id) && doc.nodes[id].parent === null &&
          isObject(origin) && isId(origin.parent_id) && Number.isSafeInteger(origin.index) &&
          origin.index >= 0 && ['previous_sibling_id', 'next_sibling_id', 'focus_id']
            .every(key => origin[key] == null || isId(origin[key])),
        '項目の元の位置を確認できません。');
      }
    }
  }

  function validate(doc) {
    check(isObject(doc) && doc.version === 1, 'ポメラの原稿形式（バージョン1）を指定してください。');
    checkKind(doc.kind);
    const { nodes, roots } = doc;
    check(isObject(nodes) && Array.isArray(roots) && roots.length > 0,
      '原稿の項目が見つかりません。');

    // A flat, iterative walk also works for very deep outlines. Walking from
    // every root checks back-links, duplicate children and unreachable nodes.
    const seen = new Set();
    const stack = roots.map(id => [id, null]);
    while (stack.length) {
      const [id, parent] = stack.pop();
      check(isId(id) && has(nodes, id) && !seen.has(id), '項目の参照が重複しているか、項目がありません。');
      seen.add(id);
      const node = nodes[id];
      check(isObject(node) && node.id === id && node.parent === parent &&
        Array.isArray(node.children), '原稿の親子関係が不正です。');
      check(typeof node.text === 'string' && typeof node.note === 'string' &&
        typeof node.completed === 'boolean' && typeof node.collapsed === 'boolean',
      '項目の本文、メモ、または状態が不正です。');
      for (const child of node.children) stack.push([child, id]);
    }
    check(seen.size === Object.keys(nodes).length, '階層に含まれない項目があります。');
    check(seen.has(doc.selected_id) && (doc.focus_id == null || seen.has(doc.focus_id)),
      '選択中または拡大中の項目が見つかりません。');
    checkMetadata(doc);
    if (doc.kind === 'plain') {
      const root = nodes[roots[0]];
      check(seen.size === 1 && !root.note && !root.collapsed && !root.completed &&
        doc.focus_id == null && !doc.bookmark_export && !Object.keys(doc.root_level_origins || {}).length,
      '本文以外の項目があるため、通常原稿として扱えません。');
    }
  }

  function parse(jsonText) {
    let doc;
    try {
      doc = JSON.parse(jsonText.replace(/^\uFEFF/, ''));
    } catch {
      throw new Error('JSONを読み取れません。原稿ファイルを確認してください。');
    }
    if (isObject(doc) && !has(doc, 'kind')) doc.kind = 'outline';
    validate(doc);
    if (!has(doc, 'focus_id')) doc.focus_id = null;
    if (!doc.appearance) doc.appearance = appearance(doc.kind);
    if (doc.kind === 'plain' && !has(doc.appearance, 'wrap_lines')) doc.appearance.wrap_lines = true;
    return doc;
  }

  function stringify(doc) {
    validate(doc);
    const data = { ...doc };
    if (data.kind === 'outline') delete data.kind;
    return JSON.stringify(data, null, 2) + '\n';
  }

  function importText(text, title, vertical) {
    check(typeof text === 'string', 'UTF-8のテキストを指定してください。');
    const doc = create('plain', title, vertical);
    doc.nodes[doc.roots[0]].text = text.replace(/^\uFEFF/, '').replace(/\r\n?/g, '\n');
    return doc;
  }

  function toText(doc) {
    validate(doc);
    if (doc.kind === 'plain') return doc.nodes[doc.roots[0]].text;
    // A readable copy includes every branch, even outside the focused view.
    // Use JSON to retain IDs, completion state and presentation settings.
    const lines = [];
    // Deep nesting can turn a small JSON file into gigabytes of indentation.
    // Budget only the *added* UTF-8 bytes, leaving the manuscript untouched.
    let remaining = 16 * 1024 * 1024;
    function append(text, depth, note = false) {
      if (!depth && !note) {
        lines.push(text);
        return;
      }
      let count = 1;
      for (let i = text.indexOf('\n'); i !== -1; i = text.indexOf('\n', i + 1)) count++;
      remaining -= count * (depth + (note ? 4 : 0));
      check(remaining >= 0, '字下げが多すぎるためテキストに書き出せません。JSONで保存してください。');
      const prefix = '\t'.repeat(depth) + (note ? '※ ' : '');
      lines.push(prefix + text.replace(/\n/g, '\n' + prefix));
    }
    const stack = doc.roots.map(id => [id, 0]).reverse();
    while (stack.length) {
      const [id, depth] = stack.pop();
      const node = doc.nodes[id];
      append(node.text, depth);
      if (node.note) append(node.note, depth + 1, true);
      for (let i = node.children.length - 1; i >= 0; i--) {
        stack.push([node.children[i], depth + 1]);
      }
    }
    return lines.join('\n');
  }

  globalThis.Manuscript = Object.freeze({ create, parse, stringify, importText, toText, uid, newNode });
})();
