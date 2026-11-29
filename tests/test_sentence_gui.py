"""Punctuation remains literal in both editors, including legacy IME documents."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt5.QtCore import QEvent, Qt
    from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
    from PyQt5.QtTest import QTest
    from PyQt5.QtWidgets import QApplication
    QT_AVAILABLE = True
except ImportError:
    QT_AVAILABLE = False

from pomera.model import Outline
from pomera.storage import AtomicStore

if QT_AVAILABLE:
    from pomera.app import MainWindow


def units(text):
    return len(text.encode("utf-16-le")) // 2


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for punctuation input tests")
class SentenceInputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.window = None
        self.errors = patch("pomera.app.QMessageBox.critical").start()
        self.warnings = patch("pomera.app.QMessageBox.warning").start()
        self.addCleanup(patch.stopall)

    def close_window(self):
        if self.window is not None:
            if self.window.view.composing:
                editor = self.window.view.title_edit if self.window.view.edit_field == "text" else self.window.view.note_edit
                QApplication.sendEvent(editor, QInputMethodEvent())
            self.window.timer.stop()
            self.window.close()
            self.window.deleteLater()
            self.app.processEvents()
            self.window = None

    def tearDown(self):
        self.close_window()
        self.temp.cleanup()

    def open_outline(self, mode, text=""):
        self.close_window()
        outline = Outline()
        outline.set_text(outline.selected_id, text)
        outline.appearance = {"font_size": 22, "writing_mode": mode}
        # Files that enabled the removed mode must behave like new documents.
        legacy = outline.to_dict()
        legacy["sentence_nesting"] = True
        outline = Outline.from_dict(legacy)
        store = AtomicStore(self.directory / (mode + ".json"))
        store.save(outline)
        self.window = MainWindow(outline, store)
        self.window.show()
        self.app.processEvents()
        self.window.view.title_edit.setFocus()
        self.app.processEvents()
        return outline, outline.roots[0], store

    def send_punctuation(self, text="。"):
        editor = self.app.focusWidget()
        self.assertIs(editor, self.window.view.title_edit if self.window.view.edit_field == "text" else self.window.view.note_edit)
        QApplication.sendEvent(editor, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, text))
        self.app.processEvents()

    def input_method(self, preedit="", commit=None, replacement_start=0, replacement_length=0):
        event = QInputMethodEvent(preedit, [])
        if commit is not None:
            event.setCommitString(commit, replacement_start, replacement_length)
        QApplication.sendEvent(self.window.view.title_edit, event)
        self.app.processEvents()

    def test_direct_punctuation_stays_in_the_same_item(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode)
                QTest.keyClicks(self.app.focusWidget(), "A")
                self.send_punctuation("、")
                QTest.keyClicks(self.app.focusWidget(), "B")
                self.send_punctuation()
                self.assertEqual(outline.nodes[first].text, "A、B。")
                self.assertEqual(len(outline.nodes), 1)
                self.assertEqual(self.window.view.edit_id, first)
                self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
                self.assertEqual(self.window.view.title_edit.cursorPosition(), units("A、B。"))

    def test_note_and_clipboard_paste_do_not_split_text(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode)
                self.window.view.begin_edit(first, "note")
                self.send_punctuation()
                self.assertEqual(outline.nodes[first].note, "。")
                self.window.view.begin_edit(first)
                clipboard = self.app.clipboard()
                original = clipboard.text()
                try:
                    clipboard.setText("貼り付け。一括入力。")
                    QTest.keyClick(self.app.focusWidget(), Qt.Key_V, Qt.ControlModifier)
                    self.app.processEvents()
                finally:
                    clipboard.setText(original)
                self.assertEqual(outline.nodes[first].text, "貼り付け。一括入力。")
                self.assertEqual(len(outline.nodes), 1)

    def test_preedit_cancel_and_commit_never_create_children(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode)
                self.input_method("候補。")
                self.assertTrue(self.window.view.composing)
                self.assertEqual(outline.nodes[first].text, "")
                self.input_method()
                self.assertEqual(outline.nodes[first].text, "")
                self.input_method("確定。")
                self.input_method(commit="確定。")
                self.assertFalse(self.window.view.composing)
                self.assertEqual(outline.nodes[first].text, "確定。")
                self.assertEqual(len(outline.nodes), 1)
                self.assertEqual(self.window.view.edit_id, first)

    def test_ime_selection_preserves_suffix_and_hidden_children(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode, "前。😀旧文。後。")
                outline.set_note(first, "親の補足")
                child = outline.add_after(first, "既存の子")
                outline.indent(child)
                grandchild = outline.add_after(child, "隠れた孫")
                outline.indent(grandchild)
                outline.set_collapsed(child, True)
                outline.set_collapsed(first, True)
                before_child = outline.to_dict()["nodes"][child]
                before_grandchild = outline.to_dict()["nodes"][grandchild]
                self.window.view.rebuild(first)
                self.window.view.title_edit.setSelection(units("前。😀"), units("旧文。"))
                self.input_method(commit="新文。")
                self.assertEqual(outline.nodes[first].text, "前。😀新文。後。")
                self.assertEqual(outline.nodes[first].note, "親の補足")
                self.assertEqual(outline.nodes[first].children, [child])
                self.assertTrue(outline.nodes[first].collapsed)
                self.assertEqual(outline.to_dict()["nodes"][child], before_child)
                self.assertEqual(outline.to_dict()["nodes"][grandchild], before_grandchild)
                self.assertNotIn(grandchild, self.window.view.row_lookup)
                self.assertEqual(len(outline.nodes), 3)

    def test_multiple_committed_sentences_keep_old_suffix_in_one_item(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode, "前後。")
                self.window.view.title_edit.setCursorPosition(1)
                self.input_method(commit="一。二。続き")
                self.assertEqual(outline.nodes[first].text, "前一。二。続き後。")
                self.assertEqual(len(outline.nodes), 1)
                self.assertEqual(self.window.view.title_edit.cursorPosition(), units("前一。二。続き"))

    def test_partial_commit_and_replacement_stay_in_one_item(self):
        for mode in ("horizontal", "vertical"):
            for replacement in (False, True):
                with self.subTest(mode=mode, replacement=replacement):
                    outline, first, _ = self.open_outline(mode, "先後")
                    self.window.view.title_edit.setCursorPosition(1)
                    self.input_method("一。二")
                    self.input_method("二", "一。")
                    self.assertTrue(self.window.view.composing)
                    self.assertEqual(outline.nodes[first].text, "先一。後")
                    if replacement:
                        self.input_method(commit="修正", replacement_start=-2, replacement_length=2)
                        self.assertEqual(outline.nodes[first].text, "先修正後")
                    else:
                        self.input_method(commit="二。")
                        self.assertEqual(outline.nodes[first].text, "先一。二。後")
                    self.assertEqual(len(outline.nodes), 1)
                    self.assertEqual(self.window.view.edit_id, first)


if __name__ == "__main__":
    unittest.main()
