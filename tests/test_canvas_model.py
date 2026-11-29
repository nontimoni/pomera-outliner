import unittest
from copy import deepcopy

from pomera.canvas_model import CanvasDocument


class CanvasModelTests(unittest.TestCase):
    def test_creation_move_links_group_and_undo(self):
        doc = CanvasDocument()
        first = doc.create_text("考え", -5000, 20)
        second = doc.create_text("続き", 200, 80)
        doc.connect(first, second, "arrow")
        doc.move("root", {first: (-4900, 40)})
        before = doc.to_dict()
        group = doc.group_nodes([first, second], "まとめ")
        self.assertEqual(doc.visible_items(), [{"id": group, "x": -4900, "y": 40}])
        self.assertEqual(doc.nodes[group]["members"], [{"id": first, "x": 0, "y": 0}, {"id": second, "x": 5100, "y": 40}])
        doc.appearance["font_size"] = 28
        self.assertTrue(doc.undo())
        self.assertEqual(doc.nodes, before["nodes"])
        self.assertEqual(doc.appearance["font_size"], 28)
        self.assertTrue(doc.redo())
        doc.set_focus(group)
        self.assertEqual([m["id"] for m in doc.visible_items()], [first, second])
        self.assertEqual(doc.parents_of(first), [group])

    def test_delete_group_preserves_children_and_undo_restores_links(self):
        doc = CanvasDocument()
        first = doc.create_text("残る", 10, 20)
        second = doc.create_text("関連", 50, 60)
        doc.connect(second, first)
        group = doc.group_nodes([first])
        before = deepcopy(doc.nodes)
        doc.delete(["root", group])
        self.assertIn("root", doc.nodes)
        self.assertIn(first, doc.nodes)
        self.assertEqual(doc.parents_of(first), ["root"])
        doc.undo()
        self.assertEqual(doc.nodes, before)
        doc.delete([first])
        self.assertEqual(doc.nodes[second]["links"], [])
        doc.undo()
        self.assertEqual(doc.nodes[second]["links"], [{"to": first, "kind": "line"}])

    def test_unknown_node_fields_refs_and_alias_survive_snapshot(self):
        doc = CanvasDocument()
        first = doc.create_text("原本", 10, 20)
        group = doc.create_text("別", 30, 50, node_type="group")
        doc.nodes[group]["refs"] = [{"id": first, "x": 300, "y": -20, "w": 240, "custom": [1, 2]}]
        alias = doc.create_text("引用", 90, 100, node_type="alias")
        doc.nodes[alias]["target"] = first
        doc.nodes[first]["extra_future"] = {"value": "変更しない", "nested": [True, None, 2]}
        before = doc.to_dict()
        loaded = CanvasDocument.from_dict(before)
        self.assertEqual(loaded.to_dict(), before)
        self.assertEqual(loaded.display_node(alias)["id"], first)
        self.assertTrue(loaded.visible_items(group)[0]["ref"])
        loaded.move(group, {first: (401, 80)})
        self.assertEqual(loaded.nodes[group]["refs"][0]["custom"], [1, 2])

    def test_typing_grouped_undo_and_connection_toggle(self):
        doc = CanvasDocument()
        first = doc.create_text("A", 0, 0)
        doc.set_text(first, "AB")
        doc.set_text(first, "ABC", "本文")
        doc.undo()
        self.assertEqual(doc.nodes[first]["title"], "A")
        second = doc.create_text("B", 100, 0)
        doc.connect(first, second)
        doc.connect(first, second, toggle=True)
        self.assertEqual(doc.nodes[first]["links"], [])

    def test_invalid_coordinates_and_ids_rejected(self):
        doc = CanvasDocument()
        with self.assertRaises(ValueError):
            doc.create_text("x", float("nan"), 0)
        data = doc.to_dict()
        data["nodes"]["../bad"] = data["nodes"]["root"]
        with self.assertRaises(ValueError):
            CanvasDocument.from_dict(data)
