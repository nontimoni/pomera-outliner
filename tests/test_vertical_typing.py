"""Vertical typing only needs to revisit other columns when the page changes."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtGui import QInputMethodEvent, QPainter, QRegion
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.plain_vertical import PlainVerticalEditor
from pomera.storage import AtomicStore
from pomera.vertical import VerticalEditor, VerticalLayout


class PaintRecorder(QObject):
    def eventFilter(self, watched, event):
        if event.type() == QEvent.Paint:
            self.region |= event.region()
        return False


class VerticalTypingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "本文")
        self.outline.set_note(self.first, "補足")
        self.second = self.outline.add_after(self.first, "次の項目" * 20)
        self.outline.appearance = {"font_size": 14, "writing_mode": "vertical"}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(1024, 600)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def markers(self):
        return {m.key for m in self.window.view._overflow_indicators if not m.isHidden()}

    def test_stationary_composition_and_commit_skip_other_columns(self):
        for wrapped in (False, True):
            self.window.set_wrap_lines(wrapped)
            view = self.window.view
            for field in ("text", "note"):
                with self.subTest(wrapped=wrapped, field=field):
                    view.begin_edit(self.first, field)
                    editor = view.title_edit if field == "text" else view.note_edit
                    self.app.processEvents()
                    original = editor.text()
                    with patch.object(view, "update_overflow_indicators", wraps=view.update_overflow_indicators) as scan:
                        for text in ("か", "かな", "仮名", ""):
                            self.app.sendEvent(editor, QInputMethodEvent(text, []))
                            self.app.processEvents()
                            self.assertEqual(editor.text(), original)
                        event = QInputMethodEvent()
                        event.setCommitString("仮名")
                        self.app.sendEvent(editor, event)
                        self.app.processEvents()
                        scan.assert_not_called()
                    self.assertEqual(getattr(self.outline.nodes[self.first], field), original + "仮名")

    def test_preedit_scroll_and_cancel_only_change_active_arrows(self):
        self.window.set_wrap_lines(False)
        view = self.window.view
        view.begin_edit(self.first)
        editor = view.title_edit
        self.app.processEvents()
        original = self.markers()
        self.assertIn((self.second, "text", "down"), original)
        for length in (60, 61, 62, 0):
            self.app.sendEvent(editor, QInputMethodEvent("あ" * length, []))
            self.app.processEvents()
            expected = original | {(self.first, "text", "up")} if length else original
            self.assertEqual(self.markers(), expected)
            self.assertEqual(view.item_scroll() > 0, bool(length))
            self.assertTrue(view.viewport().rect().contains(editor.caret_rect().translated(editor.pos())))
        self.assertEqual(self.outline.nodes[self.first].text, "本文")

    def test_partial_paints_cover_all_changed_pixels_including_wrap_and_cancel(self):
        for factory in (VerticalEditor, PlainVerticalEditor):
            editor = factory()
            self.addCleanup(editor.deleteLater)
            metrics = VerticalLayout("", editor.font())
            editor.wrap_height = metrics.cell_height * 8 + 10
            editor.resize(metrics.column_width * 10 + 8, editor.wrap_height)
            original = "春の海。" * 16
            editor.setText(original)
            editor.setCursorPosition(len(original))
            recorder = PaintRecorder(editor)
            recorder.region = QRegion()
            editor.installEventFilter(recorder)
            editor.show()
            editor.activateWindow()
            editor.setFocus()
            self.app.processEvents()
            previous = editor.grab().toImage()
            for action in ("k", "かな", "仮名", "", "commit", "erase", "middle"):
                with self.subTest(editor=factory.__name__, action=action):
                    recorder.region = QRegion()
                    event = QInputMethodEvent()
                    if action == "erase":
                        QTest.keyClick(editor, Qt.Key_Backspace)
                    else:
                        if action == "commit":
                            event.setCommitString("仮名")
                        elif action == "middle":
                            editor.setCursorPosition(4)
                            event.setCommitString("中")
                        else:
                            event = QInputMethodEvent(action, [])
                        self.app.sendEvent(editor, event)
                    self.app.processEvents()
                    damage = QRegion(recorder.region)
                    if action in ("k", "かな", "仮名", "", "commit"):
                        self.assertLess(damage.boundingRect().width(), editor.width())
                    current = editor.grab().toImage()
                    painter = QPainter(previous)
                    painter.setClipRegion(damage)
                    painter.drawImage(0, 0, current)
                    painter.end()
                    self.assertEqual(previous, current)
                    previous = current
            editor.close()


if __name__ == "__main__":
    unittest.main()
