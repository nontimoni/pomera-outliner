"""Ctrl+Tab toggles the two most recently visited documents on every press."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class CtrlTabReturnTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for name in "ABCD":
            document = Outline()
            document.set_text(document.selected_id, name + "の原稿")
            document.appearance = {"font_size": 16, "writing_mode": "vertical" if name == "C" else "horizontal"}
            store = AtomicStore(Path(self.temp.name) / (name + ".json"))
            store.save(document)
            if name == "A":
                self.window = MainWindow(document, store)
                self.window.show()
                self.window.activateWindow()
            else:
                self.assertTrue(self.window.open_path(store.path))
            self.app.processEvents()
        # A and C are not neighbors in either direction.
        self.window.tabs.setCurrentIndex(2)
        self.window.view.title_edit.setCursorPosition(1)
        self.window.tabs.setCurrentIndex(0)
        self.window.view.title_edit.setCursorPosition(2)
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def chord(self, modifiers=Qt.ControlModifier):
        QTest.keyClick(self.app.focusWidget(), Qt.Key_Tab, modifiers)
        self.app.processEvents()

    def assert_document(self, name):
        self.assertEqual(self.window.store.path.stem, name)
        self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
        self.assertEqual(self.window.view.title_edit.text(), name + "の原稿")

    def test_second_press_returns_to_edited_document_even_when_first_was_adjacent(self):
        self.window.tabs.setCurrentIndex(1)
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        editor = self.window.view.title_edit
        editor.setCursorPosition(1)
        QTest.keyClicks(editor, "123")
        self.chord()
        self.assert_document("B")
        self.chord()
        self.assertEqual(self.window.store.path.stem, "A")
        self.assertEqual(self.window.view.title_edit.text(), "A123の原稿")
        self.assertEqual(self.window.view.title_edit.cursorPosition(), 4)

    def test_separate_presses_restore_cursor_and_update_pair_after_manual_selection(self):
        for name, cursor in (("C", 1), ("A", 2), ("C", 1), ("A", 2)):
            self.chord()
            self.assert_document(name)
            self.assertEqual(self.window.view.title_edit.cursorPosition(), cursor)
        self.window.tabs.setCurrentIndex(1)
        self.chord()
        self.assert_document("A")
        self.chord()
        self.assert_document("B")

    def test_fullscreen_plain_and_outline_toggle_without_inserting_a_tab(self):
        w = self.window
        w.showFullScreen()
        self.app.processEvents()
        self.assertTrue(w.new_document(kind="plain", writing_mode="vertical", initial_text="縦の本文"))
        self.app.processEvents()
        editor = w.view.editor
        editor.setCursorPosition(2)
        self.chord()
        self.assert_document("A")
        self.chord()
        self.assertIs(self.app.focusWidget(), editor)
        self.assertEqual(editor.text(), "縦の本文")
        self.assertEqual(editor.cursorPosition(), 2)

    def test_failed_save_preserves_the_return_target(self):
        w = self.window
        QTest.keyClicks(w.view.title_edit, "123")
        with patch.object(w, "save", return_value=False) as save:
            self.chord()
            save.assert_called_once_with(show_error=True)
        self.assertEqual(w.store.path.stem, "A")
        self.chord()
        self.assert_document("C")
        self.chord()
        self.assertEqual(w.view.title_edit.text(), "Aの123原稿")

    def test_two_physical_tabs_with_control_held_return_to_original(self):
        def send(kind, key, modifiers):
            self.app.sendEvent(self.app.focusWidget(), QKeyEvent(kind, key, modifiers))
            self.app.processEvents()

        send(QEvent.KeyPress, Qt.Key_Control, Qt.ControlModifier)
        try:
            for name in ("C", "A"):
                send(QEvent.KeyPress, Qt.Key_Tab, Qt.ControlModifier)
                send(QEvent.KeyRelease, Qt.Key_Tab, Qt.ControlModifier)
                self.assert_document(name)
                self.assertTrue(self.window.tab_strip.isVisible())
        finally:
            send(QEvent.KeyRelease, Qt.Key_Control, Qt.NoModifier)
        self.assertFalse(self.window.tab_strip.isVisible())

    def test_closed_previous_tab_is_skipped_and_reverse_order_still_works(self):
        self.assertTrue(self.window.close_tab(2))
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.chord()
        self.assert_document("D")
        self.chord()
        self.assert_document("A")
        # Previous in the tab strip is D, even when B was visited last.
        self.window.tabs.setCurrentIndex(1)
        self.window.tabs.setCurrentIndex(0)
        self.chord(Qt.ControlModifier | Qt.ShiftModifier)
        self.assert_document("D")
        self.chord(Qt.AltModifier)
        self.assert_document("A")

    def test_unfinished_composition_cannot_switch_or_replace_previous_target(self):
        editor = self.window.view.title_edit
        self.app.sendEvent(editor, QInputMethodEvent("へんかん", []))
        try:
            with patch("pomera.app.QMessageBox.information"):
                self.chord()
            self.assert_document("A")
            self.assertTrue(self.window.view.composing)
        finally:
            self.app.sendEvent(editor, QInputMethodEvent())
        self.chord()
        self.assert_document("C")


if __name__ == "__main__":
    unittest.main()
