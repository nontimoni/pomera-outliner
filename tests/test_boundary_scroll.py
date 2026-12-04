"""Arrow boundary panning keeps manuscripts unchanged and IME keys intact."""
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import Qt
    from PyQt5.QtGui import QInputMethodEvent, QTextCursor
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    from pomera.app import MainWindow, utf16_position
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required")
class BoundaryScrollTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.roots[0]
        self.outline.appearance = {"font_size": 16, "writing_mode": "vertical"}
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.window = MainWindow(self.outline, self.store)
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.window.timer.stop()

    def tearDown(self):
        view = self.window.view
        if view.composing:
            self.app.sendEvent(view.title_edit, QInputMethodEvent())
            self.app.sendEvent(view.note_edit, QInputMethodEvent())
        self.window.timer.stop()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    @property
    def view(self):
        return self.window.view

    def key(self, key, modifiers=Qt.NoModifier, count=1):
        editor = self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit
        for _ in range(count):
            QTest.keyClick(editor, key, modifiers)
            self.app.processEvents()

    def text(self, value):
        self.view.title_edit.insert(value)
        self.window.timer.stop()
        self.app.processEvents()

    def assert_vertical_caret_visible(self, editor):
        caret = editor.caret_rect().translated(editor.pos())
        self.assertTrue(self.view.viewport().rect().contains(caret), repr(caret))

    def test_empty_vertical_arrows_do_not_scroll_or_add_items(self):
        view = self.view
        bar = view.verticalScrollBar()
        before = self.outline.to_dict()
        start = bar.value()
        self.key(Qt.Key_Down, count=3)
        self.assertEqual(bar.value(), start)
        middle = bar.value()
        self.key(Qt.Key_Up, count=6)
        self.assertEqual(bar.value(), start)
        self.assertEqual((bar.minimum(), bar.maximum()), (0, 0))
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(view.title_edit.cursorPosition(), 0)
        self.assertEqual(view.edit_id, self.first)
        self.assertFalse(view.verticalScrollBar().isVisible())

    def test_vertical_end_stops_at_overflow_without_caret_snapback(self):
        self.text("縦書き" * 100)
        editor, bar = self.view.title_edit, self.view.verticalScrollBar()
        before = self.outline.to_dict()
        previous = bar.value()
        for _ in range(4):
            self.key(Qt.Key_Down)
            self.assertGreaterEqual(bar.value(), previous)
            previous = bar.value()
        self.assertEqual(bar.value(), 0)
        # Local caret following may leave the layout's bottom padding hidden;
        # explicit whole-view scrolling includes just that remaining overflow.
        self.assertLessEqual(bar.maximum(), editor._layout().padding)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertLessEqual(self.view.item_scroll(), self.view.item_scroll_maximum())
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(editor.cursorPosition(), 300)
        editor.insert("続")
        self.app.processEvents()
        self.assert_vertical_caret_visible(editor)

    def test_vertical_start_cannot_scroll_before_text(self):
        self.text("最初の文章")
        editor, bar = self.view.title_edit, self.view.verticalScrollBar()
        editor.setCursorPosition(0)
        previous = bar.value()
        self.key(Qt.Key_Up, count=5)
        self.assertEqual(bar.value(), 0)
        self.assertEqual(editor.cursorPosition(), 0)
        editor.insert("追記")
        self.app.processEvents()
        self.assert_vertical_caret_visible(editor)

    def test_vertical_middle_arrows_move_graphemes_and_cross_manual_newline(self):
        text = "前😀\n後"
        self.text(text)
        editor = self.view.title_edit
        editor.setCursorPosition(1)
        self.key(Qt.Key_Down)
        self.assertEqual(editor.cursorPosition(), 3)
        self.key(Qt.Key_Down)
        self.assertEqual(editor.cursorPosition(), 4)
        self.key(Qt.Key_Up)
        self.assertEqual(editor.cursorPosition(), 3)
        self.assertEqual(self.outline.nodes[self.first].text, text)

    def test_vertical_note_scrolls_only_when_text_overflows(self):
        self.view.begin_edit(self.first, "note")
        editor, bar = self.view.note_edit, self.view.verticalScrollBar()
        initial = bar.value()
        self.key(Qt.Key_Down, count=2)
        self.assertEqual(bar.value(), initial)
        self.assertEqual(bar.maximum(), 0)
        note = "補足😀" * 100
        editor.insert(note)
        end = utf16_position(editor.text(), len(editor.text()))
        initial = bar.value()
        self.key(Qt.Key_Down, count=2)
        self.assertEqual(editor.cursorPosition(), end)
        self.assertGreaterEqual(bar.value(), initial)
        self.assertEqual(bar.value(), 0)
        self.assertLessEqual(bar.maximum(), editor._layout().padding)
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertEqual(self.outline.nodes[self.first].note, note)

    def test_vertical_shift_and_selection_remain_text_operations(self):
        self.text("あいう")
        editor, bar = self.view.title_edit, self.view.verticalScrollBar()
        end_value = bar.value()
        self.key(Qt.Key_Down, Qt.ShiftModifier, count=2)
        self.assertEqual(bar.value(), end_value)
        self.key(Qt.Key_Up, Qt.ShiftModifier)
        self.assertEqual(editor.selectedText(), "う")
        self.key(Qt.Key_Down)
        self.assertFalse(editor.hasSelectedText())
        self.assertEqual(editor.cursorPosition(), 3)
        self.assertEqual(bar.value(), end_value)

    def test_vertical_ime_arrows_do_not_pan_or_change_text(self):
        editor = self.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("みかくてい", []))
        self.assertTrue(self.view.composing)
        value = self.view.verticalScrollBar().value()
        self.key(Qt.Key_Down, count=3)
        self.key(Qt.Key_Up, count=3)
        self.assertEqual(self.view.verticalScrollBar().value(), value)
        self.assertEqual(self.outline.nodes[self.first].text, "")

    def test_horizontal_empty_item_does_not_pan_and_up_down_select_items(self):
        second = self.outline.add_after(self.first, "次の項目")
        self.window.set_writing_mode("horizontal")
        self.view.rebuild(self.first)
        bar = self.view.horizontalScrollBar()
        before = self.outline.to_dict()
        initial = bar.value()
        self.key(Qt.Key_Right, count=2)
        self.assertEqual(bar.value(), initial)
        self.key(Qt.Key_Left, count=4)
        self.assertEqual(bar.value(), initial)
        self.assertEqual((bar.minimum(), bar.maximum()), (0, 0))
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.outline.to_dict(), before)
        self.assertIn(second, self.outline.nodes)
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, second)
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.edit_id, self.first)

    def test_horizontal_nonempty_rows_keep_navigation_and_arrow_caret_movement(self):
        self.outline.set_text(self.first, "第一行")
        second = self.outline.add_after(self.first, "第二行")
        self.window.set_writing_mode("horizontal")
        self.view.rebuild(self.first, cursor=1)
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, second)
        self.assertEqual(self.view.title_edit.cursorPosition(), 1)
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.edit_id, self.first)
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.title_edit.cursorPosition(), 2)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.title_edit.cursorPosition(), 1)

    def test_horizontal_text_edges_stop_at_document_bounds(self):
        self.window.set_writing_mode("horizontal")
        self.text("横書き" * 100)
        editor, bar = self.view.title_edit, self.view.horizontalScrollBar()
        before = self.outline.to_dict()
        initial = bar.value()
        self.key(Qt.Key_Right, count=5)
        self.assertGreaterEqual(bar.value(), initial)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertEqual(editor.cursorPosition(), 300)
        self.assertEqual(self.outline.to_dict(), before)
        editor.setCursorPosition(0)
        initial = bar.value()
        self.key(Qt.Key_Left, count=5)
        self.assertEqual(bar.value(), 0)
        self.assertEqual(editor.cursorPosition(), 0)
        self.view.title_edit.insert("追")
        self.app.processEvents()
        self.assertTrue(self.view.viewport().rect().intersects(self.view.title_edit.geometry()))

    def test_horizontal_note_text_edges_pan_and_line_navigation_is_unchanged(self):
        self.window.set_writing_mode("horizontal")
        self.view.begin_edit(self.first, "note")
        editor = self.view.note_edit
        editor.insertPlainText("第一行\n第二行\n第三行")
        cursor = editor.textCursor()
        cursor.setPosition(5)
        editor.setTextCursor(cursor)
        self.key(Qt.Key_Down)
        self.assertEqual(editor.textCursor().blockNumber(), 2)
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        editor.setTextCursor(cursor)
        before = self.outline.to_dict()
        bar = self.view.horizontalScrollBar()
        initial = bar.value()
        self.key(Qt.Key_Right, count=3)
        self.assertEqual(bar.value(), initial)
        self.assertEqual(bar.maximum(), 0)
        self.assertEqual(self.outline.to_dict(), before)
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.Start)
        editor.setTextCursor(cursor)
        initial = bar.value()
        self.key(Qt.Key_Left, count=3)
        self.assertEqual(bar.value(), 0)

    def test_horizontal_shift_selection_and_ime_are_not_panning_keys(self):
        self.window.set_writing_mode("horizontal")
        self.text("文章")
        editor, bar = self.view.title_edit, self.view.horizontalScrollBar()
        initial = bar.value()
        self.key(Qt.Key_Right, Qt.ShiftModifier)
        self.assertEqual(bar.value(), initial)
        editor.setSelection(0, 2)
        self.key(Qt.Key_Right)
        self.assertFalse(editor.hasSelectedText())
        self.assertEqual(bar.value(), initial)
        self.app.sendEvent(editor, QInputMethodEvent("みかくてい", []))
        self.assertTrue(self.view.composing)
        initial = bar.value()
        self.key(Qt.Key_Right, count=3)
        self.assertEqual(bar.value(), initial)

    def test_empty_document_has_no_scroll_margin_after_resize(self):
        before = self.outline.to_dict()
        bar = self.view.verticalScrollBar()
        self.key(Qt.Key_Down, count=80)
        maximum = bar.maximum()
        self.assertEqual(bar.value(), maximum)
        self.key(Qt.Key_Down, count=20)
        self.assertEqual(bar.maximum(), maximum)
        self.assertEqual(maximum, 0)
        self.key(Qt.Key_Up, count=160)
        self.assertEqual(bar.value(), bar.minimum())
        self.window.resize(720, 360)
        self.app.processEvents()
        self.assertEqual(self.outline.to_dict(), before)
        self.assertEqual(len(self.outline.nodes), 1)
        self.assertEqual((bar.minimum(), bar.maximum()), (0, 0))

    def test_shortening_long_text_clamps_scroll_in_both_writing_modes(self):
        for mode in ("vertical", "horizontal"):
            with self.subTest(mode=mode):
                self.window.set_writing_mode(mode)
                self.view.title_edit.selectAll()
                self.text("文章" * 200)
                bar = self.view.verticalScrollBar() if mode == "vertical" else self.view.horizontalScrollBar()
                self.assertGreater(self.view.item_scroll_maximum(), 0)
                bar.setValue(bar.maximum())
                self.view.title_edit.selectAll()
                self.text("短文")
                self.assertEqual((bar.minimum(), bar.maximum(), bar.value()), (0, 0, 0))
                self.assertEqual(self.outline.nodes[self.first].text, "短文")
                self.assertEqual((self.view.item_scroll(), self.view.item_scroll_maximum()), (0, 0))

    def test_large_font_empty_field_does_not_create_fake_vertical_overflow(self):
        self.window.set_font_size(72)
        self.app.processEvents()
        bar = self.view.verticalScrollBar()
        self.assertEqual((bar.minimum(), bar.maximum()), (0, 0))

    def test_note_overflow_disappears_when_note_is_deleted(self):
        self.view.begin_edit(self.first, "note")
        editor = self.view.note_edit
        editor.insert("長い補足" * 100)
        self.app.processEvents()
        bar = self.view.verticalScrollBar()
        self.assertGreater(self.view.item_scroll(), 0)
        self.assertEqual(bar.value(), 0)
        editor.selectAll()
        editor.insert("")
        self.app.processEvents()
        self.assertEqual((bar.maximum(), bar.value()), (0, 0))

    def test_ime_preedit_extent_shrinks_back_on_cancel(self):
        editor = self.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("変換" * 100, []))
        self.assertGreater(self.view.item_scroll_maximum(), 0)
        self.app.sendEvent(editor, QInputMethodEvent())
        self.app.processEvents()
        self.assertEqual(self.outline.nodes[self.first].text, "")
        self.assertEqual((self.view.item_scroll_maximum(), self.view.item_scroll()), (0, 0))
        self.assertEqual((self.view.verticalScrollBar().maximum(), self.view.verticalScrollBar().value()), (0, 0))


if __name__ == "__main__":
    unittest.main()
