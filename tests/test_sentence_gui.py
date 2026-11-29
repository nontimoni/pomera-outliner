"""Sentence nesting must follow committed input without disturbing IME or files."""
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


@unittest.skipUnless(QT_AVAILABLE, "PyQt5 is required for sentence input tests")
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
        store = AtomicStore(self.directory / (mode + ".json"))
        store.save(outline)
        self.window = MainWindow(outline, store)
        self.window.show()
        self.app.processEvents()
        self.window.view.title_edit.setFocus()
        self.app.processEvents()
        return outline, outline.roots[0], store

    def send_period(self):
        editor = self.app.focusWidget()
        self.assertIs(editor, self.window.view.title_edit if self.window.view.edit_field == "text" else self.window.view.note_edit)
        QApplication.sendEvent(editor, QKeyEvent(QEvent.KeyPress, 0, Qt.NoModifier, "。"))
        self.app.processEvents()

    def input_method(self, preedit="", commit=None, replacement_start=0, replacement_length=0):
        event = QInputMethodEvent(preedit, [])
        if commit is not None:
            event.setCommitString(commit, replacement_start, replacement_length)
        QApplication.sendEvent(self.window.view.title_edit, event)
        self.app.processEvents()

    def chain(self, outline, root):
        result = []
        current = root
        while True:
            node = outline.nodes[current]
            result.append((current, node.text))
            if not node.children:
                return result
            self.assertEqual(len(node.children), 1)
            child = node.children[0]
            self.assertEqual(outline.nodes[child].parent, current)
            current = child

    def test_direct_period_creates_a_child_each_time_and_toggle_stops_it(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode)
                before = outline.to_dict()["nodes"]
                self.assertFalse(outline.sentence_nesting)
                self.window.sentence_button.click()
                self.app.processEvents()
                self.assertTrue(outline.sentence_nesting)
                self.assertTrue(self.window.sentence_action.isChecked())
                self.assertEqual(outline.to_dict()["nodes"], before)
                for text in ("A", "B"):
                    QTest.keyClicks(self.app.focusWidget(), text)
                    self.send_period()
                chain = self.chain(outline, first)
                self.assertEqual([text for _, text in chain], ["A。", "B。", ""])
                self.assertEqual(outline.roots, [first])
                self.assertEqual(self.window.view.edit_id, chain[-1][0])
                self.assertIs(self.app.focusWidget(), self.window.view.title_edit)
                self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)
                self.window.set_sentence_nesting(False)
                QTest.keyClicks(self.app.focusWidget(), "C")
                self.send_period()
                self.assertEqual([text for _, text in self.chain(outline, first)], ["A。", "B。", "C。"])

    def test_off_note_and_clipboard_paste_do_not_split_existing_text(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode)
                self.send_period()
                self.assertEqual(outline.nodes[first].text, "。")
                self.window.set_sentence_nesting(True)
                self.assertEqual(len(outline.nodes), 1)
                self.window.view.begin_edit(first, "note")
                self.send_period()
                self.assertEqual(outline.nodes[first].note, "。")
                self.assertEqual(len(outline.nodes), 1)
                self.window.view.begin_edit(first)
                clipboard = self.app.clipboard()
                original = clipboard.text()
                try:
                    clipboard.setText("貼り付け。一括入力。")
                    QTest.keyClick(self.app.focusWidget(), Qt.Key_V, Qt.ControlModifier)
                    self.app.processEvents()
                    self.window.view.title_edit.paste()
                    self.app.processEvents()
                finally:
                    clipboard.setText(original)
                self.assertEqual(outline.nodes[first].text, "。" + "貼り付け。一括入力。" * 2)
                self.assertEqual(len(outline.nodes), 1)

    def test_preedit_period_waits_for_commit_and_cancel_adds_nothing(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode)
                self.window.set_sentence_nesting(True)
                self.input_method("候補。")
                self.assertTrue(self.window.view.composing)
                self.assertEqual(outline.nodes[first].text, "")
                self.assertEqual(len(outline.nodes), 1)
                self.input_method()
                self.assertEqual(len(outline.nodes), 1)
                self.assertEqual(outline.nodes[first].text, "")
                self.input_method("確定。")
                self.input_method(commit="確定。")
                self.assertFalse(self.window.view.composing)
                self.assertEqual([text for _, text in self.chain(outline, first)], ["確定。", ""])

    def test_ime_selection_with_emoji_preserves_suffix_and_hidden_children(self):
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
                existing_child = outline.to_dict()["nodes"][child]
                existing_grandchild = outline.to_dict()["nodes"][grandchild]
                self.window.view.rebuild(first)
                self.window.set_sentence_nesting(True)
                self.window.view.title_edit.setSelection(units("前。😀"), units("旧文。"))
                self.input_method(commit="新文。")
                added = self.window.view.edit_id
                self.assertEqual(outline.nodes[first].text, "前。😀新文。")
                self.assertEqual(outline.nodes[first].note, "親の補足")
                self.assertEqual(outline.nodes[first].children, [added, child])
                self.assertFalse(outline.nodes[first].collapsed)
                self.assertEqual(outline.nodes[added].text, "後。")
                self.assertEqual(outline.nodes[added].parent, first)
                self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)
                self.assertEqual(outline.to_dict()["nodes"][child], existing_child)
                self.assertEqual(outline.to_dict()["nodes"][grandchild], existing_grandchild)
                self.assertNotIn(grandchild, self.window.view.row_lookup)
                self.assertEqual(len(outline.nodes), 4)

    def test_multiple_committed_sentences_form_a_chain_and_keep_old_suffix(self):
        for mode in ("horizontal", "vertical"):
            with self.subTest(mode=mode):
                outline, first, _ = self.open_outline(mode, "前後。")
                self.window.set_sentence_nesting(True)
                self.window.view.title_edit.setCursorPosition(1)
                self.input_method(commit="一。二。続き")
                chain = self.chain(outline, first)
                self.assertEqual([text for _, text in chain], ["前一。", "二。", "続き後。"])
                self.assertEqual(self.window.view.edit_id, chain[-1][0])
                self.assertEqual(self.window.view.title_edit.cursorPosition(), units("続き"))

    def test_partial_commit_waits_for_remaining_preedit_and_tracks_replacement(self):
        for mode in ("horizontal", "vertical"):
            for replacement in (False, True):
                with self.subTest(mode=mode, replacement=replacement):
                    outline, first, _ = self.open_outline(mode, "先後")
                    self.window.set_sentence_nesting(True)
                    self.window.view.title_edit.setCursorPosition(1)
                    self.input_method("一。二")
                    self.input_method("二", "一。")
                    self.assertTrue(self.window.view.composing)
                    self.assertEqual(outline.nodes[first].text, "先一。後")
                    self.assertEqual(len(outline.nodes), 1)
                    if replacement:
                        self.input_method(commit="修正", replacement_start=-2, replacement_length=2)
                        self.assertEqual(outline.nodes[first].text, "先修正後")
                        self.assertEqual(len(outline.nodes), 1)
                    else:
                        self.input_method(commit="二。")
                        self.assertEqual([text for _, text in self.chain(outline, first)], ["先一。", "二。", "後"])
                        self.assertEqual(self.window.view.title_edit.cursorPosition(), 0)

    def test_mode_is_file_specific_and_survives_appearance_changes_and_reload(self):
        outline, first, store = self.open_outline("horizontal", "元の原稿。")
        before = outline.to_dict()["nodes"]
        self.window.set_sentence_nesting(True)
        self.window.set_font_size(28)
        self.window.set_writing_mode("vertical")
        self.assertTrue(outline.sentence_nesting)
        self.assertEqual(outline.to_dict()["nodes"], before)
        self.assertTrue(self.window.save())
        second = Outline()
        second.appearance = {"font_size": 14, "writing_mode": "vertical"}
        second_store = AtomicStore(self.directory / "second.json")
        second_store.save(second)
        self.window.open_path(second_store.path)
        self.app.processEvents()
        self.assertFalse(self.window.outline.sentence_nesting)
        self.assertFalse(self.window.sentence_button.isChecked())
        self.assertFalse(self.window.sentence_action.isChecked())
        self.window.set_font_size(16)
        self.window.set_writing_mode("horizontal")
        self.assertFalse(self.window.outline.sentence_nesting)
        self.window.tabs.setCurrentIndex(0)
        self.app.processEvents()
        self.assertIs(self.window.outline, outline)
        self.assertTrue(self.window.sentence_button.isChecked())
        self.assertTrue(self.window.sentence_action.isChecked())
        self.assertTrue(store.load().sentence_nesting)
        self.assertFalse(second_store.load().sentence_nesting)
        self.close_window()
        self.window = MainWindow(store.load(), store)
        self.window.show()
        self.app.processEvents()
        self.assertTrue(self.window.outline.sentence_nesting)
        self.assertTrue(self.window.sentence_button.isChecked())
        self.assertTrue(self.window.sentence_action.isChecked())
        self.assertEqual(self.window.outline.to_dict()["nodes"], before)


if __name__ == "__main__":
    unittest.main()
