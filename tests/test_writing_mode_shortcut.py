"""F4 changes the current manuscript's writing direction without editing it."""
import copy
import itertools
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QMenu

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class WritingModeShortcutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.outline.appearance = {"font_size": 14, "writing_mode": "horizontal"}
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "あ😀いうえお")
        self.outline.set_note(self.first, "か😀きくけこ")
        self.store = AtomicStore(Path(self.temp.name) / "outline.json")
        self.store.save(self.outline)
        self.window = MainWindow(self.outline, self.store)
        self.window.show()
        self.window.activateWindow()
        self.app.processEvents()
        for method in ("critical", "warning", "information"):
            mocked = patch("pomera.app.QMessageBox." + method)
            mocked.start()
            self.addCleanup(mocked.stop)

    def tearDown(self):
        if self.window.view.composing:
            self.app.sendEvent(self.editor(), QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def editor(self):
        if self.window.is_canvas():
            return self.window.view.editor
        return (self.window.view.title_edit if self.window.view.edit_field == "text"
                else self.window.view.note_edit)

    def key(self, target, key=Qt.Key_F4, modifiers=Qt.NoModifier):
        target.setFocus()
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def selection(self):
        editor = self.editor()
        if self.window.view.edit_field == "text":
            return (editor.cursorPosition(), editor.selectionStart(), editor.selectedText())
        cursor = editor.textCursor()
        return (cursor.position(), cursor.anchor(), cursor.selectedText())

    def test_toggle_preserves_caret_and_bidirectional_utf16_selections(self):
        # Emoji occupies two UTF-16 units in both editor implementations.
        for wrap, mode in itertools.product((False, True), ("horizontal", "vertical")):
            self.window.set_wrap_lines(wrap)
            for field in ("text", "note"):
                for anchor, position in ((3, 3), (1, 5), (5, 1)):
                    with self.subTest(wrap=wrap, mode=mode, field=field, anchor=anchor, position=position):
                        self.window.set_writing_mode(mode)
                        self.window.view.begin_edit(self.first, field)
                        editor = self.editor()
                        if field == "text":
                            editor.setCursorPosition(anchor)
                            if anchor != position:
                                editor.setSelection(anchor, position - anchor)
                        else:
                            cursor = editor.textCursor()
                            cursor.setPosition(anchor)
                            cursor.setPosition(position, QTextCursor.KeepAnchor)
                            editor.setTextCursor(cursor)
                        before = self.selection()
                        for expected in (("vertical" if mode == "horizontal" else "horizontal"), mode):
                            self.key(self.editor())
                            self.assertEqual(self.window.writing_mode, expected)
                            self.assertEqual(self.window.view.edit_id, self.first)
                            self.assertEqual(self.window.view.edit_field, field)
                            self.assertEqual(self.selection(), before)

    def test_held_key_does_not_toggle_repeatedly(self):
        QTest.keyPress(self.editor(), Qt.Key_F4)
        self.app.processEvents()
        self.assertEqual(self.window.writing_mode, "vertical")
        for unused in range(3):
            self.app.sendEvent(self.editor(), QKeyEvent(
                QEvent.KeyRelease, Qt.Key_F4, Qt.NoModifier, "", True))
            self.app.sendEvent(self.editor(), QKeyEvent(
                QEvent.KeyPress, Qt.Key_F4, Qt.NoModifier, "", True))
            self.app.processEvents()
            self.assertEqual(self.window.writing_mode, "vertical")
        QTest.keyRelease(self.editor(), Qt.Key_F4)
        self.key(self.editor())
        self.assertEqual(self.window.writing_mode, "horizontal")

    def test_fullscreen_toggle_keeps_fullscreen_and_active_editor(self):
        self.window.showFullScreen()
        self.app.processEvents()
        self.window.view.begin_edit(self.first, "note")
        for mode in ("vertical", "horizontal"):
            self.key(self.editor())
            self.assertEqual(self.window.writing_mode, mode)
            self.assertTrue(self.window.isFullScreen())
            self.assertEqual(self.window.view.edit_field, "note")
            self.assertFalse(self.window.tab_strip.isVisible())

    def test_composition_gets_f4_without_switching_or_forced_commit(self):
        for mode in ("horizontal", "vertical"):
            for field in ("text", "note"):
                with self.subTest(mode=mode, field=field):
                    self.window.set_writing_mode(mode)
                    view = self.window.view
                    view.begin_edit(self.first, field)
                    editor = self.editor()
                    before = self.outline.to_dict()
                    self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
                    self.assertTrue(view.composing)
                    with patch.object(QApplication.inputMethod(), "commit") as commit:
                        self.key(editor)
                        commit.assert_not_called()
                    self.assertIs(self.window.view, view)
                    self.assertEqual(self.window.writing_mode, mode)
                    self.assertTrue(view.composing)
                    self.assertEqual(self.outline.to_dict(), before)
                    self.app.sendEvent(editor, QInputMethodEvent())

    def test_modified_f4_does_not_switch(self):
        for modifiers in (Qt.ShiftModifier, Qt.ControlModifier, Qt.AltModifier, Qt.MetaModifier):
            with self.subTest(modifiers=modifiers):
                self.key(self.editor(), modifiers=modifiers)
                self.assertEqual(self.window.writing_mode, "horizontal")

    def test_dialog_keys_do_not_change_the_manuscript(self):
        for modal in (False, True):
            with self.subTest(modal=modal):
                dialog = QDialog(self.window)
                dialog.setModal(modal)
                field = QLineEdit(dialog)
                dialog.show()
                dialog.activateWindow()
                self.app.processEvents()
                try:
                    self.key(field)
                    self.assertEqual(self.window.writing_mode, "horizontal")
                finally:
                    dialog.close()
                    dialog.deleteLater()
                    self.window.activateWindow()
                    self.app.processEvents()

    def test_canvas_selection_and_editor_do_not_switch(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        view = self.window.view
        node = self.window.outline.create_text("図の文章", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        before = self.window.outline.to_dict()
        self.key(view)
        self.assertIs(self.window.view, view)
        self.assertTrue(self.window.is_canvas())
        view._start_edit(node_id=node)
        self.key(view.editor)
        self.assertIs(self.window.view, view)
        self.assertEqual(self.window.writing_mode, "horizontal")
        self.assertEqual(self.window.outline.to_dict(), before)

    def test_open_popup_does_not_change_the_manuscript(self):
        menu = QMenu(self.window)
        menu.addAction("操作")
        menu.popup(self.window.mapToGlobal(QPoint(20, 20)))
        self.app.processEvents()
        try:
            self.assertIs(self.app.activePopupWidget(), menu)
            self.key(menu)
            self.assertEqual(self.window.writing_mode, "horizontal")
        finally:
            menu.close()
            menu.deleteLater()
            self.app.processEvents()

    def test_only_current_appearance_changes_with_text_and_history_intact(self):
        self.assertTrue(self.window.new_document())
        other = self.window.outline
        other.set_text(other.selected_id, "別の原稿")
        self.window.view.rebuild()
        self.window.save()
        other_before = other.to_dict()
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        before = self.outline.to_dict()
        undo, redo = copy.deepcopy(self.outline._undo), copy.deepcopy(self.outline._redo)
        self.key(self.editor())
        expected = copy.deepcopy(before)
        expected["appearance"]["writing_mode"] = "vertical"
        self.assertEqual(self.outline.to_dict(), expected)
        self.assertEqual((self.outline._undo, self.outline._redo), (undo, redo))
        self.assertEqual(other.to_dict(), other_before)
        self.assertTrue(self.window.save())
        self.assertEqual(self.store.load().appearance["writing_mode"], "vertical")
        self.window.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertEqual(self.window.writing_mode, "horizontal")
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertEqual(self.window.writing_mode, "vertical")

    def test_menu_labels_shortcut_and_stays_in_sync(self):
        self.assertIn("F4", self.window.vertical_action.text())
        self.assertFalse(self.window.vertical_action.isChecked())
        self.key(self.editor())
        self.assertTrue(self.window.vertical_action.isChecked())
        self.window.vertical_action.trigger()
        self.app.processEvents()
        self.assertEqual(self.window.writing_mode, "horizontal")
        self.assertFalse(self.window.vertical_action.isChecked())
        self.window.vertical_action.trigger()
        self.app.processEvents()
        self.assertEqual(self.window.writing_mode, "vertical")
        self.assertTrue(self.window.vertical_action.isChecked())


if __name__ == "__main__":
    unittest.main()
