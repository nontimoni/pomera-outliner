import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.vertical import VerticalLayout


class WrappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.outline.set_text(self.outline.selected_id, "長い文章と😀" * 60)
        self.outline.set_note(self.outline.selected_id, "補足の文章" * 80 + "\n次の段落")
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.window = MainWindow(self.outline, self.store)
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.app.sendEvent(self.window.view.title_edit, QInputMethodEvent())
        self.app.sendEvent(self.window.view.note_edit, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def test_shortcut_and_menu_toggle_without_editing_text_or_selection(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            before = self.outline.to_dict()["nodes"]
            editor = self.window.view.title_edit
            editor.setSelection(2, 5)
            QTest.keyClick(editor, Qt.Key_W, Qt.ControlModifier | Qt.ShiftModifier)
            self.app.processEvents()
            self.assertTrue(self.window.wrap_lines)
            self.assertTrue(self.window.wrap_action.isChecked())
            self.assertEqual(self.window.view.title_edit.selectedText(), "文章と😀")
            self.window.wrap_action.trigger()
            self.assertFalse(self.window.wrap_lines)
            self.assertEqual(self.outline.to_dict()["nodes"], before)
            self.assertEqual(self.window.view.title_edit.selectionStart(), 2)

    def test_vertical_wrap_matches_viewport_and_reflows_on_resize(self):
        self.window.set_writing_mode("vertical")
        self.window.set_wrap_lines(True)
        view = self.window.view
        layout = view.title_edit._layout()
        self.assertGreater(layout.columns, 1)
        self.assertLessEqual(layout.height + 48 + 24, view.viewport().height())
        self.assertEqual(view.verticalScrollBar().maximum(), 0)
        old_columns = layout.columns
        self.window.resize(800, 600)
        self.app.processEvents()
        self.assertLess(view.title_edit._layout().columns, old_columns)
        self.window.set_wrap_lines(False)
        self.assertEqual(self.window.view.title_edit._layout().columns, 1)
        self.assertGreater(self.window.view.item_scroll_maximum(), 0)
        # Unwrapped text/notes now contribute their hidden continuation to
        # explicit whole-view scrolling, without automatically moving it.
        self.assertGreater(self.window.view.verticalScrollBar().maximum(), 0)
        self.assertEqual(self.window.view.verticalScrollBar().value(), 0)

    def test_horizontal_title_note_resize_and_native_caret_navigation(self):
        self.window.set_wrap_lines(True)
        view = self.window.view
        self.assertEqual(view.horizontalScrollBar().maximum(), 0)
        height = view.node_height(view.edit_id)
        self.assertGreater(height, view.title_height * 3)
        self.window.resize(500, 440)
        self.app.processEvents()
        self.assertGreater(view.node_height(view.edit_id), height)
        editor = view.title_edit
        editor.setCursorPosition(0)
        QTest.keyClick(editor, Qt.Key_Down)
        self.assertGreater(editor.cursorPosition(), 0)
        self.assertEqual(view.edit_id, self.outline.selected_id)
        view.begin_edit(view.edit_id, "note")
        editor = view.note_edit
        cursor = editor.textCursor()
        cursor.movePosition(QTextCursor.End)
        editor.setTextCursor(cursor)
        editor.insert("追記" * 40)
        self.app.processEvents()
        self.assertTrue(view.viewport().rect().contains(editor.cursorRect().translated(editor.pos())))
        self.assertTrue(self.outline.nodes[view.edit_id].note.endswith("追記" * 40))

    def test_preedit_does_not_enter_document_and_commit_does(self):
        for mode in ("horizontal", "vertical"):
            self.window.set_writing_mode(mode)
            self.window.set_wrap_lines(True)
            editor = self.window.view.title_edit
            before = editor.text()
            self.app.sendEvent(editor, QInputMethodEvent("かんじ", []))
            self.assertEqual(self.outline.nodes[self.window.view.edit_id].text, before)
            commit = QInputMethodEvent()
            commit.setCommitString("漢字")
            self.app.sendEvent(editor, commit)
            self.assertIn("漢字", self.outline.nodes[self.window.view.edit_id].text)
            self.assertFalse(self.window.view.composing)

    def test_pending_composition_prevents_view_replacement(self):
        # Offscreen has no native IME to commit this synthetic preedit.
        view = self.window.view
        self.app.sendEvent(view.title_edit, QInputMethodEvent("かんじ", []))
        self.window.wrap_action.trigger()
        self.assertIs(self.window.view, view)
        self.assertFalse(self.window.wrap_lines)
        self.assertFalse(self.window.wrap_action.isChecked())

    def test_setting_survives_save_font_change_and_undo(self):
        self.window.set_wrap_lines(True)
        self.window.set_font_size(18)
        self.outline.boundary()
        self.outline.set_text(self.outline.selected_id, "別の文章")
        self.outline.undo()
        self.window.save()
        loaded = self.store.load()
        self.assertTrue(loaded.appearance["wrap_lines"])
        self.assertEqual(loaded.appearance["font_size"], 18)

    def test_each_tab_keeps_its_own_setting(self):
        self.window.set_writing_mode("vertical")
        self.window.set_wrap_lines(True)
        self.window.new_document()
        self.window.set_wrap_lines(False)
        self.window._activate_tab(0)
        self.assertTrue(self.window.wrap_lines)
        self.assertTrue(self.window.wrap_action.isChecked())
        self.assertGreater(self.window.view.title_edit._layout().columns, 1)
        self.window._activate_tab(1)
        self.assertFalse(self.window.wrap_lines)
        self.assertFalse(self.window.wrap_action.isChecked())

    def test_reverse_selection_and_shortcut_survive_fullscreen(self):
        self.window.showFullScreen()
        self.app.processEvents()
        self.window.view.title_edit.setSelection(7, -5)
        QTest.keyClick(self.window.view.title_edit, Qt.Key_W, Qt.ControlModifier | Qt.ShiftModifier)
        self.app.processEvents()
        editor = self.window.view.title_edit
        self.assertTrue(self.window.wrap_lines)
        self.assertEqual(editor.cursorPosition(), 2)
        self.assertEqual(editor.selectedText(), "文章と😀")
        QTest.keyClick(editor, Qt.Key_W, Qt.ControlModifier | Qt.ShiftModifier)
        self.assertEqual(self.window.view.title_edit.cursorPosition(), 2)

    def test_wrapped_edit_remeasures_only_the_active_item(self):
        self.window.set_wrap_lines(True)
        view = self.window.view
        with patch.object(view, "node_height", wraps=view.node_height) as measure:
            view.title_edit.insert("追記")
        self.assertLessEqual(measure.call_count, 2)
        self.assertEqual(view.title_edit.text(), self.outline.nodes[view.edit_id].text)

    def test_invalid_wrap_preferences_are_rejected(self):
        data = self.outline.to_dict()
        for invalid in ("false", 0, 1, None, []):
            data["appearance"]["wrap_lines"] = invalid
            with self.assertRaises(ValueError):
                Outline.from_dict(data)

    def test_vertical_wrap_preserves_graphemes_and_explicit_newline(self):
        text = "あ😀か\u3099👨‍👩‍👧‍👦" * 4 + "\n末尾"
        layout = VerticalLayout(text, self.window.font(), wrap_height=90)
        self.assertGreater(layout.columns, 2)
        self.assertEqual("".join(g.text for g in layout.glyphs), text.replace("\n", ""))
        self.assertTrue(all(g.rect.bottom() <= layout.height for g in layout.glyphs))


if __name__ == "__main__":
    unittest.main()
