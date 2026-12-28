"""One-level outdent and a separate shortcut for promotion to the root."""
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Node, Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow


def branched_outline(focus=None):
    outline = Outline()
    outline.nodes = {
        "before": Node("before", "前の枝"),
        "root": Node("root", "元の最上位", children=["left", "parent", "right"]),
        "after": Node("after", "後の枝"),
        "left": Node("left", "左", parent="root"),
        "parent": Node("parent", "親", parent="root", children=["pre", "target", "post"]),
        "right": Node("right", "右", parent="root"),
        "pre": Node("pre", "前", parent="parent"),
        "target": Node("target", "移す本文", "保持するノート", "parent", ["child"], True, True),
        "post": Node("post", "後", parent="parent"),
        "child": Node("child", "子", "子のノート", "target", ["grandchild"]),
        "grandchild": Node("grandchild", "孫", parent="child"),
    }
    outline.roots = ["before", "root", "after"]
    outline.selected_id = "target"
    outline.focus_id = focus
    return outline


class PromoteRootModelTests(unittest.TestCase):
    def test_promotes_entire_branch_after_its_root_and_roundtrips(self):
        outline = branched_outline()
        before = outline.to_dict()
        expected = copy.deepcopy(before)
        expected["roots"] = ["before", "root", "target", "after"]
        expected["nodes"]["parent"]["children"] = ["pre", "post"]
        expected["nodes"]["target"]["parent"] = None

        self.assertTrue(outline.promote_to_root("target"))

        self.assertEqual(outline.to_dict(), expected)
        self.assertEqual(Outline.from_dict(outline.to_dict()).to_dict(), expected)
        self.assertIn(("target", 0), outline.visible_rows())
        self.assertNotIn(("child", 1), outline.visible_rows())

    def test_single_undo_restores_zoom_and_root_noop_preserves_history(self):
        for focus in ("parent", "target"):
            with self.subTest(focus=focus):
                outline = branched_outline(focus)
                before = outline.to_dict()
                self.assertTrue(outline.promote_to_root("target"))
                after = outline.to_dict()
                self.assertIsNone(outline.focus_id)
                self.assertTrue(outline.undo())
                self.assertEqual(outline.to_dict(), before)
                self.assertFalse(outline.undo())
                self.assertTrue(outline.redo())
                self.assertEqual(outline.to_dict(), after)
                self.assertFalse(outline.promote_to_root("target"))
                self.assertEqual(outline.to_dict(), after)
                self.assertTrue(outline.undo())
                self.assertEqual(outline.to_dict(), before)
                # A no-op on a different, already-root item must not erase redo.
                self.assertFalse(outline.promote_to_root("root"))
                self.assertEqual(outline.to_dict(), before)
                self.assertTrue(outline.redo())
                self.assertEqual(outline.to_dict(), after)

    def test_deep_promotion_is_iterative_and_one_undo(self):
        outline = Outline()
        count = 1802
        outline.nodes = {
            str(i): Node(str(i), "階層" + str(i), parent=str(i - 1) if i else None,
                         children=[str(i + 1)] if i + 1 < count else [])
            for i in range(count)
        }
        outline.roots = ["0"]
        outline.selected_id = "1800"
        before = outline.to_dict()

        self.assertTrue(outline.promote_to_root("1800"))

        self.assertEqual(outline.roots, ["0", "1800"])
        self.assertEqual(outline.nodes["1799"].children, [])
        self.assertEqual(outline.nodes["1800"].children, ["1801"])
        self.assertEqual(outline.nodes["1801"].parent, "1800")
        self.assertEqual(outline.visible_rows()[-2:], [("1800", 0), ("1801", 1)])
        Outline.from_dict(outline.to_dict())
        self.assertTrue(outline.undo())
        self.assertEqual(outline.to_dict(), before)
        self.assertFalse(outline.undo())


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for hierarchy shortcut tests")
class PromoteRootGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.window = None

    def close_window(self):
        if self.window is not None:
            self.window.timer.stop()
            self.window.dirty = False
            self.window.close()
            self.window.deleteLater()
            self.app.processEvents()
            self.window = None

    def tearDown(self):
        self.close_window()
        self.temp.cleanup()

    def open_outline(self, mode, outline):
        self.close_window()
        outline.appearance = {"font_size": 22, "writing_mode": mode}
        store = AtomicStore(Path(self.temp.name) / (mode + ".json"))
        self.window = MainWindow(outline, store)
        self.window.show()
        self.app.processEvents()
        self.window.view.begin_edit(outline.selected_id)
        self.app.processEvents()

    def key_at_focus(self, key, modifiers=None):
        target = self.app.focusWidget()
        self.assertIs(target, self.window.view.title_edit)
        QTest.keyClick(target, key, Qt.NoModifier if modifiers is None else modifiers)
        self.app.processEvents()

    def promote_at_focus(self, platform="darwin"):
        modifiers = Qt.AltModifier | (Qt.ControlModifier if platform == "darwin" else Qt.ShiftModifier)
        with patch("pomera.app.sys.platform", platform):
            self.key_at_focus(Qt.Key_Left, modifiers)

    def test_tab_enter_chain_promotes_to_root_in_one_keypress(self):
        for mode in ("horizontal", "vertical"):
            for platform in ("darwin", "linux"):
                with self.subTest(mode=mode, platform=platform):
                    outline = Outline()
                    root = outline.roots[0]
                    outline.set_text(root, "親")
                    self.open_outline(mode, outline)
                    QTest.keyPress(self.app.focusWidget(), Qt.Key_Tab)
                    self.key_at_focus(Qt.Key_Return)
                    QTest.keyRelease(self.app.focusWidget(), Qt.Key_Tab)
                    child = self.window.view.edit_id
                    QTest.keyPress(self.app.focusWidget(), Qt.Key_Tab)
                    self.key_at_focus(Qt.Key_Return)
                    QTest.keyRelease(self.app.focusWidget(), Qt.Key_Tab)
                    grandchild = self.window.view.edit_id
                    self.assertEqual(outline.nodes[grandchild].parent, child)
                    before = outline.to_dict()

                    self.promote_at_focus(platform)

                    self.assertEqual(outline.roots, [root, grandchild])
                    self.assertEqual(outline.nodes[root].children, [child])
                    self.assertEqual(outline.nodes[child].children, [])
                    self.assertIsNone(outline.nodes[grandchild].parent)
                    self.assertEqual(self.window.view.edit_id, grandchild)
                    self.assertIn((grandchild, 0), self.window.view.rows)
                    self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
                    promoted = outline.to_dict()
                    self.window.dirty = False
                    self.promote_at_focus(platform)
                    self.assertEqual(outline.to_dict(), promoted)
                    self.assertFalse(self.window.dirty)
                    self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                    self.assertEqual(outline.to_dict(), before)
                    self.assertEqual(self.window.view.edit_id, grandchild)

    def test_zoomed_branch_stays_selected_at_document_root_and_undo_returns(self):
        for mode in ("horizontal", "vertical"):
            for focus in ("parent", "target"):
                with self.subTest(mode=mode, focus=focus):
                    outline = branched_outline(focus)
                    self.open_outline(mode, outline)
                    before = outline.to_dict()

                    self.promote_at_focus()

                    self.assertIsNone(outline.focus_id)
                    self.assertEqual(outline.roots, ["before", "root", "target", "after"])
                    self.assertEqual(self.window.view.edit_id, "target")
                    self.assertIn(("target", 0), self.window.view.rows)
                    self.assertNotIn("child", self.window.view.row_lookup)
                    self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
                    for node_id in ("child", "grandchild"):
                        self.assertEqual(outline.to_dict()["nodes"][node_id], before["nodes"][node_id])
                    after = outline.to_dict()
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                    self.assertEqual(outline.to_dict(), before)
                    self.assertEqual(self.window.view.edit_id, "target")
                    self.key_at_focus(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
                    self.assertEqual(outline.to_dict(), after)
                    self.assertEqual(self.window.view.edit_id, "target")

    def test_shift_tab_outdents_exactly_one_level_and_respects_zoom_boundary(self):
        for mode in ("horizontal", "vertical"):
            for key in (Qt.Key_Tab, Qt.Key_Backtab):
                for focus in (None, "root", "parent", "target"):
                    with self.subTest(mode=mode, key=key, focus=focus):
                        outline = branched_outline(focus)
                        self.open_outline(mode, outline)
                        before = outline.to_dict()
                        self.window.dirty = False

                        self.key_at_focus(key, Qt.ShiftModifier)

                        if focus in ("parent", "target"):
                            self.assertEqual(outline.to_dict(), before)
                            self.assertFalse(self.window.dirty)
                            self.assertFalse(outline.undo())
                        else:
                            expected = copy.deepcopy(before)
                            expected["nodes"]["parent"]["children"] = ["pre", "post"]
                            expected["nodes"]["root"]["children"] = ["left", "parent", "target", "right"]
                            expected["nodes"]["target"]["parent"] = "root"
                            self.assertEqual(outline.to_dict(), expected)
                            self.assertEqual(self.window.view.edit_id, "target")
                            self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                            self.assertEqual(outline.to_dict(), before)
                        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

    def test_command_shift_left_keeps_text_selection_without_promoting(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline = branched_outline()
                self.open_outline(mode, outline)
                before = outline.to_dict()

                with patch("pomera.app.sys.platform", "darwin"):
                    self.key_at_focus(Qt.Key_Left, Qt.ControlModifier | Qt.ShiftModifier)

                self.assertEqual(outline.to_dict(), before)
                self.assertTrue(self.window.view.title_edit.hasSelectedText())

    def test_extra_modifiers_do_not_trigger_root_promotion(self):
        for mode in ("horizontal", "vertical"):
            for platform in ("darwin", "linux"):
                with self.subTest(mode=mode, platform=platform):
                    outline = branched_outline()
                    self.open_outline(mode, outline)
                    before = outline.to_dict()

                    with patch("pomera.app.sys.platform", platform):
                        self.key_at_focus(Qt.Key_Left, Qt.ControlModifier | Qt.AltModifier | Qt.ShiftModifier)

                    self.assertEqual(outline.to_dict(), before)


if __name__ == "__main__":
    unittest.main()
