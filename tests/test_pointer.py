"""Pointer visibility must preserve keyboard input and other windows' cursors."""
import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QCursor, QMouseEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit, QVBoxLayout, QWidget

from pomera.pointer import PointerVisibilityController


class PointerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = QWidget()
        self.editor = QLineEdit()
        QVBoxLayout(self.window).addWidget(self.editor)
        self.original_cursor = self.editor.cursor().shape()
        self.original_tracking = self.editor.hasMouseTracking()
        self.controller = PointerVisibilityController(self.window)
        self.window.show()
        self.editor.setFocus()
        self.app.processEvents()

    def tearDown(self):
        self.controller.close()
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def move(self, position):
        event = QMouseEvent(QEvent.MouseMove, QPointF(4, 4), QPointF(position),
                            Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        self.app.sendEvent(self.editor, event)

    def test_startup_hides_arrow_but_typing_and_text_cursor_still_work(self):
        self.assertTrue(self.controller.hidden)
        self.assertEqual(self.editor.cursor().shape(), Qt.BlankCursor)
        QTest.keyClicks(self.editor, "abc")
        self.assertEqual(self.editor.text(), "abc")
        self.assertEqual(self.editor.cursorPosition(), 3)
        self.assertTrue(self.editor.hasFocus())

    def test_actual_motion_restores_ibeam_and_next_key_hides_it(self):
        position = QCursor.pos()
        self.move(position)
        self.assertTrue(self.controller.hidden)
        self.move(position + QPoint(10, 0))
        self.assertFalse(self.controller.hidden)
        self.assertEqual(self.editor.cursor().shape(), self.original_cursor)
        self.assertEqual(self.window.cursor().shape(), Qt.ArrowCursor)
        QTest.keyClick(self.editor, Qt.Key_Left)
        self.assertTrue(self.controller.hidden)

    def test_mouse_click_restores_pointer_without_moving(self):
        QTest.mouseClick(self.editor, Qt.LeftButton)
        self.assertFalse(self.controller.hidden)
        self.assertEqual(self.editor.cursor().shape(), self.original_cursor)

    def test_new_owned_dialog_hides_pointer_and_escape_still_closes_it(self):
        dialog = QDialog(self.window)
        entry = QLineEdit(dialog)
        QVBoxLayout(dialog).addWidget(entry)
        dialog.show()
        entry.setFocus()
        self.app.processEvents()
        self.assertEqual(entry.cursor().shape(), Qt.BlankCursor)
        QTest.keyClick(entry, Qt.Key_Escape)
        self.app.processEvents()
        self.assertFalse(dialog.isVisible())
        dialog.deleteLater()

    def test_unrelated_windows_and_override_stack_are_untouched(self):
        other = QLineEdit()
        other.setCursor(Qt.CrossCursor)
        self.app.setOverrideCursor(Qt.WaitCursor)
        try:
            self.controller.show()
            QTest.keyClick(other, Qt.Key_A)
            self.assertFalse(self.controller.hidden)
            self.controller.hide()
            self.assertEqual(other.cursor().shape(), Qt.CrossCursor)
            self.assertEqual(self.app.overrideCursor().shape(), Qt.WaitCursor)
            self.controller.close()
            self.assertEqual(self.app.overrideCursor().shape(), Qt.WaitCursor)
        finally:
            self.app.restoreOverrideCursor()
            other.deleteLater()

    def test_close_restores_explicit_cursor_and_mouse_tracking(self):
        self.controller.close()
        self.assertEqual(self.editor.cursor().shape(), self.original_cursor)
        self.assertEqual(self.editor.hasMouseTracking(), self.original_tracking)
        self.assertEqual(self.window.cursor().shape(), Qt.ArrowCursor)


if __name__ == "__main__":
    unittest.main()
