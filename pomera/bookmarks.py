"""All-document bookmark index and independent, append-only collection copies."""
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
from uuid import uuid4

from .model import Node, Outline
from .storage import AtomicStore


def canonical(path):
    return str(Path(path).expanduser().resolve())


class BookmarkIndex:
    def __init__(self, directory):
        self.path = Path(directory) / 'bookmark-index.json'
        self.data = {'version': 1, 'sequence': 0, 'items': [], 'exports': []}
        if self.path.exists():
            self.data = self.validate(json.loads(self.path.read_text(encoding='utf-8')))

    @staticmethod
    def validate(value):
        if not isinstance(value, dict) or value.get('version') != 1:
            raise ValueError('ブックマークの保存形式が不正です。')
        if type(value.get('sequence')) is not int or value['sequence'] < 0:
            raise ValueError('ブックマークの順序を読み取れません。')
        if not isinstance(value.get('items'), list) or not isinstance(value.get('exports'), list):
            raise ValueError('ブックマークの一覧を読み取れません。')
        ids, positions = set(), set()
        for item in value['items']:
            if not isinstance(item, dict) or any(not isinstance(item.get(k), str) for k in
                    ('id', 'source', 'node_id', 'text', 'note', 'created_at')):
                raise ValueError('ブックマーク項目が不正です。')
            position = (item['source'], item['node_id'])
            if not item['id'] or not item['node_id'] or not Path(item['source']).is_absolute() or item['id'] in ids or position in positions:
                raise ValueError('ブックマークの参照先が不正です。')
            if type(item.get('sequence')) is not int or not 1 <= item['sequence'] <= value['sequence']:
                raise ValueError('ブックマークの順序が不正です。')
            datetime.fromisoformat(item['created_at'])
            ids.add(item['id']); positions.add(position)
        for item in value['exports']:
            if not isinstance(item, dict) or not isinstance(item.get('id'), str) or not isinstance(item.get('path'), str) or not Path(item['path']).is_absolute():
                raise ValueError('ブックマーク原稿の登録が不正です。')
        return value

    def commit(self, data):
        self.validate(data)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
        AtomicStore._replace_bytes(self.path, payload)
        self.data = data

    def ids_for(self, path):
        source = canonical(path)
        return {item['node_id'] for item in self.data['items'] if item['source'] == source}

    def newest(self):
        return sorted(self.data['items'], key=lambda i: i['sequence'], reverse=True)

    def toggle(self, path, node, now=None):
        source = canonical(path)
        data = deepcopy(self.data)
        found = next((item for item in data['items'] if item['source'] == source and item['node_id'] == node.id), None)
        if found:
            data['items'].remove(found)
        else:
            data['sequence'] += 1
            data['items'].append({'id': uuid4().hex, 'source': source, 'node_id': node.id,
                'text': node.text, 'note': node.note,
                'created_at': (now or datetime.now(timezone.utc)).isoformat(timespec='microseconds'),
                'sequence': data['sequence']})
        self.commit(data)
        return found is None

    def remove(self, bookmark_id):
        data = deepcopy(self.data)
        data['items'] = [i for i in data['items'] if i['id'] != bookmark_id]
        self.commit(data)

    def refresh_source(self, path, outline):
        if not isinstance(outline, Outline):
            return
        source = canonical(path)
        data = deepcopy(self.data)
        for item in data['items']:
            if item['source'] == source and item['node_id'] in outline.nodes:
                node = outline.nodes[item['node_id']]
                item.update(text=node.text, note=node.note)
        if data != self.data:
            self.commit(data)

    def relocate(self, before, after):
        """Follow the app's named-save transition, including a named draft."""
        before, after = canonical(before), canonical(after)
        if before == after:
            return
        data = deepcopy(self.data)
        # Explicitly overwriting a destination replaces its previous bookmarks.
        data['items'] = [i for i in data['items'] if i['source'] != after]
        for item in data['items']:
            if item['source'] == before:
                item['source'] = after
        data['exports'] = [i for i in data['exports'] if i['path'] != after]
        for item in data['exports']:
            if item['path'] == before:
                item['path'] = after
        if data != self.data:
            self.commit(data)

    def register_export(self, path, export_id):
        data = deepcopy(self.data)
        path = canonical(path)
        existing = next((i for i in data['exports'] if i['path'] == path), None)
        if existing:
            if existing['id'] != export_id:
                raise ValueError('この保存先には別のブックマーク原稿が登録されています。')
            return
        data['exports'].append({'path': path, 'id': export_id})
        self.commit(data)


def append_bookmarks(outline, items):
    """Return a validated staged copy, preserving every existing edited node.

    Metadata tracks copied bookmark IDs independently of node text/removal and
    Undo. Removing a bookmark never removes its previous manuscript copy.
    """
    meta = outline.bookmark_export
    if meta is None:
        raise ValueError('この原稿はブックマーク一覧から作成されていません。')
    seen = set(meta['copied_ids'])
    additions = [i for i in sorted(items, key=lambda i: i['sequence']) if i['id'] not in seen]
    if not additions:
        return None
    staged = Outline.from_dict(outline.to_dict())
    # Only discard our untouched initial placeholder, never user-created text.
    if not meta['copied_ids'] and len(staged.nodes) == 1:
        node = staged.nodes[staged.roots[0]]
        if not node.text and not node.note and not node.children:
            staged.nodes.clear(); staged.roots.clear()
    for item in additions:
        node = Node(uuid4().hex, text=item['text'], note=item['note'])
        staged.nodes[node.id] = node
        staged.roots.append(node.id)
        staged.bookmark_export['copied_ids'].append(item['id'])
    if staged.selected_id not in staged.nodes:
        staged.selected_id = staged.roots[0]
    if staged.focus_id not in staged.nodes:
        staged.focus_id = None
    Outline.from_dict(staged.to_dict())
    return staged


def new_collection(items, appearance):
    outline = Outline()
    outline.appearance = dict(appearance)
    outline.bookmark_export = {'version': 1, 'id': uuid4().hex, 'copied_ids': []}
    return append_bookmarks(outline, items) or outline
