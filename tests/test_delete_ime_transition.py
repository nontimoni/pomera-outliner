"""IME cleanup can arrive while a deleted item's editor loses focus."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class IMECleanupOnHide(QObject):
    def eventFilter(self, editor, event):
        if event.type() == QEvent.Hide:
            QApplication.sendEvent(editor, QInputMethodEvent())
        return False


class DeleteIMETransitionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_empty_item_deletion_with_ime_cleanup_keeps_window_and_neighbor(self):
        with tempfile.TemporaryDirectory() as directory:
            for mode in ("horizontal", "vertical"):
                for wrap in (False, True):
                    for key in (Qt.Key_Backspace, Qt.Key_Delete):
                        with self.subTest(mode=mode, wrap=wrap, key=key):
                            outline = Outline()
                            parent = outline.selected_id
                            outline.set_text(parent, "残す文章")
                            outline.set_note(parent, "残すノート")
                            empty = outline.split_to_child(parent, len("残す文章"))
                            outline.appearance = {"font_size": 22, "writing_mode": mode, "wrap_lines": wrap}
                            store = AtomicStore(Path(directory) / f"{mode}-{wrap}-{key}.json")
                            window = MainWindow(outline, store)
                            window.show()
                            self.app.processEvents()
                            hook = IMECleanupOnHide()
                            editor = window.view.title_edit
                            editor.installEventFilter(hook)
                            try:
                                with patch.object(sys, "excepthook") as exceptions:
                                    QTest.keyClick(editor, key)
                                    self.app.processEvents()
                                exceptions.assert_not_called()
                                self.assertTrue(window.isVisible())
                                self.assertNotIn(empty, outline.nodes)
                                self.assertEqual(outline.nodes[parent].text, "残す文章")
                                self.assertEqual(outline.nodes[parent].note, "残すノート")
                                self.assertEqual(window.view.edit_id, parent)
                                self.assertIs(self.app.focusWidget(), editor)
                                QTest.keyClicks(editor, "A")
                                self.assertTrue(outline.nodes[parent].text.endswith("A"))
                                window.save()
                                self.assertNotIn(empty, store.load().nodes)
                            finally:
                                editor.removeEventFilter(hook)
                                window.close()
                                window.deleteLater()
                                self.app.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    unittest.main()
