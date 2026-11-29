"""Keyboard-only canvas flows: navigation, layout, links, groups and IME."""
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
try:
    from PyQt5.QtCore import Qt, QEvent, QPointF, QRectF
    from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

if QT_AVAILABLE:
    from pomera.app import THEMES
    from pomera.canvas_model import CanvasDocument
    from pomera.canvas_view import CanvasView


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for canvas keyboard tests")
class CanvasKeyboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.document = CanvasDocument()
        self.changes = 0
        self.host = SimpleNamespace(outline=self.document, font_size=18, colors=THEMES["black"],
                                    changed=self.changed, update_status=lambda: None,
                                    update_breadcrumbs=lambda: None, store=None)
        self.view = CanvasView(self.host)
        self.view.resize(1024, 600)
        self.view.show()
        self.view.setFocus()
        self.app.processEvents()

    def tearDown(self):
        if self.view.composing:
            self.app.sendEvent(self.view.editor, QInputMethodEvent())
        self.view.finish_input()
        self.view.close()
        self.view.deleteLater()
        self.app.processEvents()

    def changed(self):
        self.changes += 1

    def key(self, key, modifiers=Qt.NoModifier):
        target = self.app.focusWidget()
        self.assertIsNotNone(target)
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def seed(self):
        first = self.document.create_text("A", 0, 0)
        second = self.document.create_text("B", 300, 0)
        third = self.document.create_text("C", 300, 200)
        self.document.selected_id = None
        self.document._undo.clear()
        self.document._redo.clear()
        self.view.rebuild()
        return first, second, third

    def positions(self):
        return {item["id"]: (item["x"], item["y"]) for item in self.document.visible_items()}

    def test_new_edit_escape_and_ime_keep_navigation_keys_as_text(self):
        self.key(Qt.Key_N)
        self.assertIs(self.app.focusWidget(), self.view.editor)
        self.assertEqual(self.view.editor.toPlainText(), "")
        QTest.keyClicks(self.app.focusWidget(), "n c ")
        self.app.processEvents()
        node_id = self.view._draft["id"]
        self.assertEqual(self.document.nodes[node_id]["title"], "n c ")
        self.key(Qt.Key_Left)
        self.key(Qt.Key_Space)
        self.assertEqual(len(self.document.nodes), 2)
        self.key(Qt.Key_Escape)
        self.assertIs(self.app.focusWidget(), self.view)
        self.assertIsNone(self.view._draft)
        self.assertEqual(self.view.selection, {node_id})
        self.key(Qt.Key_Return)
        self.assertIs(self.app.focusWidget(), self.view.editor)
        self.app.sendEvent(self.view.editor, QInputMethodEvent("へんかん", []))
        self.key(Qt.Key_Return)
        self.key(Qt.Key_Tab)
        self.key(Qt.Key_Escape)
        self.assertEqual(len(self.document.nodes), 2)
        self.assertIsNotNone(self.view._draft)
        commit = QInputMethodEvent()
        commit.setCommitString("変換")
        self.app.sendEvent(self.view.editor, commit)
        self.app.processEvents()
        self.assertIn("変換", self.document.nodes[node_id]["title"])
        self.key(Qt.Key_Escape)
        self.assertIs(self.app.focusWidget(), self.view)
        before = self.view._rects[node_id]
        self.key(Qt.Key_N)
        self.assertGreater(self.view._draft["y"], before.bottom())
        self.assertEqual(self.view.editor.toPlainText(), "")

    def test_spatial_and_tab_navigation_reach_overlaps_and_offscreen_items(self):
        first, second, third = self.seed()
        overlap = self.document.create_text("重なる", 300, 200)
        far = self.document.create_text("遠い", 10000, 200)
        self.document.selected_id = None
        self.view.rebuild()
        before = self.document.to_dict()["nodes"]
        self.key(Qt.Key_Tab)
        self.assertEqual(self.view.selection, {first})
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.selection, {second})
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.selection, {third})
        self.key(Qt.Key_Tab)
        self.assertEqual(self.view.selection, {overlap})
        self.key(Qt.Key_Backtab, Qt.ShiftModifier)
        self.assertEqual(self.view.selection, {third})
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.selection, {far})
        rect = self.view._rects[far]
        shown = QRectF(self.view.viewport_point(rect.topLeft()), self.view.viewport_point(rect.bottomRight()))
        self.assertTrue(QRectF(self.view.viewport().rect()).contains(shown))
        self.assertEqual(self.document.to_dict()["nodes"], before)
        self.assertEqual(self.changes, 0)
        self.assertIs(self.app.focusWidget(), self.view)

    def test_space_marks_then_arrow_movement_is_one_undo_for_key_repeat(self):
        first, second, third = self.seed()
        self.key(Qt.Key_Tab)
        self.key(Qt.Key_Space)
        self.key(Qt.Key_Right)
        self.key(Qt.Key_Space)
        self.assertEqual(self.view.selection, {first, second})
        before = self.positions()
        for repeat in (False, True, True):
            self.app.sendEvent(self.view, QKeyEvent(QEvent.KeyPress, Qt.Key_Down, Qt.ShiftModifier, "", repeat))
        self.assertEqual(self.positions(), before)
        self.app.sendEvent(self.view, QKeyEvent(QEvent.KeyRelease, Qt.Key_Down, Qt.ShiftModifier, "", False))
        self.app.processEvents()
        for node_id in (first, second):
            self.assertEqual(self.positions()[node_id], (before[node_id][0], before[node_id][1] + 60))
        self.assertEqual(self.positions()[third], before[third])
        self.assertEqual(len(self.document._undo), 1)
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(self.positions(), before)
        self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.positions()[first][1], before[first][1] + 60)

    def test_link_target_selection_confirm_and_cancel_are_undoable(self):
        first, second, third = self.seed()
        statuses = []
        self.view.keyboardStatusChanged.connect(statuses.append)
        self.key(Qt.Key_Tab)
        self.key(Qt.Key_C)
        self.assertEqual(self.view._keyboard_link_source, first)
        self.assertIn("接続元", self.view.keyboard_status())
        self.key(Qt.Key_Right)
        self.key(Qt.Key_Escape)
        self.assertIsNone(self.view._keyboard_link_source)
        self.assertEqual(self.view.selection, {first})
        self.assertFalse(self.document.nodes[first]["links"])
        self.assertFalse(self.document._undo)
        self.key(Qt.Key_C)
        self.key(Qt.Key_Right)
        self.assertFalse(self.view.grab().isNull())
        self.key(Qt.Key_Return)
        self.assertIsNone(self.view._draft)
        self.assertEqual(self.document.nodes[first]["links"], [{"to": second, "kind": "line"}])
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertFalse(self.document.nodes[first]["links"])
        self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.document.nodes[first]["links"][0]["to"], second)
        self.assertTrue(any("接続元" in value for value in statuses))
        self.assertEqual(self.view.accessibleDescription(), self.view.keyboard_status())

    def test_keyboard_group_entry_parent_return_and_pan_zoom(self):
        first, second, third = self.seed()
        self.key(Qt.Key_Tab)
        self.key(Qt.Key_Space)
        self.key(Qt.Key_Right)
        self.key(Qt.Key_Space)
        with patch("pomera.canvas_view.QInputDialog.getText", return_value=("まとめ", True)):
            self.key(Qt.Key_G, Qt.ControlModifier)
        group = next(iter(self.view.selection))
        self.assertEqual({member["id"] for member in self.document.nodes[group]["members"]}, {first, second})
        self.key(Qt.Key_Return)
        self.assertEqual(self.document.focus_id, group)
        self.assertEqual(set(self.view._items), {first, second})
        self.key(Qt.Key_Tab)
        self.assertEqual(self.view.selection, {first})
        self.key(Qt.Key_Up, Qt.AltModifier)
        self.assertEqual(self.document.focus_id, "root")
        self.assertEqual(self.view.selection, {group})
        self.assertIs(self.app.focusWidget(), self.view)
        before = self.document.to_dict()["nodes"]
        original_offset = QPointF(self.view.offset)
        self.key(Qt.Key_Right, Qt.ControlModifier)
        self.assertLess(self.view.offset.x(), original_offset.x())
        original_scale = self.view.scale
        self.key(Qt.Key_Plus)
        self.assertGreater(self.view.scale, original_scale)
        self.key(Qt.Key_Minus)
        self.assertAlmostEqual(self.view.scale, original_scale)
        self.assertEqual(self.document.to_dict()["nodes"], before)
        self.key(Qt.Key_F2)
        self.assertIs(self.app.focusWidget(), self.view.editor)
        self.assertEqual(self.view.editor.toPlainText(), "まとめ")
        self.assertTrue(self.view.finish_input())
        self.assertIs(self.app.focusWidget(), self.view)
        with patch("pomera.canvas_view.QInputDialog.getMultiLineText", return_value=("補足の本文", True)):
            self.key(Qt.Key_Return, Qt.ShiftModifier)
        self.assertEqual(self.document.nodes[group]["body"], "補足の本文")

    def test_focus_or_save_finishes_pending_move_without_losing_it(self):
        first, *_ = self.seed()
        self.key(Qt.Key_Tab)
        before = self.positions()[first]
        self.app.sendEvent(self.view, QKeyEvent(QEvent.KeyPress, Qt.Key_Right, Qt.ShiftModifier))
        self.assertTrue(self.view.finish_input())
        self.assertEqual(self.positions()[first], (before[0] + 20, before[1]))
        self.app.sendEvent(self.view, QKeyEvent(QEvent.KeyRelease, Qt.Key_Right, Qt.ShiftModifier))
        self.assertEqual(len(self.document._undo), 1)


if __name__ == "__main__":
    unittest.main()
