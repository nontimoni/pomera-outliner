"""Qt interaction tests; run headlessly with QT_QPA_PLATFORM=offscreen."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QCloseEvent, QInputMethodEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Node, Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow, utf16_position


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for GUI tests")
class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.roots[0]
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.window = MainWindow(self.outline, self.store)
        self.window.show()
        self.app.processEvents()
        self.view = self.window.view

    def tearDown(self):
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def type_text(self, text):
        self.view.title_edit.insert(text)
        self.app.processEvents()

    def key(self, key, modifiers=None, note=False):
        if modifiers is None:
            modifiers = Qt.NoModifier
        QTest.keyClick(self.view.note_edit if note else self.view.title_edit, key, modifiers)
        self.app.processEvents()

    def test_enter_split_utf16_and_undo(self):
        self.type_text("前😀後")
        self.view.title_edit.setCursorPosition(utf16_position("前😀後", 2))
        self.key(Qt.Key_Return)
        sibling = self.view.edit_id
        self.assertEqual(self.outline.roots, [self.first, sibling])
        self.assertEqual(self.outline.nodes[self.first].text, "前😀")
        self.assertEqual(self.outline.nodes[self.first].children, [])
        self.assertIsNone(self.outline.nodes[sibling].parent)
        self.assertEqual(self.outline.nodes[sibling].text, "後")
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(len(self.outline.nodes), 1)
        self.assertEqual(self.outline.nodes[self.first].text, "前😀後")
        self.key(Qt.Key_Z, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(len(self.outline.nodes), 2)
        self.assertIsNone(self.outline.nodes[sibling].parent)
        self.assertEqual(self.view.edit_id, sibling)

    def test_tab_indent_and_shift_tab_restore(self):
        self.type_text("parent")
        second = self.outline.add_after(self.first)
        self.view.rebuild(second)
        self.type_text("child")
        self.key(Qt.Key_Tab)
        self.assertEqual(self.outline.nodes[second].parent, self.first)
        self.assertIn(second, self.view.row_lookup)
        self.key(Qt.Key_Backtab, Qt.ShiftModifier)
        self.assertIsNone(self.outline.nodes[second].parent)
        self.assertEqual(self.outline.roots, [self.first, second])

    def test_move_keeps_descendants(self):
        second = self.outline.add_after(self.first, "second")
        child = self.outline.add_after(second, "child")
        self.outline.indent(child)
        self.view.rebuild(second)
        modifiers = (Qt.ControlModifier if sys.platform == "darwin" else Qt.AltModifier) | Qt.ShiftModifier
        self.key(Qt.Key_Up, modifiers)
        self.assertEqual(self.outline.roots, [second, self.first])
        self.assertEqual(self.outline.nodes[child].parent, second)
        self.assertEqual(self.view.edit_id, second)

    def test_note_edit_escape_and_undo(self):
        self.type_text("本文")
        self.window.note_action.trigger()
        self.assertEqual(self.view.edit_field, "note")
        self.view.note_edit.insertPlainText("補足\n二行目")
        self.app.processEvents()
        self.assertEqual(self.outline.nodes[self.first].note, "補足\n二行目")
        self.key(Qt.Key_Escape, note=True)
        self.assertEqual(self.view.edit_field, "text")
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertEqual(self.outline.nodes[self.first].note, "")

    def test_horizontal_scroll_and_long_text(self):
        self.type_text("長い文章" * 1000)
        self.assertGreater(self.view.item_scroll_maximum(), 1000)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertEqual(self.view.horizontalScrollBar().maximum(), 0)
        self.assertEqual(len(self.outline.nodes[self.first].text), 4000)
        self.assertTrue(self.window.save())
        self.assertEqual(self.store.load().nodes[self.first].text, "長い文章" * 1000)

    def test_deep_navigation_and_zoom(self):
        parent = self.first
        for number in range(1, 1601):
            node_id = "deep" + str(number)
            self.outline.nodes[node_id] = Node(node_id, "階層 " + str(number), parent=parent)
            self.outline.nodes[parent].children.append(node_id)
            parent = node_id
        self.view.rebuild(parent)
        self.assertEqual(self.view.rows[-1], (parent, 1600))
        self.assertEqual(self.view.horizontalScrollBar().maximum(), 0)
        self.assertEqual(self.view.title_edit.x(), 48 + self.view.display_depth(1600) * self.view.indent)
        self.assertGreater(self.view.title_edit.width(), 200)
        self.assertGreater(self.view.verticalScrollBar().maximum(), 40000)
        self.window.zoom(parent)
        self.assertEqual(self.view.rows, [(parent, 0)])
        self.assertEqual(self.view.edit_id, parent)
        self.key(Qt.Key_Return)
        sibling = self.view.edit_id
        self.assertEqual(self.outline.nodes[sibling].parent, self.outline.nodes[parent].parent)
        self.assertEqual(self.view.rows, [(self.outline.nodes[parent].parent, 0), (parent, 1), (sibling, 1)])
        self.window.zoom_parent()
        self.assertIn(self.view.edit_id, self.view.row_lookup)

    def test_ime_preedit_does_not_add_item(self):
        QApplication.sendEvent(self.view.title_edit, QInputMethodEvent("にほん", []))
        self.assertTrue(self.view.composing)
        self.key(Qt.Key_Return)
        self.assertEqual(len(self.outline.nodes), 1)
        committed = QInputMethodEvent()
        committed.setCommitString("日本")
        QApplication.sendEvent(self.view.title_edit, committed)
        self.app.processEvents()
        self.assertFalse(self.view.composing)
        self.assertEqual(self.outline.nodes[self.first].text, "日本")
        self.key(Qt.Key_Return)
        self.assertEqual(len(self.outline.nodes), 2)

    def test_autosave_defers_while_ime_composes(self):
        self.type_text("確定済み")
        QApplication.sendEvent(self.view.title_edit, QInputMethodEvent("へんかん", []))
        self.assertTrue(self.view.composing)
        with patch.object(self.store, "save", wraps=self.store.save) as save:
            self.assertFalse(self.window.save())
            save.assert_not_called()
        self.assertTrue(self.window.dirty)
        self.assertTrue(self.view.composing)
        self.assertTrue(self.window.timer.isActive())
        committed = QInputMethodEvent()
        committed.setCommitString("変換")
        QApplication.sendEvent(self.view.title_edit, committed)
        self.assertTrue(self.window.save())
        self.assertEqual(self.store.load().nodes[self.first].text, "確定済み変換")

    def test_collapse_expand_delete_and_undo_preserve_hidden_branch(self):
        child = self.outline.add_after(self.first, "非表示になる子")
        self.outline.indent(child)
        self.view.rebuild(self.first)
        self.key(Qt.Key_F6)
        self.assertNotIn(child, self.view.row_lookup)
        self.assertIn(child, self.outline.nodes)
        self.key(Qt.Key_Backspace, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertNotIn(self.first, self.outline.nodes)
        self.assertNotIn(child, self.outline.nodes)
        self.key(Qt.Key_Z, Qt.ControlModifier)
        self.assertIn(child, self.outline.nodes)
        self.assertNotIn(child, self.view.row_lookup)
        self.key(Qt.Key_F6)
        self.assertIn(child, self.view.row_lookup)

    def test_save_failure_keeps_dirty_and_refuses_close(self):
        self.type_text("失いたくない文章")
        with patch.object(self.store, "save", side_effect=OSError("disk full")), patch("pomera.app.QMessageBox.critical"):
            self.assertFalse(self.window.save())
            self.assertTrue(self.window.dirty)
            self.assertIsNotNone(self.window.last_error)
            event = QCloseEvent()
            self.window.closeEvent(event)
            self.assertFalse(event.isAccepted())
            self.assertEqual(self.outline.nodes[self.first].text, "失いたくない文章")
        self.assertTrue(self.window.save())
        self.assertFalse(self.window.dirty)
        self.assertIsNone(self.window.last_error)


if __name__ == "__main__":
    unittest.main()
