"""An iterative, flat outline model independent of the GUI toolkit."""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple
from uuid import uuid4


@dataclass
class Node:
    id: str
    text: str = ""
    note: str = ""
    parent: Optional[str] = None
    children: List[str] = field(default_factory=list)
    collapsed: bool = False
    completed: bool = False


class Outline:
    """A forest with no configured limit on document depth, width, or length.

    History is bounded to 100 transactions; document contents are not bounded.
    Node IDs and parent/child references keep serialization shallow even for
    thousands of nesting levels. Traversal never uses Python recursion.
    """

    kind = "outline"
    HISTORY_LIMIT = 100

    def __init__(self, kind="outline"):
        self.kind = self._validate_kind(kind)
        node = Node(uuid4().hex)
        self.nodes: Dict[str, Node] = {node.id: node}
        self.roots: List[str] = [node.id]
        self.focus_id: Optional[str] = None
        self.selected_id: str = node.id
        # None marks legacy/new documents whose display preferences have not
        # yet been initialized by the editor. Preferences travel with the file.
        self.appearance: Optional[dict] = self._plain_appearance() if kind == "plain" else None
        self.bookmark_export: Optional[dict] = None
        self._root_level_origins: Dict[str, dict] = {}
        self._undo: List[dict] = []
        self._redo: List[dict] = []
        self._edit_key = None

    @staticmethod
    def _validate_kind(kind):
        if kind not in ("outline", "plain"):
            raise ValueError("Invalid outline: unsupported document kind")
        return kind

    @staticmethod
    def _plain_appearance():
        return {"font_size": 14, "writing_mode": "horizontal", "wrap_lines": True}

    def to_dict(self) -> dict:
        data = {
            "version": 1,
            "nodes": {
                node_id: {
                    "id": node.id,
                    "text": node.text,
                    "note": node.note,
                    "parent": node.parent,
                    "children": list(node.children),
                    "collapsed": node.collapsed,
                    "completed": node.completed,
                }
                for node_id, node in self.nodes.items()
            },
            "roots": list(self.roots),
            "focus_id": self.focus_id,
            "selected_id": self.selected_id,
        }
        if self.kind != "outline":
            data["kind"] = self._validate_kind(self.kind)
        if self.appearance is not None:
            data["appearance"] = dict(self.appearance)
        if self.bookmark_export is not None:
            data['bookmark_export'] = {**self.bookmark_export,
                                       'copied_ids': list(self.bookmark_export['copied_ids'])}
        if self._root_level_origins:
            data["root_level_origins"] = {
                node_id: dict(origin)
                for node_id, origin in self._root_level_origins.items()
            }
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Outline":
        def invalid(message):
            raise ValueError("Invalid outline: " + message)

        if not isinstance(data, dict):
            invalid("document must be an object")
        if type(data.get("version")) is not int or data["version"] != 1:
            invalid("unsupported format version")
        kind = cls._validate_kind(data.get("kind", "outline"))
        # Older documents may carry sentence_nesting; the retired input mode
        # is ignored while all existing manuscript nodes remain unchanged.
        appearance = data.get("appearance")
        if "appearance" in data:
            if not isinstance(appearance, dict):
                invalid("appearance must be an object")
            font_size = appearance.get("font_size")
            writing_mode = appearance.get("writing_mode")
            if type(font_size) is not int or not 8 <= font_size <= 72:
                invalid("font_size must be an integer from 8 to 72")
            if writing_mode not in ("horizontal", "vertical"):
                invalid("writing_mode must be horizontal or vertical")
            if "wrap_lines" in appearance and type(appearance["wrap_lines"]) is not bool:
                invalid("wrap_lines must be a boolean")
            appearance = {key: appearance[key] for key in ("font_size", "writing_mode", "wrap_lines") if key in appearance}
        bookmark_export = data.get('bookmark_export')
        if bookmark_export is not None:
            if (not isinstance(bookmark_export, dict) or bookmark_export.get('version') != 1
                    or not isinstance(bookmark_export.get('id'), str) or not bookmark_export['id']
                    or not isinstance(bookmark_export.get('copied_ids'), list)
                    or not all(isinstance(i, str) and i for i in bookmark_export['copied_ids'])
                    or len(set(bookmark_export['copied_ids'])) != len(bookmark_export['copied_ids'])):
                invalid('invalid bookmark export metadata')
            bookmark_export = {'version': 1, 'id': bookmark_export['id'],
                               'copied_ids': list(bookmark_export['copied_ids'])}
        raw_nodes = data.get("nodes")
        roots = data.get("roots")
        if not isinstance(raw_nodes, dict) or not raw_nodes:
            invalid("nodes must be a nonempty object")
        if not isinstance(roots, list) or not roots:
            invalid("roots must be a nonempty list")
        if not all(isinstance(item, str) and item for item in roots):
            invalid("root IDs must be nonempty strings")
        if len(roots) != len(set(roots)):
            invalid("duplicate roots")
        parsed = {}
        for node_id, raw in raw_nodes.items():
            if not isinstance(node_id, str) or not node_id:
                invalid("node IDs must be nonempty strings")
            if not isinstance(raw, dict) or raw.get("id") != node_id:
                invalid("node ID does not match its key")
            if not isinstance(raw.get("text"), str) or not isinstance(raw.get("note"), str):
                invalid("text and note must be strings")
            if "parent" not in raw:
                invalid("missing parent")
            parent = raw["parent"]
            if parent is not None and (not isinstance(parent, str) or not parent):
                invalid("parent must be a node ID or null")
            children = raw.get("children")
            if not isinstance(children, list) or not all(
                isinstance(child, str) and child for child in children
            ):
                invalid("children must be a list of node IDs")
            if len(children) != len(set(children)):
                invalid("duplicate children")
            if type(raw.get("collapsed")) is not bool or type(raw.get("completed")) is not bool:
                invalid("collapsed and completed must be boolean")
            parsed[node_id] = Node(
                node_id, raw["text"], raw["note"], parent,
                list(children), raw["collapsed"], raw["completed"],
            )
        for node_id, node in parsed.items():
            if node.parent is not None and node.parent not in parsed:
                invalid("missing parent node")
            for child in node.children:
                if child not in parsed or parsed[child].parent != node_id:
                    invalid("inconsistent child/parent relationship")
        for root in roots:
            if root not in parsed or parsed[root].parent is not None:
                invalid("invalid root")
        visited = set()
        stack = list(roots)
        while stack:
            node_id = stack.pop()
            if node_id in visited:
                invalid("cycle or repeated node")
            visited.add(node_id)
            stack.extend(parsed[node_id].children)
        if len(visited) != len(parsed):
            invalid("unreachable nodes or cycle")
        focus = data.get("focus_id")
        selected = data.get("selected_id")
        if focus is not None and (not isinstance(focus, str) or focus not in parsed):
            invalid("invalid focus ID")
        if not isinstance(selected, str) or selected not in parsed:
            invalid("invalid selection ID")
        raw_origins = data.get("root_level_origins", {})
        if not isinstance(raw_origins, dict):
            invalid("root_level_origins must be an object")
        origins = {}
        for node_id, origin in raw_origins.items():
            if node_id not in parsed or parsed[node_id].parent is not None:
                invalid("root-level origin must belong to a root item")
            if not isinstance(origin, dict):
                invalid("root-level origin must be an object")
            parent_id = origin.get("parent_id")
            if not isinstance(parent_id, str) or not parent_id:
                invalid("root-level origin parent must be a node ID")
            index = origin.get("index")
            if type(index) is not int or index < 0:
                invalid("root-level origin index must be a nonnegative integer")
            restored_origin = {"parent_id": parent_id, "index": index}
            for key in ("previous_sibling_id", "next_sibling_id", "focus_id"):
                value = origin.get(key)
                if value is not None and (not isinstance(value, str) or not value):
                    invalid("root-level origin " + key + " must be a node ID or null")
                restored_origin[key] = value
            # Referenced items may have been deleted or moved since promotion.
            # Keep that origin so Tab cannot silently choose a different parent.
            origins[node_id] = restored_origin
        if kind == "plain":
            # Only the root text is editable in this mode. Never open an
            # incorrectly tagged outline with inaccessible content.
            node = parsed[roots[0]]
            if (len(parsed) != 1 or node.note or node.collapsed or node.completed
                    or focus is not None or origins or bookmark_export is not None):
                invalid("plain documents must contain a single unadorned root")
            appearance = {**cls._plain_appearance(), **(appearance or {})}
        outline = cls.__new__(cls)
        outline.kind = kind
        outline.nodes = parsed
        outline.roots = list(roots)
        outline.focus_id = focus
        outline.selected_id = selected
        outline.appearance = appearance
        outline.bookmark_export = bookmark_export
        outline._root_level_origins = origins
        outline._undo = []
        outline._redo = []
        outline._edit_key = None
        return outline

    def visible_rows(self) -> List[Tuple[str, int]]:
        start = [self.focus_id] if self.focus_id is not None else self.roots
        stack = [(node_id, 0) for node_id in reversed(start)]
        rows = []
        while stack:
            node_id, depth = stack.pop()
            rows.append((node_id, depth))
            node = self.nodes[node_id]
            if not node.collapsed or node_id == self.focus_id:
                stack.extend((child, depth + 1) for child in reversed(node.children))
        return rows

    def _siblings(self, node_id: str) -> List[str]:
        parent = self.nodes[node_id].parent
        return self.roots if parent is None else self.nodes[parent].children

    def boundary(self):
        """End the current typing transaction without changing the document."""
        self._edit_key = None

    def _record(self, edit_key=None):
        if edit_key is None or edit_key != self._edit_key:
            self._undo.append(self.to_dict())
            if len(self._undo) > self.HISTORY_LIMIT:
                del self._undo[0]
        self._redo.clear()
        self._edit_key = edit_key

    def _restore(self, data):
        restored = self.from_dict(data)
        self.nodes = restored.nodes
        self.roots = restored.roots
        self.focus_id = restored.focus_id
        self.selected_id = restored.selected_id
        self._root_level_origins = restored._root_level_origins
        # Undo/redo changes manuscript editing, not display settings or the
        # bookmark IDs already copied. Deleted/undone copies must not reappear.
        self.boundary()

    def undo(self) -> bool:
        self.boundary()
        if not self._undo:
            return False
        self._redo.append(self.to_dict())
        self._restore(self._undo.pop())
        return True

    def redo(self) -> bool:
        self.boundary()
        if not self._redo:
            return False
        self._undo.append(self.to_dict())
        self._restore(self._redo.pop())
        return True

    def set_text(self, node_id: str, text: str):
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        if self.nodes[node_id].text != text:
            self._record((node_id, "text"))
            self.nodes[node_id].text = text
            self.selected_id = node_id

    def set_note(self, node_id: str, note: str):
        if not isinstance(note, str):
            raise TypeError("note must be a string")
        if self.nodes[node_id].note != note:
            self._record((node_id, "note"))
            self.nodes[node_id].note = note
            self.selected_id = node_id

    def add_after(self, node_id: str, text: str = "") -> str:
        if not isinstance(text, str):
            raise TypeError("text must be a string")
        self._record()
        node = Node(uuid4().hex, text=text, parent=self.nodes[node_id].parent)
        siblings = self._siblings(node_id)
        siblings.insert(siblings.index(node_id) + 1, node.id)
        self.nodes[node.id] = node
        self.selected_id = node.id
        return node.id

    def append_to_focus(self) -> str:
        """Append an empty item at the end of the displayed outline scope."""
        self._record()
        node = Node(uuid4().hex, parent=self.focus_id)
        siblings = self.roots if self.focus_id is None else self.nodes[self.focus_id].children
        siblings.append(node.id)
        self.nodes[node.id] = node
        self.selected_id = node.id
        return node.id

    def split(self, node_id: str, position: int) -> str:
        node = self.nodes[node_id]
        position = max(0, min(len(node.text), position))
        self._record()
        new_node = Node(uuid4().hex, text=node.text[position:])
        if node_id == self.focus_id or (
            position == len(node.text) and node.children and not node.collapsed
        ):
            new_node.parent = node_id
            node.children.insert(0, new_node.id)
        else:
            new_node.parent = node.parent
            siblings = self._siblings(node_id)
            siblings.insert(siblings.index(node_id) + 1, new_node.id)
        node.text = node.text[:position]
        self.nodes[new_node.id] = new_node
        self.selected_id = new_node.id
        return new_node.id

    def split_to_child(self, node_id: str, position: int) -> str:
        """Keep text before position and continue in a new first child."""
        node = self.nodes[node_id]
        position = max(0, min(len(node.text), position))
        self._record()
        child = Node(uuid4().hex, text=node.text[position:], parent=node_id)
        node.text = node.text[:position]
        node.children.insert(0, child.id)
        node.collapsed = False
        self.nodes[child.id] = child
        self.selected_id = child.id
        return child.id

    def indent(self, node_id: str) -> bool:
        siblings = self._siblings(node_id)
        index = siblings.index(node_id)
        if index == 0 or node_id == self.focus_id:
            self.boundary()
            return False
        self._record()
        parent_id = siblings[index - 1]
        siblings.pop(index)
        parent = self.nodes[parent_id]
        parent.children.append(node_id)
        parent.collapsed = False
        self.nodes[node_id].parent = parent_id
        self._root_level_origins.pop(node_id, None)
        self.selected_id = node_id
        return True

    def outdent(self, node_id: str) -> bool:
        node = self.nodes[node_id]
        parent_id = node.parent
        if parent_id is None or node_id == self.focus_id or parent_id == self.focus_id:
            self.boundary()
            return False
        self._record()
        parent = self.nodes[parent_id]
        parent.children.remove(node_id)
        siblings = self._siblings(parent_id)
        siblings.insert(siblings.index(parent_id) + 1, node_id)
        node.parent = parent.parent
        self._root_level_origins.pop(node_id, None)
        self.selected_id = node_id
        return True

    def promote_to_root(self, node_id: str) -> bool:
        """Move a whole branch after its root ancestor in one transaction."""
        node = self.nodes[node_id]
        if node.parent is None:
            self.boundary()
            return False
        root_id = node.parent
        while self.nodes[root_id].parent is not None:
            root_id = self.nodes[root_id].parent
        self._record()
        self.nodes[node.parent].children.remove(node_id)
        self.roots.insert(self.roots.index(root_id) + 1, node_id)
        node.parent = None
        self._root_level_origins.pop(node_id, None)
        self.focus_id = None
        self.selected_id = node_id
        return True

    def toggle_root_level(self, node_id: str) -> bool:
        """Promote a branch, or restore its saved parent and sibling position.

        A root without a saved origin becomes a child of the preceding visible
        item. Origins contain structure only, so edits made while promoted stay
        with the branch when it returns.
        """
        node = self.nodes[node_id]
        if node.parent is not None:
            siblings = self._siblings(node_id)
            index = siblings.index(node_id)
            origin = {
                "parent_id": node.parent,
                "index": index,
                "previous_sibling_id": siblings[index - 1] if index else None,
                "next_sibling_id": siblings[index + 1] if index + 1 < len(siblings) else None,
                "focus_id": self.focus_id,
            }
            self.promote_to_root(node_id)
            self._root_level_origins[node_id] = origin
            return True

        origin = self._root_level_origins.get(node_id)
        if origin is not None:
            parent_id = origin["parent_id"]
            if parent_id not in self.nodes:
                self.boundary()
                return False
            ancestors = set()
            current = parent_id
            while current is not None:
                if current == node_id:
                    self.boundary()
                    return False
                ancestors.add(current)
                current = self.nodes[current].parent
            parent = self.nodes[parent_id]
            if origin["next_sibling_id"] in parent.children:
                index = parent.children.index(origin["next_sibling_id"])
            elif origin["previous_sibling_id"] in parent.children:
                index = parent.children.index(origin["previous_sibling_id"]) + 1
            else:
                index = min(origin["index"], len(parent.children))
            self._record()
            self.roots.remove(node_id)
            parent.children.insert(index, node_id)
            node.parent = parent_id
            self._root_level_origins.pop(node_id)
            focus_id = origin["focus_id"]
            self.focus_id = focus_id if focus_id == node_id or focus_id in ancestors else None
            # The restored item must remain reachable by the editor even if a
            # containing branch was collapsed while the item was at root level.
            if self.focus_id != node_id:
                current = parent_id
                while current is not None and current != self.focus_id:
                    self.nodes[current].collapsed = False
                    current = self.nodes[current].parent
            self.selected_id = node_id
            return True

        rows = self.visible_rows()
        row = next((index for index, (current, _) in enumerate(rows) if current == node_id), 0)
        if row == 0:
            self.boundary()
            return False
        parent_id = rows[row - 1][0]
        self._record()
        self.roots.remove(node_id)
        parent = self.nodes[parent_id]
        parent.children.append(node_id)
        parent.collapsed = False
        node.parent = parent_id
        self.selected_id = node_id
        return True

    def move(self, node_id: str, direction: int) -> bool:
        if direction not in (-1, 1):
            raise ValueError("direction must be -1 or 1")
        siblings = self._siblings(node_id)
        index = siblings.index(node_id)
        target = index + direction
        if target < 0 or target >= len(siblings) or node_id == self.focus_id:
            self.boundary()
            return False
        self._record()
        siblings[index], siblings[target] = siblings[target], siblings[index]
        self.selected_id = node_id
        return True

    def set_collapsed(self, node_id: str, collapsed: bool):
        if type(collapsed) is not bool:
            raise TypeError("collapsed must be boolean")
        node = self.nodes[node_id]
        if node.collapsed != collapsed:
            self._record()
            node.collapsed = collapsed
            self.selected_id = node_id

    def toggle_collapse(self, node_id: str):
        self.set_collapsed(node_id, not self.nodes[node_id].collapsed)

    def toggle_completed(self, node_id: str):
        self._record()
        self.nodes[node_id].completed = not self.nodes[node_id].completed
        self.selected_id = node_id

    def delete(self, node_id: str) -> str:
        node = self.nodes[node_id]
        self._record()
        siblings = self._siblings(node_id)
        index = siblings.index(node_id)
        siblings.remove(node_id)
        target = (siblings[min(index, len(siblings) - 1)] if siblings else node.parent)
        stack = [node_id]
        deleted = set()
        while stack:
            current = stack.pop()
            deleted.add(current)
            stack.extend(self.nodes[current].children)
            del self.nodes[current]
            self._root_level_origins.pop(current, None)
        if not self.roots:
            blank = Node(uuid4().hex)
            self.nodes[blank.id] = blank
            self.roots = [blank.id]
            target = blank.id
        if self.focus_id in deleted:
            self.focus_id = node.parent if node.parent in self.nodes else None
        self.selected_id = target if target in self.nodes else self.roots[0]
        return self.selected_id

    def remove_empty_heading(self, node_id: str) -> Optional[str]:
        """Lift the visible children into an empty heading's slot in one undo step."""
        node = self.nodes[node_id]
        if (node.text or node.note or not node.children or node.collapsed
                or node_id == self.focus_id):
            return None
        siblings = self._siblings(node_id)
        index = siblings.index(node_id)
        self._record()
        siblings[index:index + 1] = node.children
        for child_id in node.children:
            self.nodes[child_id].parent = node.parent
        self.selected_id = node.children[0]
        self._root_level_origins.pop(node_id, None)
        del self.nodes[node_id]
        return self.selected_id

    def merge_empty_parent(self, node_id: str) -> Optional[Tuple[str, int]]:
        """Reverse Enter at text start by filling its now-empty parent.

        Only the first child of an empty-text parent is eligible. Splice the
        child's descendants into its place, retaining other children, notes
        and the parent's identity. A zoom root never crosses its boundary.
        """
        node = self.nodes[node_id]
        if node_id == self.focus_id or node.parent is None:
            return None
        parent = self.nodes[node.parent]
        if parent.text or not parent.children or parent.children[0] != node_id:
            return None
        self._record()
        parent.text = node.text
        if node.note:
            parent.note += ("\n" if parent.note else "") + node.note
        for child_id in node.children:
            self.nodes[child_id].parent = parent.id
        parent.children[0:1] = node.children
        parent.completed = parent.completed or node.completed
        parent.collapsed = False
        del self.nodes[node_id]
        self._root_level_origins.pop(node_id, None)
        self.selected_id = parent.id
        return parent.id, 0

    def merge_previous(self, node_id: str) -> Optional[Tuple[str, int]]:
        """Join the preceding visible item, retaining notes and descendants.

        A first child joins its parent; after an expanded branch, the last
        visible descendant is the target. Never cross a zoom boundary or
        merge an item hidden by a collapsed ancestor.
        """
        previous_id = None
        for visible_id, _ in self.visible_rows():
            if visible_id == node_id:
                break
            previous_id = visible_id
        else:
            previous_id = None
        if previous_id is None:
            self.boundary()
            return None
        self._record()
        previous = self.nodes[previous_id]
        node = self.nodes[node_id]
        cursor = len(previous.text)
        previous.text += node.text
        if node.note:
            previous.note += ("\n" if previous.note else "") + node.note
        siblings = self._siblings(node_id)
        index = siblings.index(node_id)
        for child_id in node.children:
            self.nodes[child_id].parent = previous_id
        if node.parent == previous_id:
            # Replace the first child in place, ahead of its later siblings.
            # Appending here would leave the deleted child dangling or reorder
            # its descendants behind the rest of the parent's children.
            siblings[index:index + 1] = node.children
        else:
            previous.children.extend(node.children)
            siblings.pop(index)
        previous.completed = previous.completed or node.completed
        previous.collapsed = False
        del self.nodes[node_id]
        self._root_level_origins.pop(node_id, None)
        self.selected_id = previous_id
        return previous_id, cursor

    def zoom(self, node_id: Optional[str]):
        if node_id is not None and node_id not in self.nodes:
            raise KeyError(node_id)
        self.boundary()
        self.focus_id = node_id
        if node_id is not None:
            self.selected_id = node_id

