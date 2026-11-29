"""ThinkDraw canvas model, independent of Qt and of outline documents."""
from copy import deepcopy
from datetime import datetime, timezone
import json
import math
import secrets
import string


ROOT_ID = "root"
LINK_KINDS = {"line", "arrow", "double", "dashed", "thick", "oppose", "part"}


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def valid_id(value):
    return isinstance(value, str) and bool(value) and value not in (".", "..") and not value.startswith(".") and not any(c in value for c in "/\\\x00\r\n")


def finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def new_node(node_id, title="", node_type="text", body=""):
    now = timestamp()
    return {"id": node_id, "title": title, "type": node_type, "color": 0,
            "created": now, "updated": now, "members": [], "refs": [],
            "strokes": [], "links": [], "body": body}


class CanvasDocument:
    kind = "thinkdraw"
    HISTORY_LIMIT = 100

    def __init__(self):
        self.nodes = {ROOT_ID: new_node(ROOT_ID, "ホーム", "group")}
        self.focus_id = ROOT_ID
        self.selected_id = None
        self.appearance = {"font_size": 18, "writing_mode": "horizontal"}
        self._undo = []
        self._redo = []
        self._edit_key = None

    def to_dict(self):
        return deepcopy({"kind": self.kind, "version": 1, "nodes": self.nodes,
                         "focus_id": self.focus_id, "selected_id": self.selected_id,
                         "appearance": self.appearance})

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get("kind") != "thinkdraw" or data.get("version") != 1:
            raise ValueError("ThinkDraw原稿の形式が不正です。")
        nodes = data.get("nodes")
        if not isinstance(nodes, dict) or ROOT_ID not in nodes:
            raise ValueError("ThinkDraw原稿にホームがありません。")
        for node_id, node in nodes.items():
            if not valid_id(node_id) or not isinstance(node, dict) or node.get("id") != node_id:
                raise ValueError("ThinkDrawノードのIDが不正です。")
            if not all(isinstance(node.get(key), str) for key in ("title", "type", "body")):
                raise ValueError("ThinkDrawノードの文字データが不正です。")
            for key in ("members", "refs"):
                if not isinstance(node.get(key, []), list):
                    raise ValueError("ThinkDrawグループの配置が不正です。")
                for member in node.get(key, []):
                    if not isinstance(member, dict) or not valid_id(member.get("id")) or not finite(member.get("x")) or not finite(member.get("y")):
                        raise ValueError("ThinkDrawノードの座標が不正です。")
            if not isinstance(node.get("links", []), list) or any(not isinstance(link, dict) or not valid_id(link.get("to")) for link in node.get("links", [])):
                raise ValueError("ThinkDrawのリンクが不正です。")
        if nodes[ROOT_ID].get("type") != "group":
            raise ValueError("ThinkDrawのホームはグループである必要があります。")
        appearance = data.get("appearance", {"font_size": 18, "writing_mode": "horizontal"})
        if not isinstance(appearance, dict) or type(appearance.get("font_size")) is not int or not 8 <= appearance["font_size"] <= 72 or appearance.get("writing_mode") not in ("horizontal", "vertical"):
            raise ValueError("ThinkDrawの表示設定が不正です。")
        focus = data.get("focus_id", ROOT_ID)
        if focus not in nodes or nodes[focus].get("type") != "group":
            raise ValueError("ThinkDrawの表示先グループが不正です。")
        selected = data.get("selected_id")
        if selected is not None and selected not in nodes:
            raise ValueError("ThinkDrawの選択先が不正です。")
        # Reject aliases/cycles in arbitrary YAML values before snapshots/save.
        try:
            json.dumps(nodes, allow_nan=False)
        except (TypeError, ValueError, RecursionError) as error:
            raise ValueError("ThinkDraw原稿に保存できない値が含まれています。") from error
        result = cls.__new__(cls)
        result.nodes = deepcopy(nodes)
        result.focus_id = focus
        result.selected_id = selected
        result.appearance = deepcopy(appearance)
        result._undo, result._redo, result._edit_key = [], [], None
        return result

    def boundary(self):
        self._edit_key = None

    def _record(self, key=None):
        if key is None or key != self._edit_key:
            self._undo.append(self.to_dict())
            if len(self._undo) > self.HISTORY_LIMIT:
                del self._undo[0]
        self._redo.clear()
        self._edit_key = key

    def _restore(self, snapshot):
        restored = self.from_dict(snapshot)
        self.nodes = restored.nodes
        self.focus_id = restored.focus_id
        self.selected_id = restored.selected_id
        self.boundary()

    def undo(self):
        self.boundary()
        if not self._undo:
            return False
        self._redo.append(self.to_dict())
        self._restore(self._undo.pop())
        return True

    def redo(self):
        self.boundary()
        if not self._redo:
            return False
        self._undo.append(self.to_dict())
        self._restore(self._redo.pop())
        return True

    def _new_id(self):
        while True:
            value = "".join(secrets.choice(string.ascii_lowercase + string.digits) for _ in range(10))
            if value not in self.nodes:
                return value

    def _group(self, group=None):
        group = group or self.focus_id
        if group not in self.nodes or self.nodes[group].get("type") != "group":
            raise ValueError("配置先のグループがありません。")
        return group

    def _touch(self, *ids):
        now = timestamp()
        for node_id in ids:
            self.nodes[node_id]["updated"] = now

    def create_text(self, title, x, y, group=None, node_type="text", body=""):
        group = self._group(group)
        if not isinstance(title, str) or not isinstance(body, str) or not finite(x) or not finite(y):
            raise ValueError("文字と座標を確認してください。")
        self._record()
        node_id = self._new_id()
        self.nodes[node_id] = new_node(node_id, title, node_type, body)
        self.nodes[group].setdefault("members", []).append({"id": node_id, "x": x, "y": y})
        self._touch(group)
        self.selected_id = node_id
        return node_id

    def set_text(self, node_id, title, body=None):
        node = self.nodes[node_id]
        if not isinstance(title, str) or body is not None and not isinstance(body, str):
            raise ValueError("本文は文字列で指定してください。")
        if node["title"] == title and (body is None or node["body"] == body):
            return False
        self._record(("text", node_id))
        node["title"] = title
        if body is not None:
            node["body"] = body
        self._touch(node_id)
        return True

    def visible_items(self, group=None):
        node = self.nodes[self._group(group)]
        out = [deepcopy(m) for m in node.get("members", []) if m.get("id") in self.nodes]
        present = {m["id"] for m in out}
        for member in node.get("refs", []):
            if member.get("id") in self.nodes and member["id"] not in present:
                out.append({**deepcopy(member), "ref": True})
        return out

    def display_node(self, node_id):
        seen = set()
        while node_id in self.nodes and node_id not in seen:
            seen.add(node_id)
            node = self.nodes[node_id]
            if node.get("type") != "alias" or node.get("target") not in self.nodes:
                return node
            node_id = node["target"]
        return self.nodes.get(node_id)

    def parents_of(self, node_id):
        return [key for key, node in self.nodes.items() if node.get("type") == "group" and any(m.get("id") == node_id for m in node.get("members", []))]

    def move(self, group, positions):
        group = self._group(group)
        if any(not isinstance(pos, (tuple, list)) or len(pos) != 2 or not all(finite(v) for v in pos) for pos in positions.values()):
            raise ValueError("移動先の座標が不正です。")
        members = self.nodes[group].get("members", []) + self.nodes[group].get("refs", [])
        changed = [m for m in members if m["id"] in positions and (m["x"], m["y"]) != tuple(positions[m["id"]])]
        if not changed:
            return False
        self._record()
        for member in changed:
            member["x"], member["y"] = positions[member["id"]]
        self._touch(group)
        return True

    def connect(self, source, target, kind="line", toggle=False):
        if source == target or source not in self.nodes or target not in self.nodes:
            return False
        if kind not in LINK_KINDS:
            raise ValueError("線の種類が不正です。")
        links = self.nodes[source].setdefault("links", [])
        existing = next((link for link in links if link.get("to") == target), None)
        if existing is not None and not toggle and existing.get("kind", "line") == kind:
            return False
        self._record()
        if existing is not None and toggle:
            links.remove(existing)
        elif existing is not None:
            existing["kind"] = kind
        else:
            links.append({"to": target, "kind": kind})
        self._touch(source)
        return True

    def group_nodes(self, ids, title="グループ"):
        group = self._group()
        wanted = set(ids) - {ROOT_ID, group}
        members = self.nodes[group].get("members", [])
        picked = [m for m in members if m["id"] in wanted and m["id"] in self.nodes]
        if not picked:
            return None
        self._record()
        x, y = min(m["x"] for m in picked), min(m["y"] for m in picked)
        node_id = self._new_id()
        child = new_node(node_id, title, "group")
        child["members"] = [{**deepcopy(m), "x": m["x"] - x, "y": m["y"] - y} for m in picked]
        self.nodes[node_id] = child
        self.nodes[group]["members"] = [m for m in members if m not in picked] + [{"id": node_id, "x": x, "y": y}]
        self._touch(group)
        self.selected_id = node_id
        return node_id

    def delete(self, ids):
        wanted = set(ids if not isinstance(ids, str) else [ids]) & set(self.nodes) - {ROOT_ID}
        if not wanted:
            return False
        self._record()
        for node_id in wanted:
            del self.nodes[node_id]
        for node_id, node in self.nodes.items():
            touched = False
            for key, attr in (("members", "id"), ("refs", "id"), ("links", "to")):
                old = node.get(key, [])
                new = [item for item in old if item.get(attr) not in wanted]
                if old != new:
                    node[key] = new
                    touched = True
            if touched:
                self._touch(node_id)
        # Deleting a group preserves its contents by returning orphans home.
        owned = {m["id"] for node in self.nodes.values() if node.get("type") == "group" for m in node.get("members", [])}
        root = self.nodes[ROOT_ID]
        for node_id in self.nodes:
            if node_id != ROOT_ID and node_id not in owned:
                root.setdefault("members", []).append({"id": node_id, "x": 40, "y": 40 + 60 * len(root["members"])})
                self._touch(ROOT_ID)
        if self.focus_id in wanted:
            self.focus_id = ROOT_ID
        if self.selected_id in wanted:
            self.selected_id = None
        return True

    def set_focus(self, group):
        group = self._group(group)
        self.boundary()
        self.focus_id = group
        self.selected_id = None
