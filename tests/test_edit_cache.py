"""Horizontal text layout reuse across editing, IME and document changes."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QTextBlock
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QPlainTextEdit

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.wrapped_view import WrappedEditor


class EditCacheTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def show(self, widget):
        widget.show()
        widget.activateWindow()
        self.app.processEvents()
        self.addCleanup(self.close_widget, widget)

    def close_widget(self, widget):
        widget.close()
        widget.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)

    def cached_blocks(self, editor):
        doc = editor.document()
        return [i for i in range(doc.blockCount()) if doc.findBlockByNumber(i).layout().cacheEnabled()]

    def test_long_manuscript_only_touches_departing_and_current_blocks(self):
        editor = WrappedEditor()
        editor.setText("文章\n" * 5000)
        self.show(editor)
        touched = []
        layout = QTextBlock.layout

        def trace(block):
            touched.append(block.blockNumber())
            return layout(block)

        with patch.object(QTextBlock, "layout", trace):
            editor.setCursorPosition(12000)
            editor.insert("文")
            self.app.processEvents()
        self.assertEqual(set(touched), {0, 4000})
        self.assertEqual(self.cached_blocks(editor), [4000])
        editor.clearFocus()
        self.assertEqual(self.cached_blocks(editor), [])
        editor.setFocus()
        self.assertEqual(self.cached_blocks(editor), [4000])

    def test_block_split_merge_undo_and_whole_text_replacement(self):
        editor = WrappedEditor()
        editor.setText("前後")
        editor.setUndoRedoEnabled(True)
        self.show(editor)
        editor.setCursorPosition(1)
        editor.insert("\n")
        self.assertEqual(self.cached_blocks(editor), [1])
        QTest.keyClick(editor, Qt.Key_Backspace)
        self.assertEqual(self.cached_blocks(editor), [0])
        editor.undo()
        self.assertEqual(self.cached_blocks(editor), [1])
        editor.setText("置換")
        self.assertEqual(self.cached_blocks(editor), [0])
        editor.setText("同じ位置")
        self.assertEqual(self.cached_blocks(editor), [0])

    def test_title_note_and_shared_plain_document_on_rotation(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        outline = Outline()
        outline.appearance = dict(font_size=16, writing_mode="horizontal")
        window = MainWindow(outline, AtomicStore(Path(tmp.name) / "outline.json"))
        self.show(window)
        title, note = window.view.title_edit, window.view.note_edit
        self.assertEqual(self.cached_blocks(title), [0])
        window.view.begin_edit(outline.selected_id, "note")
        note.insert("前\n後")
        self.assertEqual(self.cached_blocks(title), [])
        self.assertEqual(self.cached_blocks(note), [1])
        window.plain_actions[1].trigger()
        self.app.processEvents()
        window.view.editor.insert("朝\n昼")
        self.assertEqual(self.cached_blocks(window.view.editor), [1])
        for expected in ([], [1]):
            QTest.keyClick(window.view.editor, Qt.Key_F4)
            self.app.sendPostedEvents(None, QEvent.DeferredDelete)
            self.app.processEvents()
            self.assertEqual(self.cached_blocks(window.view.editor), expected)
            self.assertEqual(window.view.editor.text(), "朝\n昼")

    def test_ime_caret_and_pixels_match_uncached_qt(self):
        class UncachedEditor(WrappedEditor):
            def _cache_current_block(self):
                pass

        def frames(editor, wrap):
            editor.resize(360, 180)
            editor.setLineWrapMode(wrap)
            editor.setText("長い文" * 32 + "か\u3099😀終")
            self.show(editor)
            editor.setCursorPosition(editor.document().characterCount() - 2)
            result = []
            for preedit, commit in (("かな", ""), ("仮名", ""), ("", ""), ("よみ", ""), ("", "読み")):
                event = QInputMethodEvent(preedit, [])
                event.setCommitString(commit)
                self.app.sendEvent(editor, event)
                self.app.processEvents()
                result.append((editor.text(), editor.cursorRect(), editor.viewport().grab().toImage()))
            editor.hide()
            return result

        for wrap in (QPlainTextEdit.NoWrap, QPlainTextEdit.WidgetWidth):
            with self.subTest(wrap=wrap):
                self.assertEqual(frames(WrappedEditor(), wrap), frames(UncachedEditor(), wrap))


if __name__ == "__main__":
    unittest.main()
