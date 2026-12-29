"""Horizontal IME input should only update the geometry it changes."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent, QKeyEvent
from PyQt5.QtTest import QSignalSpy
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class HorizontalTypingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "本文")
        self.outline.set_note(self.first, "補足")
        self.second = self.outline.add_after(self.first, "別の項目" * 60)
        self.outline.appearance = {"font_size": 16, "writing_mode": "horizontal"}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def test_stationary_ime_skips_reposition_and_visible_item_scans(self):
        for wrapped in (False, True):
            self.window.set_wrap_lines(wrapped)
            view = self.window.view
            for field in ("text", "note"):
                with self.subTest(wrapped=wrapped, field=field):
                    view.begin_edit(self.first, field)
                    editor = view.title_edit if field == "text" else view.note_edit
                    editor.insert("追")
                    self.app.processEvents()
                    original = editor.text()
                    node = self.outline.nodes[self.first]
                    with patch.object(view, "position_editor", wraps=view.position_editor) as position, \
                            patch.object(view, "item_scroll_maximum", wraps=view.item_scroll_maximum) as maximum:
                        for preedit in ("か", "かな", "仮名"):
                            self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
                            self.app.processEvents()
                            self.assertEqual(getattr(node, field), original)
                        event = QInputMethodEvent()
                        event.setCommitString("仮名")
                        self.app.sendEvent(editor, event)
                        self.assertEqual(getattr(node, field), original + "仮名")
                        self.app.processEvents()
                        position.assert_not_called()
                        self.assertNotIn((self.second, "text"), [call.args for call in maximum.call_args_list])

    def test_preedit_crosses_field_edge_then_cancels(self):
        self.window.set_wrap_lines(False)
        view = self.window.view
        view.begin_edit(self.first)
        editor = view.title_edit
        self.app.processEvents()

        def markers():
            return {m.key for m in view._overflow_indicators if not m.isHidden()}

        original = markers()
        self.assertIn((self.second, "text", "right"), original)
        self.app.sendEvent(editor, QInputMethodEvent("仮" * 120, []))
        self.assertIn((self.first, "text", "left"), markers())
        self.app.processEvents()
        with patch.object(view, "update_overflow_indicators", wraps=view.update_overflow_indicators) as scan:
            self.app.sendEvent(editor, QInputMethodEvent("仮" * 121, []))
            self.app.processEvents()
            scan.assert_not_called()
        self.app.sendEvent(editor, QInputMethodEvent())
        self.assertEqual(markers(), original)
        self.app.processEvents()
        self.assertEqual(markers(), original)
        self.assertEqual(self.outline.nodes[self.first].text, "本文")

    def test_wrapping_uses_native_geometry_and_keeps_note_below_title(self):
        self.window.set_wrap_lines(True)
        view = self.window.view
        view.begin_edit(self.first)
        editor = view.title_edit
        self.app.processEvents()
        old_top = view.offsets[view.row_lookup[self.second]]
        with patch.object(view, "field_document", wraps=view.field_document) as mirror:
            editor.insert("長い本文。" * 100)
            self.app.processEvents()
            self.assertNotIn((self.first, "text"), [c.args for c in mirror.call_args_list])
            self.assertGreater(view.offsets[view.row_lookup[self.second]], old_top)
            self.assertGreater(view.note_edit.y(), editor.geometry().bottom())
            self.assertEqual(editor.verticalScrollBar().maximum(), 0)
        before = list(view.offsets)
        self.app.sendEvent(editor, QInputMethodEvent("かな" * 50, []))
        self.assertGreater(view.offsets[view.row_lookup[self.second]], before[view.row_lookup[self.second]])
        self.app.sendEvent(editor, QInputMethodEvent())
        self.assertEqual(view.offsets, before)
        view.begin_edit(self.first, "note")
        self.app.processEvents()
        self.assertEqual(view.offsets, before)

    def test_note_commit_published_once_and_pending_save_restarted(self):
        view = self.window.view
        view.begin_edit(self.first, "note")
        editor = view.note_edit
        self.window.dirty = False
        self.window.update_status()
        self.window.timer.stop()
        with patch.object(view, "edited", wraps=view.edited) as publish, \
                patch.object(self.window, "document_name", wraps=self.window.document_name) as name:
            self.app.sendEvent(editor, QInputMethodEvent("か", []))
            publish.assert_not_called()
            self.assertFalse(self.window.timer.isActive())
            event = QInputMethodEvent()
            event.setCommitString("仮")
            self.app.sendEvent(editor, event)
            publish.assert_called_once_with("note", "補足仮")
            self.assertTrue(self.window.dirty)
            self.assertTrue(self.window.timer.isActive())
            self.window.timer.stop()
            name.reset_mock()
            editor.insert("名")
            name.assert_not_called()
            self.assertTrue(self.window.timer.isActive())
            self.assertEqual(self.outline.nodes[self.first].note, "補足仮名")

    def test_selection_and_replacement_edits_reach_the_model(self):
        view = self.window.view
        view.begin_edit(self.first)
        editor = view.title_edit
        changes = QSignalSpy(editor.textEdited)
        editor.setSelection(0, 1)
        self.app.sendEvent(editor, QInputMethodEvent("ほ", []))
        self.assertEqual(self.outline.nodes[self.first].text, editor.text())
        event = QInputMethodEvent()
        event.setCommitString("新")
        self.app.sendEvent(editor, event)
        self.assertEqual(self.outline.nodes[self.first].text, "新文")
        replacement = QInputMethodEvent()
        replacement.setCommitString("", -1, 1)
        self.app.sendEvent(editor, replacement)
        self.assertEqual(self.outline.nodes[self.first].text, "文")
        self.assertEqual(changes[-1][0], "文")

    def test_queued_typing_keeps_the_live_preedit_and_every_commit_in_order(self):
        for wrap in (False, True):
            self.window.set_wrap_lines(wrap)
            view = self.window.view
            view.begin_edit(self.first)
            editor = view.title_edit
            expected = editor.text()
            for i in range(24):
                # No intervening paints or sleeps within a burst. The next
                # event loop pass must show the latest pending composition.
                letter = chr(ord("a") + i)
                self.app.postEvent(editor, QKeyEvent(QEvent.KeyPress, Qt.Key_A + i, Qt.NoModifier, letter))
                for preedit in ("k", "か", "かn", "かな", "仮名"):
                    self.app.postEvent(editor, QInputMethodEvent(preedit, []))
                self.app.processEvents()
                expected += letter
                self.assertEqual(editor.textCursor().block().layout().preeditAreaText(), "仮名")
                self.assertEqual(self.outline.nodes[self.first].text, expected)
                self.assertTrue(view.viewport().rect().intersects(editor.cursorRect().translated(editor.pos())))
                commit = QInputMethodEvent()
                commit.setCommitString("仮名")
                self.app.postEvent(editor, commit)
                expected += "仮名"
            self.app.processEvents()
            self.assertEqual(editor.text(), expected)
            self.assertEqual(self.outline.nodes[self.first].text, expected)
            self.assertFalse(view.composing)


if __name__ == "__main__":
    unittest.main()
