"""Reversible Tab hierarchy changes, including persistent restore positions."""
import copy
import unittest

from pomera.model import Node, Outline


def branched_outline(focus=None):
    outline = Outline()
    outline.nodes = {
        "before": Node("before", "Before"),
        "root": Node("root", "Root", children=["left", "parent", "right"]),
        "left": Node("left", "Left", parent="root"),
        "parent": Node("parent", "Parent", parent="root", children=["pre", "target", "post"]),
        "pre": Node("pre", "Pre", parent="parent"),
        "target": Node("target", "Target", "Note", "parent", ["child"], False, True),
        "child": Node("child", "Child", parent="target", children=["grandchild"]),
        "grandchild": Node("grandchild", "Grandchild", parent="child"),
        "post": Node("post", "Post", parent="parent"),
        "right": Node("right", "Right", parent="root"),
        "after": Node("after", "After"),
    }
    outline.roots = ["before", "root", "after"]
    outline.selected_id = "target"
    outline.focus_id = focus
    return outline


class TabRootLevelModelTests(unittest.TestCase):
    def assert_valid(self, outline):
        self.assertEqual(Outline.from_dict(outline.to_dict()).to_dict(), outline.to_dict())

    def test_deep_branch_returns_to_original_parent_and_order(self):
        outline = branched_outline()
        before = outline.to_dict()

        self.assertTrue(outline.toggle_root_level("target"))
        self.assertEqual(outline.roots, ["before", "root", "target", "after"])
        self.assertEqual(outline.nodes["parent"].children, ["pre", "post"])
        self.assertEqual(outline.visible_rows()[-5][0], "right")
        self.assertEqual(outline.nodes["target"].children, ["child"])
        self.assertEqual(outline.nodes["child"].parent, "target")
        self.assertEqual(outline.nodes["grandchild"].parent, "child")
        self.assert_valid(outline)

        self.assertTrue(outline.toggle_root_level("target"))
        self.assertEqual(outline.to_dict(), before)
        self.assert_valid(outline)

    def test_edits_and_new_descendants_survive_restore_and_undo(self):
        outline = branched_outline()
        outline.toggle_root_level("target")
        outline.set_text("target", "Edited at root")
        outline.set_note("child", "Edited descendant")
        added = outline.split_to_child("target", 6)
        outline.set_collapsed("target", True)
        promoted = outline.to_dict()

        self.assertTrue(outline.toggle_root_level("target"))
        restored = outline.to_dict()
        self.assertEqual(outline.nodes["target"].text, "Edited")
        self.assertEqual(outline.nodes[added].text, " at root")
        self.assertEqual(outline.nodes["child"].note, "Edited descendant")
        self.assertTrue(outline.nodes["target"].collapsed)
        self.assertEqual(outline.nodes["target"].children, [added, "child"])
        self.assertTrue(outline.undo())
        self.assertEqual(outline.to_dict(), promoted)
        self.assertTrue(outline.redo())
        self.assertEqual(outline.to_dict(), restored)
        self.assert_valid(outline)

    def test_each_toggle_is_one_transaction_and_redo_preserves_origin(self):
        outline = branched_outline()
        before = outline.to_dict()
        outline.toggle_root_level("target")
        promoted = outline.to_dict()
        self.assertEqual(len(outline._undo), 1)
        self.assertTrue(outline.undo())
        self.assertEqual(outline.to_dict(), before)
        self.assertFalse(outline.undo())
        self.assertTrue(outline.redo())
        self.assertEqual(outline.to_dict(), promoted)
        outline.toggle_root_level("target")
        self.assertEqual(outline.to_dict(), before)
        self.assertEqual(len(outline._undo), 2)
        self.assertTrue(outline.undo())
        self.assertEqual(outline.to_dict(), promoted)
        self.assertTrue(outline.redo())
        self.assertEqual(outline.to_dict(), before)

    def test_reload_retains_origin_and_legacy_documents_have_no_metadata(self):
        outline = branched_outline()
        before = outline.to_dict()
        self.assertNotIn("root_level_origins", before)
        self.assertEqual(Outline.from_dict(before).to_dict(), before)
        outline.toggle_root_level("target")
        reloaded = Outline.from_dict(outline.to_dict())
        self.assertTrue(reloaded.toggle_root_level("target"))
        self.assertEqual(reloaded.to_dict(), before)

    def test_restore_uses_surviving_neighbors_before_numeric_index(self):
        for deleted in ((), ("post",), ("pre", "post")):
            with self.subTest(deleted=deleted):
                outline = branched_outline()
                outline.toggle_root_level("target")
                added = outline.split_to_child("parent", 0)
                for node_id in deleted:
                    outline.delete(node_id)
                self.assertTrue(outline.toggle_root_level("target"))
                expected = ([added, "pre", "target", "post"] if not deleted else
                            [added, "pre", "target"] if deleted == ("post",) else
                            [added, "target"])
                self.assertEqual(outline.nodes["parent"].children, expected)
                self.assert_valid(outline)

    def test_missing_original_parent_is_a_persistent_noop_without_fallback(self):
        outline = branched_outline()
        outline.toggle_root_level("target")
        outline.delete("parent")
        outline = Outline.from_dict(outline.to_dict())
        before = outline.to_dict()
        self.assertFalse(outline.toggle_root_level("target"))
        self.assertEqual(outline.to_dict(), before)
        self.assertFalse(outline.undo())
        self.assertIsNone(outline.nodes["target"].parent)
        self.assert_valid(outline)

    def test_original_parent_now_inside_target_cannot_create_cycle(self):
        outline = branched_outline()
        outline.toggle_root_level("target")
        outline.promote_to_root("parent")
        outline.move("parent", 1)
        outline.indent("parent")
        self.assertEqual(outline.nodes["parent"].parent, "target")
        before = outline.to_dict()
        history_length = len(outline._undo)
        self.assertFalse(outline.toggle_root_level("target"))
        self.assertEqual(outline.to_dict(), before)
        self.assertEqual(len(outline._undo), history_length)
        self.assert_valid(outline)

    def test_plain_root_attaches_to_preceding_visible_item_and_first_is_noop(self):
        outline = branched_outline()
        before = outline.to_dict()
        self.assertFalse(outline.toggle_root_level("before"))
        self.assertEqual(outline.to_dict(), before)
        self.assertFalse(outline.undo())
        self.assertTrue(outline.toggle_root_level("after"))
        self.assertEqual(outline.nodes["after"].parent, "right")
        self.assertEqual(outline.nodes["right"].children, ["after"])
        self.assertEqual(outline.roots, ["before", "root"])
        self.assertEqual(outline.selected_id, "after")
        attached = outline.to_dict()
        self.assertTrue(outline.toggle_root_level("after"))
        self.assertIsNone(outline.nodes["after"].parent)
        self.assertTrue(outline.toggle_root_level("after"))
        self.assertEqual(outline.to_dict(), attached)
        self.assert_valid(outline)

    def test_plain_root_uses_visible_folded_predecessor(self):
        outline = branched_outline()
        outline.nodes["root"].collapsed = True
        self.assertTrue(outline.toggle_root_level("after"))
        self.assertEqual(outline.nodes["after"].parent, "root")
        self.assertEqual(outline.nodes["root"].children[-1], "after")
        self.assertFalse(outline.nodes["root"].collapsed)
        self.assert_valid(outline)

    def test_zoom_is_cleared_for_promotion_and_restored_with_branch(self):
        for focus in ("root", "parent", "target"):
            with self.subTest(focus=focus):
                outline = branched_outline(focus)
                before = outline.to_dict()
                self.assertTrue(outline.toggle_root_level("target"))
                self.assertIsNone(outline.focus_id)
                reloaded = Outline.from_dict(outline.to_dict())
                self.assertTrue(reloaded.toggle_root_level("target"))
                self.assertEqual(reloaded.to_dict(), before)

    def test_changed_zoom_ancestor_cannot_hide_restored_selection(self):
        outline = branched_outline("root")
        outline.toggle_root_level("target")
        outline.promote_to_root("parent")
        outline.nodes["parent"].collapsed = True
        self.assertTrue(outline.toggle_root_level("target"))
        self.assertIsNone(outline.focus_id)
        self.assertFalse(outline.nodes["parent"].collapsed)
        self.assertIn("target", [node_id for node_id, _ in outline.visible_rows()])
        self.assert_valid(outline)

    def test_restoring_zoom_preserves_folds_outside_its_scope(self):
        outline = branched_outline("target")
        outline.nodes["root"].collapsed = True
        outline.nodes["parent"].collapsed = True
        before = outline.to_dict()
        outline.toggle_root_level("target")
        self.assertTrue(outline.toggle_root_level("target"))
        self.assertEqual(outline.to_dict(), before)
        self.assert_valid(outline)

    def test_other_hierarchy_commands_discard_origin_when_reparenting_target(self):
        outline = branched_outline()
        outline.toggle_root_level("target")
        self.assertTrue(outline.indent("target"))
        self.assertNotIn("root_level_origins", outline.to_dict())
        self.assertEqual(outline.nodes["target"].parent, "root")
        self.assertTrue(outline.promote_to_root("target"))
        self.assertNotIn("root_level_origins", outline.to_dict())
        self.assert_valid(outline)

    def test_removing_promoted_items_does_not_leave_invalid_metadata(self):
        for action in ("delete", "merge_previous"):
            with self.subTest(action=action):
                outline = branched_outline()
                outline.toggle_root_level("target")
                getattr(outline, action)("target")
                self.assertNotIn("root_level_origins", outline.to_dict())
                self.assert_valid(outline)
                self.assertTrue(outline.undo())
                self.assertTrue(outline.toggle_root_level("target"))
                self.assertEqual(outline.nodes["target"].parent, "parent")

    def test_invalid_origin_metadata_is_rejected(self):
        outline = branched_outline()
        outline.toggle_root_level("target")
        valid = outline.to_dict()
        for field, value in (("parent_id", None), ("parent_id", ""),
                             ("index", -1), ("index", True), ("index", "1"),
                             ("previous_sibling_id", 1), ("next_sibling_id", []),
                             ("focus_id", "")):
            with self.subTest(field=field, value=value):
                bad = copy.deepcopy(valid)
                bad["root_level_origins"]["target"][field] = value
                with self.assertRaises(ValueError):
                    Outline.from_dict(bad)
        for origins in (None, [], {"missing": {}}, {"parent": {}}, {"target": []}):
            with self.subTest(origins=origins):
                bad = copy.deepcopy(valid)
                bad["root_level_origins"] = origins
                with self.assertRaises(ValueError):
                    Outline.from_dict(bad)

    def test_deep_promotion_and_restoration_are_iterative(self):
        outline = Outline()
        count = 1802
        outline.nodes = {
            str(index): Node(str(index), parent=str(index - 1) if index else None,
                             children=[str(index + 1)] if index + 1 < count else [])
            for index in range(count)
        }
        outline.roots = ["0"]
        outline.selected_id = "1800"
        before = outline.to_dict()
        self.assertTrue(outline.toggle_root_level("1800"))
        self.assertEqual(outline.roots, ["0", "1800"])
        outline = Outline.from_dict(outline.to_dict())
        self.assertTrue(outline.toggle_root_level("1800"))
        self.assertEqual(outline.to_dict(), before)


if __name__ == "__main__":
    unittest.main()
