"""Adding outline items from empty space must retain collapsed branches."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QPoint, Qt
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for blank-space editing tests")
class BlankSpaceEditingTests(unittest.TestCase):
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

    def open_outline(self, mode, zoom=False):
        self.close_window()
        outline = Outline()
        first = outline.roots[0]
        outline.set_text(first, "既存の親の本文")
        outline.set_note(first, "保持するノート")
        child = outline.add_after(first, "折りたたんだ子")
        outline.indent(child)
        grandchild = outline.add_after(child, "隠れた孫")
        outline.indent(grandchild)
        last = outline.add_after(first, "最後の親")
        last_child = outline.add_after(last, "最後の親の子")
        outline.indent(last_child)
        for node_id in (first, child, last):
            outline.set_collapsed(node_id, True)
        outline.selected_id = last
        if zoom:
            outline.zoom(first)
            outline.selected_id = child
        outline.appearance = {"font_size": 22, "writing_mode": mode}
        store = AtomicStore(Path(self.temp.name) / (mode + ".json"))
        self.window = MainWindow(outline, store)
        self.window.show()
        self.app.processEvents()
        return outline, first, child, grandchild, last

    def blank_point(self):
        view = self.window.view
        if self.window.writing_mode == "vertical":
            row = len(view.rows) - 1
            title, note = view.field_rects(row)
            node = self.window.outline.nodes[view.rows[row][0]]
            left = note.left() if node.note else title.left()
            point = QPoint(left - 30, view.viewport().height() // 2)
        else:
            point = QPoint(80, view.offsets[-1] - view.verticalScrollBar().value() + 30)
        self.assertTrue(view.viewport().rect().contains(point), point)
        return point

    def click_blank(self, button=None):
        QTest.mouseClick(self.window.view.viewport(), button or Qt.LeftButton, pos=self.blank_point())
        self.app.processEvents()

    def key_at_focus(self, key, modifiers=None):
        target = self.app.focusWidget()
        self.assertIsNotNone(target)
        QTest.keyClick(target, key, Qt.NoModifier if modifiers is None else modifiers)
        self.app.processEvents()

    @staticmethod
    def manuscript_nodes(outline):
        return outline.to_dict()["nodes"]

    def test_click_after_collapsed_list_adds_root_and_accepts_typing_then_enter(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, child, grandchild, last = self.open_outline(mode)
                original_nodes = self.manuscript_nodes(outline)
                original_roots = list(outline.roots)
                self.assertEqual(len(self.window.view.rows), 2)
                self.click_blank()
                added = self.window.view.edit_id
                self.assertEqual(outline.roots, original_roots + [added])
                self.assertIsNone(outline.nodes[added].parent)
                self.assertIn(added, self.window.view.row_lookup)
                self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
                self.assertEqual({key: value for key, value in self.manuscript_nodes(outline).items()
                                  if key in original_nodes}, original_nodes)
                self.assertNotIn(child, self.window.view.row_lookup)
                self.assertNotIn(grandchild, self.window.view.row_lookup)
                QTest.keyClicks(self.app.focusWidget(), "fresh")
                self.app.processEvents()
                self.assertEqual(outline.nodes[added].text, "fresh")
                self.key_at_focus(Qt.Key_Return)
                next_id = self.window.view.edit_id
                self.assertNotEqual(next_id, added)
                self.assertEqual(outline.roots, original_roots + [added])
                self.assertEqual(outline.nodes[added].children, [next_id])
                self.assertEqual(outline.nodes[next_id].parent, added)
                self.assertEqual(outline.nodes[next_id].text, "")

    def test_undo_blank_creation_preserves_original_hidden_branches(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, *_ = self.open_outline(mode)
                original_nodes = self.manuscript_nodes(outline)
                original_roots = list(outline.roots)
                self.click_blank()
                self.key_at_focus(Qt.Key_Z, Qt.ControlModifier)
                self.assertEqual(self.manuscript_nodes(outline), original_nodes)
                self.assertEqual(outline.roots, original_roots)
                self.assertEqual(len(self.window.view.rows), 2)

    def test_repeated_blank_clicks_reuse_empty_trailing_item(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, *_ = self.open_outline(mode)
                self.click_blank()
                added = self.window.view.edit_id
                before = self.manuscript_nodes(outline)
                self.click_blank()
                self.click_blank()
                self.assertEqual(self.window.view.edit_id, added)
                self.assertEqual(self.manuscript_nodes(outline), before)
                self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

    def test_zoomed_blank_adds_last_child_in_current_scope(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, child, grandchild, last = self.open_outline(mode, zoom=True)
                original_roots = list(outline.roots)
                original_children = list(outline.nodes[first].children)
                self.click_blank()
                added = self.window.view.edit_id
                self.assertEqual(outline.focus_id, first)
                self.assertEqual(outline.roots, original_roots)
                self.assertEqual(outline.nodes[first].children, original_children + [added])
                self.assertEqual(outline.nodes[added].parent, first)
                self.assertIn(added, self.window.view.row_lookup)
                self.assertNotIn(grandchild, self.window.view.row_lookup)
                self.assertTrue(outline.nodes[child].collapsed)
                self.assertNotIn(last, self.window.view.row_lookup)
                self.assertIs(self.app.focusWidget(), self.window.view.title_edit)

    def test_right_click_blank_does_not_create_item(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, *_ = self.open_outline(mode)
                original_nodes = self.manuscript_nodes(outline)
                original_roots = list(outline.roots)
                self.click_blank(Qt.RightButton)
                self.assertEqual(self.manuscript_nodes(outline), original_nodes)
                self.assertEqual(outline.roots, original_roots)

    def test_margin_click_keeps_enter_routed_to_the_current_editor(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, *_ = self.open_outline(mode)
                view = self.window.view
                original_count = len(outline.nodes)
                view.title_edit.setCursorPosition(2)
                point = QPoint(view.viewport().width() - 2,
                               view.viewport().height() // 2 if mode == "vertical" else 2)
                QTest.mouseClick(view.viewport(), Qt.LeftButton, pos=point)
                self.app.processEvents()
                self.assertEqual(len(outline.nodes), original_count)
                self.assertIs(self.app.focusWidget(), view.title_edit)
                self.assertEqual(view.title_edit.cursorPosition(), 2)
                self.key_at_focus(Qt.Key_Return)
                self.assertEqual(len(outline.nodes), original_count + 1)
                self.assertIn(view.edit_id, view.row_lookup)


if __name__ == "__main__":
    unittest.main()
