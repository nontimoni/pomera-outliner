"""F5 toggles wrapping without changing manuscript content or input state."""
import copy
import itertools
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent, QTextCursor
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QMenu

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class WrapShortcutTests(unittest.TestCase):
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
        errors = patch("pomera.app.QMessageBox.critical")
        errors.start()
        self.addCleanup(errors.stop)

    def tearDown(self):
        if self.window.view.composing:
            self.app.sendEvent(self.editor(), QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def editor(self):
        return (self.window.view.title_edit if self.window.view.edit_field == "text"
                else self.window.view.note_edit)

    def key(self, target=None, key=Qt.Key_F5, modifiers=Qt.NoModifier):
        target = target or self.editor()
        target.setFocus()
        QTest.keyClick(target, key, modifiers)
        self.app.processEvents()

    def test_toggle_preserves_caret_and_reverse_selection_in_both_orientations(self):
        for fullscreen, mode, field in itertools.product(
                (False, True), ("horizontal", "vertical"), ("text", "note")):
            self.window.showFullScreen() if fullscreen else self.window.showNormal()
            self.window.set_writing_mode(mode)
            for anchor, position in ((3, 3), (5, 1)):
                with self.subTest(fullscreen=fullscreen, mode=mode, field=field,
                                  anchor=anchor, position=position):
                    self.window.set_wrap_lines(False)
                    self.window.view.begin_edit(self.first, field)
                    cursor = self.editor().textCursor()
                    cursor.setPosition(anchor)
                    cursor.setPosition(position, QTextCursor.KeepAnchor)
                    self.editor().setTextCursor(cursor)
                    before = (cursor.position(), cursor.anchor(), cursor.selectedText())
                    for wrapped in (True, False):
                        self.key()
                        self.assertEqual(self.window.wrap_lines, wrapped)
                        self.assertEqual(self.window.writing_mode, mode)
                        self.assertEqual(self.window.isFullScreen(), fullscreen)
                        self.assertEqual(self.window.view.edit_id, self.first)
                        self.assertEqual(self.window.view.edit_field, field)
                        cursor = self.editor().textCursor()
                        self.assertEqual((cursor.position(), cursor.anchor(), cursor.selectedText()), before)

    def test_held_f5_toggles_only_once(self):
        QTest.keyPress(self.editor(), Qt.Key_F5)
        self.app.processEvents()
        self.assertTrue(self.window.wrap_lines)
        for unused in range(3):
            for kind in (QEvent.KeyRelease, QEvent.KeyPress):
                self.app.sendEvent(self.editor(), QKeyEvent(kind, Qt.Key_F5, Qt.NoModifier, "", True))
            self.app.processEvents()
            self.assertTrue(self.window.wrap_lines)
        QTest.keyRelease(self.editor(), Qt.Key_F5)
        self.key()
        self.assertFalse(self.window.wrap_lines)

    def test_preedit_is_not_committed_or_replaced(self):
        for mode, field, wrapped in itertools.product(
                ("horizontal", "vertical"), ("text", "note"), (False, True)):
            with self.subTest(mode=mode, field=field, wrapped=wrapped):
                self.window.set_writing_mode(mode)
                self.window.set_wrap_lines(wrapped)
                view = self.window.view
                view.begin_edit(self.first, field)
                before = self.outline.to_dict()
                self.app.sendEvent(self.editor(), QInputMethodEvent("へんかん", []))
                self.assertTrue(view.composing)
                with patch.object(QApplication.inputMethod(), "commit") as commit:
                    self.key()
                    commit.assert_not_called()
                self.assertIs(self.window.view, view)
                self.assertTrue(view.composing)
                self.assertEqual(self.window.wrap_lines, wrapped)
                self.assertEqual(self.outline.to_dict(), before)
                self.app.sendEvent(self.editor(), QInputMethodEvent())

    def test_modifiers_dialogs_and_popups_do_not_toggle_wrapping(self):
        for modifiers in (Qt.ShiftModifier, Qt.ControlModifier, Qt.AltModifier, Qt.MetaModifier):
            self.key(modifiers=modifiers)
            self.assertFalse(self.window.wrap_lines)
        for modal in (False, True):
            dialog = QDialog(self.window)
            dialog.setModal(modal)
            field = QLineEdit(dialog)
            dialog.show()
            dialog.activateWindow()
            self.app.processEvents()
            try:
                self.key(field)
                self.assertFalse(self.window.wrap_lines)
            finally:
                dialog.close()
                dialog.deleteLater()
                self.window.activateWindow()
                self.app.processEvents()
        menu = QMenu(self.window)
        menu.addAction("操作")
        menu.popup(self.window.mapToGlobal(QPoint(20, 20)))
        self.app.processEvents()
        try:
            self.assertIs(self.app.activePopupWidget(), menu)
            self.key(menu)
            self.assertFalse(self.window.wrap_lines)
        finally:
            menu.close()
            menu.deleteLater()
            self.app.processEvents()

    def test_canvas_selection_and_editor_are_unchanged(self):
        self.assertTrue(self.window.new_document(kind="thinkdraw"))
        view = self.window.view
        node = self.window.outline.create_text("図の文章", 100, 90)
        view.rebuild()
        view._select_keyboard(node)
        before = self.window.outline.to_dict()
        self.key(view)
        view._start_edit(node_id=node)
        self.key(view.editor)
        self.assertIs(self.window.view, view)
        self.assertFalse(self.window.wrap_lines)
        self.assertEqual(self.window.outline.to_dict(), before)

    def test_wrap_is_saved_only_for_current_manuscript_without_editing_history(self):
        self.assertTrue(self.window.new_document())
        other = self.window.outline
        other_before = other.to_dict()
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        before = self.outline.to_dict()
        history = copy.deepcopy((self.outline._undo, self.outline._redo))
        self.key()
        expected = copy.deepcopy(before)
        expected["appearance"]["wrap_lines"] = True
        self.assertEqual(self.outline.to_dict(), expected)
        self.assertEqual((self.outline._undo, self.outline._redo), history)
        self.assertEqual(other.to_dict(), other_before)
        self.assertTrue(self.window.save())
        self.assertTrue(self.store.load().appearance["wrap_lines"])
        self.window.tabs.setCurrentIndex(1)
        self.app.processEvents()
        self.assertFalse(self.window.wrap_lines)
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertTrue(self.window.wrap_lines)

    def test_menu_help_and_existing_shortcut_remain_available(self):
        self.assertIn("F5", self.window.wrap_action.text())
        self.key()
        self.assertTrue(self.window.wrap_action.isChecked())
        self.key(key=Qt.Key_W, modifiers=Qt.ControlModifier | Qt.ShiftModifier)
        self.assertFalse(self.window.wrap_lines)
        self.assertFalse(self.window.wrap_action.isChecked())
        self.window.wrap_action.trigger()
        self.app.processEvents()
        self.assertTrue(self.window.wrap_lines)
        with patch("pomera.app.QMessageBox.information") as information:
            self.window.help()
            self.assertIn("F5", information.call_args.args[2])


if __name__ == "__main__":
    unittest.main()
