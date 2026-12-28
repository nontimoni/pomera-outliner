import copy
import json
import unittest

from pomera.model import Node, Outline


class OutlineTests(unittest.TestCase):
    def setUp(self):
        self.outline = Outline()
        self.a = self.outline.selected_id
        self.outline.set_text(self.a, "第一章")
        self.b = self.outline.add_after(self.a, "第二章")
        self.c = self.outline.add_after(self.b, "第三章")

    def test_indent_moves_entire_branch_and_undo_restores(self):
        outline = self.outline
        self.assertTrue(outline.indent(self.c))
        self.assertTrue(outline.indent(self.b))
        self.assertEqual(outline.nodes[self.a].children, [self.b])
        self.assertEqual(outline.nodes[self.b].children, [self.c])
        self.assertEqual(outline.visible_rows(), [(self.a, 0), (self.b, 1), (self.c, 2)])
        self.assertTrue(outline.undo())
        self.assertEqual(outline.roots, [self.a, self.b])
        self.assertEqual(outline.nodes[self.b].children, [self.c])
        self.assertTrue(outline.redo())
        self.assertEqual(outline.nodes[self.a].children, [self.b])

    def test_outdent_preserves_children_and_places_after_parent(self):
        outline = self.outline
        outline.indent(self.c)
        outline.indent(self.b)
        self.assertTrue(outline.outdent(self.b))
        self.assertEqual(outline.roots, [self.a, self.b])
        self.assertEqual(outline.nodes[self.b].children, [self.c])
        self.assertIsNone(outline.nodes[self.b].parent)

    def test_move_sibling_moves_branch(self):
        outline = self.outline
        outline.indent(self.c)
        self.assertTrue(outline.move(self.b, -1))
        self.assertEqual(outline.roots, [self.b, self.a])
        self.assertEqual(outline.visible_rows(), [(self.b, 0), (self.c, 1), (self.a, 0)])
        self.assertFalse(outline.move(self.b, -1))
        self.assertTrue(outline.undo())
        self.assertEqual(outline.roots, [self.a, self.b])

    def test_collapse_keeps_hidden_content(self):
        outline = self.outline
        outline.indent(self.c)
        outline.set_collapsed(self.b, True)
        self.assertEqual(outline.visible_rows(), [(self.a, 0), (self.b, 0)])
        self.assertEqual(outline.nodes[self.c].text, "第三章")
        outline.zoom(self.b)
        self.assertEqual(outline.visible_rows(), [(self.b, 0), (self.c, 1)])
        self.assertFalse(outline.outdent(self.c))
        outline.zoom(None)
        outline.toggle_collapse(self.b)
        self.assertIn((self.c, 1), outline.visible_rows())

    def test_split_midline_preserves_existing_children(self):
        outline = self.outline
        outline.indent(self.c)
        new_id = outline.split(self.b, 1)
        self.assertEqual(outline.nodes[self.b].text, "第")
        self.assertEqual(outline.nodes[new_id].text, "二章")
        self.assertEqual(outline.roots, [self.a, self.b, new_id])
        self.assertEqual(outline.nodes[self.b].children, [self.c])
        outline.undo()
        self.assertEqual(outline.nodes[self.b].text, "第二章")
        self.assertNotIn(new_id, outline.nodes)

    def test_enter_after_expanded_parent_creates_sibling_after_branch(self):
        outline = self.outline
        outline.indent(self.c)
        new_id = outline.split(self.b, len(outline.nodes[self.b].text))
        self.assertEqual(outline.nodes[self.b].children, [self.c])
        self.assertIsNone(outline.nodes[new_id].parent)
        self.assertEqual(outline.visible_rows()[-3:], [(self.b, 0), (self.c, 1), (new_id, 0)])

    def test_enter_after_collapsed_parent_creates_sibling(self):
        outline = self.outline
        outline.indent(self.c)
        outline.set_collapsed(self.b, True)
        new_id = outline.split(self.b, len(outline.nodes[self.b].text))
        self.assertEqual(outline.roots, [self.a, self.b, new_id])
        self.assertEqual(outline.nodes[self.b].children, [self.c])

    def test_split_focused_title_reveals_sibling_and_undo_restores_focus(self):
        outline = self.outline
        outline.set_collapsed(self.b, True)
        outline.zoom(self.b)
        new_id = outline.split(self.b, 1)
        self.assertIsNone(outline.nodes[new_id].parent)
        self.assertEqual(outline.nodes[new_id].text, "二章")
        self.assertIsNone(outline.focus_id)
        self.assertEqual(outline.visible_rows(), [(self.a, 0), (self.b, 0), (new_id, 0), (self.c, 0)])
        self.assertEqual(outline.selected_id, new_id)
        self.assertTrue(outline.undo())
        self.assertEqual(outline.focus_id, self.b)
        self.assertEqual(outline.visible_rows(), [(self.b, 0)])

    def test_typing_is_coalesced_and_boundary_separates_history(self):
        outline = self.outline
        outline.set_text(self.a, "日")
        outline.set_text(self.a, "日本")
        outline.set_text(self.a, "日本語")
        outline.boundary()
        outline.set_text(self.a, "日本語入力")
        outline.undo()
        self.assertEqual(outline.nodes[self.a].text, "日本語")
        outline.undo()
        self.assertEqual(outline.nodes[self.a].text, "第一章")
        outline.redo()
        self.assertEqual(outline.nodes[self.a].text, "日本語")
        outline.set_note(self.a, "ノート")
        self.assertFalse(outline.redo())

    def test_merge_keeps_descendants_and_notes(self):
        outline = self.outline
        outline.indent(self.c)
        outline.set_note(self.a, "前のメモ")
        outline.set_note(self.b, "後のメモ")
        result = outline.merge_previous(self.b)
        self.assertEqual(result, (self.a, len("第一章")))
        self.assertEqual(outline.nodes[self.a].text, "第一章第二章")
        self.assertEqual(outline.nodes[self.a].note, "前のメモ\n後のメモ")
        self.assertEqual(outline.nodes[self.c].parent, self.a)
        self.assertEqual(outline.nodes[self.a].children, [self.c])
        self.assertNotIn(self.b, outline.nodes)
        outline.undo()
        self.assertEqual(outline.nodes[self.c].parent, self.b)
        self.assertIn(self.b, outline.nodes)

    def test_delete_collapsed_branch_and_undo(self):
        outline = self.outline
        outline.indent(self.c)
        outline.set_collapsed(self.b, True)
        outline.zoom(self.b)
        outline.delete(self.b)
        self.assertNotIn(self.b, outline.nodes)
        self.assertNotIn(self.c, outline.nodes)
        self.assertIsNone(outline.focus_id)
        outline.undo()
        self.assertEqual(outline.focus_id, self.b)
        self.assertEqual(outline.nodes[self.b].children, [self.c])
        self.assertTrue(outline.nodes[self.b].collapsed)

    def test_delete_every_root_retains_blank_document(self):
        outline = Outline()
        original = outline.selected_id
        selected = outline.delete(original)
        self.assertEqual(outline.roots, [selected])
        self.assertEqual(outline.nodes[selected].text, "")
        self.assertNotEqual(selected, original)
        outline.undo()
        self.assertEqual(outline.roots, [original])

    def test_deep_flat_roundtrip_has_no_recursive_limit(self):
        outline = Outline()
        outline.nodes.clear()
        count = 2500
        for index in range(count):
            node_id = str(index)
            outline.nodes[node_id] = Node(
                node_id, text="階層 " + node_id,
                parent=str(index - 1) if index else None,
                children=[str(index + 1)] if index + 1 < count else [],
            )
        outline.roots = ["0"]
        outline.selected_id = str(count - 1)
        restored = Outline.from_dict(json.loads(json.dumps(outline.to_dict())))
        self.assertEqual(len(restored.visible_rows()), count)
        self.assertEqual(restored.visible_rows()[-1], (str(count - 1), count - 1))
        restored.delete("0")
        self.assertEqual(len(restored.nodes), 1)
        restored.undo()
        self.assertEqual(len(restored.nodes), count)

    def test_ten_thousand_rows_and_unbounded_text(self):
        outline = Outline()
        outline.nodes = {str(i): Node(str(i), text="行 " + str(i)) for i in range(10000)}
        outline.roots = list(outline.nodes)
        outline.selected_id = "9999"
        outline.nodes["9999"].text = "長い文章🌳" * 20000
        restored = Outline.from_dict(json.loads(json.dumps(outline.to_dict())))
        self.assertEqual(len(restored.visible_rows()), 10000)
        self.assertEqual(restored.nodes["9999"].text, outline.nodes["9999"].text)

    def test_invalid_graphs_and_types_are_rejected(self):
        base = self.outline.to_dict()
        variants = []
        bad = copy.deepcopy(base)
        bad["roots"].append(self.a)
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["nodes"][self.a]["children"] = [self.b]
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["nodes"][self.a]["parent"] = "missing"
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["nodes"][self.a]["collapsed"] = 1
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["selected_id"] = "missing"
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["focus_id"] = []
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["version"] = True
        variants.append(bad)
        bad = copy.deepcopy(base)
        bad["roots"] = [self.a]
        bad["nodes"][self.b]["parent"] = self.c
        bad["nodes"][self.b]["children"] = [self.c]
        bad["nodes"][self.c]["parent"] = self.b
        bad["nodes"][self.c]["children"] = [self.b]
        variants.append(bad)
        for index, data in enumerate(variants):
            with self.subTest(index=index), self.assertRaises(ValueError):
                Outline.from_dict(data)


if __name__ == "__main__":
    unittest.main()
