"""Directional column/item navigation through real Qt key events."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.vertical import utf16_length


class CursorNavigationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.roots[0]
        self.outline.nodes[self.first].text = "あいうえお\nかきくけこ\nさしすせそ"
        self.second = self.outline.add_after(self.first, "たちつてと\nなにぬねの\nはひふへほ")
        self.outline.appearance = {"writing_mode": "vertical", "font_size": 16}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.view = self.window.view
        self.view.begin_edit(self.second, cursor=0)

    def tearDown(self):
        self.app.sendEvent(self.view.title_edit, QInputMethodEvent())
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def key(self, key, modifiers=Qt.NoModifier):
        QTest.keyClick(self.view.title_edit, key, modifiers)
        self.app.processEvents()
        self.assertTrue(self.view.title_edit.rect().contains(self.view.title_edit.caret_rect()))

    def location(self):
        editor = self.view.title_edit
        return editor._layout().position_location(editor.cursorPosition())

    def test_right_enters_previous_items_last_column_and_left_returns(self):
        before = self.outline.to_dict()["nodes"]
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.location()[0], 2)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.location()[0], 0)
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_item_entry_uses_adjacent_column_even_after_visiting_another_column(self):
        self.view.begin_edit(self.second, cursor=14)
        self.view.begin_edit(self.first, cursor=14)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.location()[0], 0)
        self.assertEqual(self.view.title_edit.cursorPosition(), 2)
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.location()[0], 2)
        self.assertEqual(self.view.title_edit.cursorPosition(), 14)

    def test_long_short_long_columns_keep_preferred_height_in_both_directions(self):
        self.outline.nodes[self.first].text = "あいうえおかきくけこ\n短\nさしすせそたちつてと"
        self.view.rebuild(self.first, cursor=8)
        for key, position in ((Qt.Key_Left, 12), (Qt.Key_Left, 21),
                              (Qt.Key_Right, 12), (Qt.Key_Right, 8)):
            self.key(key)
            self.assertEqual(self.view.title_edit.cursorPosition(), position)

    def test_up_down_reset_preferred_height_after_a_short_column(self):
        self.outline.nodes[self.first].text = "あいうえおかきくけこ\n短\nさしすせそたちつてと"
        self.view.rebuild(self.first, cursor=8)
        self.key(Qt.Key_Left)
        self.key(Qt.Key_Up)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.title_edit.cursorPosition(), 13)
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.title_edit.cursorPosition(), 14)
        self.key(Qt.Key_Right)
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.title_edit.cursorPosition(), 1)

    def test_unmodified_arrows_only_collapse_selection_before_moving(self):
        for key, expected in ((Qt.Key_Left, 4), (Qt.Key_Right, 1),
                              (Qt.Key_Down, 4), (Qt.Key_Up, 1)):
            for start, length in ((1, 3), (4, -3)):
                with self.subTest(key=key, reversed=length < 0):
                    self.view.begin_edit(self.first, cursor=0)
                    self.view.title_edit.setSelection(start, length)
                    self.key(key)
                    self.assertEqual(self.view.edit_id, self.first)
                    self.assertEqual(self.view.title_edit.cursorPosition(), expected)
                    self.assertFalse(self.view.title_edit.hasSelectedText())

    def test_composition_keeps_all_arrows_inside_the_ime(self):
        editor = self.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        before = (self.view.edit_id, editor.cursorPosition(), self.outline.to_dict())
        for key in (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right):
            self.key(key)
            self.assertEqual((self.view.edit_id, editor.cursorPosition(), self.outline.to_dict()), before)
            self.assertEqual(editor.preedit, "へんかん")

    def test_wrapped_item_entry_is_reversible_and_keeps_caret_visible(self):
        self.outline.nodes[self.first].text = "あ" * 80
        self.outline.nodes[self.second].text = "い" * 80
        self.view.rebuild(self.second, cursor=0)
        self.window.set_wrap_lines(True)
        self.view.begin_edit(self.second, cursor=0)
        self.key(Qt.Key_Right)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.location()[0], self.view.title_edit._layout().columns - 1)
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.location()[0], 0)

    def test_empty_column_preserves_height_and_unicode_boundaries(self):
        prefix = "あ😀か\u3099いうえ"
        text = prefix + "\n\n" + prefix
        self.outline.nodes[self.first].text = text
        self.view.rebuild(self.first, cursor=6)  # after う, following emoji/combining kana
        start = self.view.title_edit.cursorPosition()
        for key, expected in ((Qt.Key_Left, utf16_length(prefix + "\n")),
                              (Qt.Key_Left, utf16_length(prefix + "\n\n") + start),
                              (Qt.Key_Right, utf16_length(prefix + "\n")),
                              (Qt.Key_Right, start)):
            self.key(key)
            self.assertEqual(self.view.title_edit.cursorPosition(), expected)
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.title_edit.cursorPosition(), utf16_length("あ😀か\u3099い"))
        self.key(Qt.Key_Up)
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.title_edit.cursorPosition(), utf16_length("あ😀"))

    def test_column_selection_keeps_height_without_changing_items(self):
        self.outline.nodes[self.first].text = "あいうえおかきくけこ\n短\nさしすせそたちつてと"
        self.view.rebuild(self.first, cursor=8)
        for key, expected in ((Qt.Key_Left, 12), (Qt.Key_Left, 21), (Qt.Key_Right, 12)):
            self.key(key, Qt.ControlModifier | Qt.ShiftModifier)
            self.assertEqual(self.view.edit_id, self.first)
            self.assertEqual(self.view.title_edit.cursorPosition(), expected)
            self.assertEqual(self.view.title_edit.textCursor().anchor(), 8)

    def test_note_columns_keep_height_without_leaving_the_note(self):
        self.outline.nodes[self.first].note = "あいうえおかきくけこ\n短\nさしすせそたちつてと"
        self.view.rebuild(self.first)
        self.view.begin_edit(self.first, "note", cursor=8)
        editor = self.view.note_edit
        for key, expected in ((Qt.Key_Left, 12), (Qt.Key_Left, 21),
                              (Qt.Key_Right, 12), (Qt.Key_Right, 8), (Qt.Key_Right, 8)):
            QTest.keyClick(editor, key)
            self.app.processEvents()
            self.assertEqual(self.view.edit_id, self.first)
            self.assertEqual(self.view.edit_field, "note")
            self.assertEqual(editor.cursorPosition(), expected)
            self.assertTrue(editor.rect().contains(editor.caret_rect()))

    def test_explicit_positioning_resets_height_even_without_a_cursor_change(self):
        self.outline.nodes[self.first].text = "あいうえおかきくけこ\n\nさしすせそたちつてと"
        self.view.rebuild(self.first, cursor=8)
        self.key(Qt.Key_Left)
        # Explicit positioning at the same place must end the left/right run.
        self.view.title_edit.setCursorPosition(self.view.title_edit.cursorPosition())
        self.key(Qt.Key_Left)
        self.assertEqual(self.view.title_edit.cursorPosition(), 12)

    def test_vertical_document_edges_do_not_jump_to_another_item(self):
        self.view.begin_edit(self.second, cursor=0)
        self.key(Qt.Key_Up)
        self.assertEqual(self.view.edit_id, self.second)
        self.assertEqual(self.view.title_edit.cursorPosition(), 0)
        self.view.begin_edit(self.first, cursor=len(self.outline.nodes[self.first].text))
        self.key(Qt.Key_Down)
        self.assertEqual(self.view.edit_id, self.first)
        self.assertEqual(self.view.title_edit.cursorPosition(), len(self.outline.nodes[self.first].text))
