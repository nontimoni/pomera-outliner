"""A text change must not scroll using an obsolete document extent."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, QRect, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QSignalSpy, QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class PaintProbe(QObject):
    def __init__(self, widget):
        super().__init__(widget)
        self.regions = []
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Paint:
            self.regions.append(event.region())
        return False


class InputScrollStabilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        outline = Outline()
        outline.appearance = {"font_size": 16, "writing_mode": "vertical"}
        outline.set_text(outline.selected_id, "あ" * 60)
        outline.set_note(outline.selected_id, "補足" * 60)
        self.window = MainWindow(outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.window.timer.stop()
        self.view = self.window.view

    def tearDown(self):
        for editor in (self.view.title_edit, self.view.note_edit):
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def test_each_character_scrolls_locally_without_resizing_or_global_pan(self):
        # A shorter note would otherwise keep a larger scroll range available
        # and mask the intermediate clamp at the previous document maximum.
        node = self.window.outline.nodes[self.view.edit_id]
        node.note = ""
        self.view.rebuild()
        editor = self.view.title_edit
        for _ in range(4):
            changes = QSignalSpy(self.view.verticalScrollBar().valueChanged)
            geometry = editor.geometry()
            before = self.view.item_scroll()
            positions = []
            original = editor.set_content_view
            def position(*args):
                original(*args)
                positions.append((editor.geometry(), self.view.item_scroll()))
            with patch.object(editor, "set_content_view", side_effect=position):
                editor.insert("あ")
            self.app.processEvents()
            self.assertEqual(len(changes), 0, list(changes))
            self.assertEqual(editor.geometry(), geometry)
            self.assertEqual(self.view.item_scroll() - before, editor._layout().cell_height)
            self.assertEqual(positions, [(geometry, self.view.item_scroll())])
            self.assertTrue(self.view.viewport().rect().contains(
                editor.caret_rect().translated(editor.pos())))

    def test_cursor_notifications_only_expose_updated_layout_for_title_and_note(self):
        for field in ("text", "note"):
            self.view.begin_edit(self.view.edit_id, field)
            editor = self.view.title_edit if field == "text" else self.view.note_edit
            snapshots = []
            def snapshot():
                layouts = self.view.title_layouts if field == "text" else self.view.note_layouts
                snapshots.append((editor.text(), layouts[self.view.edit_id].text))
            editor.cursorPositionChanged.connect(snapshot)
            editor.insert("追記")
            editor.cursorPositionChanged.disconnect(snapshot)
            self.assertTrue(snapshots)
            self.assertTrue(all(text == layout for text, layout in snapshots), snapshots)

    def test_preedit_and_commit_each_publish_one_final_layout(self):
        editor = self.view.title_edit
        original = editor.text()
        for text in ("k", "か", "かき", "書き"):
            changes = QSignalSpy(editor.layoutChanged)
            self.app.sendEvent(editor, QInputMethodEvent(text, []))
            self.assertEqual(len(changes), 1)
            self.assertEqual(editor.text(), original)
        changes = QSignalSpy(editor.layoutChanged)
        event = QInputMethodEvent()
        event.setCommitString("書き")
        self.app.sendEvent(editor, event)
        self.assertEqual(len(changes), 1)
        self.assertEqual(editor.text(), original + "書き")
        self.assertEqual(self.view.title_layouts[self.view.edit_id].text, editor.text())

    def test_cursor_only_movement_still_notifies_immediately(self):
        editor = self.view.title_edit
        position = editor.cursorPosition()
        changes = QSignalSpy(editor.cursorPositionChanged)
        QTest.keyClick(editor, Qt.Key_Up)
        self.assertEqual(len(changes), 1)
        self.assertEqual(editor.cursorPosition(), position - 1)

    def test_ime_only_publishes_final_editor_geometry_and_candidate_position(self):
        self.window.outline.nodes[self.view.edit_id].note = ""
        self.view.rebuild()
        editor = self.view.title_edit
        input_method = self.app.inputMethod()
        for preedit in ("k", "か", "かk", "かき", "書き", "書", ""):
            with self.subTest(preedit=preedit):
                geometries, positions = [], []
                original = editor.set_content_view
                def record_geometry(*args):
                    original(*args)
                    geometries.append(editor.geometry().getRect())
                def record_position(*args):
                    positions.append(editor.caret_rect().translated(editor.pos()).getRect())
                with patch.object(editor, "set_content_view", side_effect=record_geometry), \
                        patch.object(input_method, "update", side_effect=record_position):
                    self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
                self.assertEqual(len(geometries), 1, geometries)
                self.assertEqual(geometries[0], editor.geometry().getRect())
                self.assertEqual(positions, [editor.caret_rect().translated(editor.pos()).getRect()])

    def test_stationary_typing_does_not_repaint_unrelated_columns(self):
        node = self.window.outline.nodes[self.view.edit_id]
        node.text, node.note = "短文", ""
        self.view.rebuild()
        editor = self.view.title_edit
        editor.insert("追")  # Settle the saved -> dirty status transition first.
        self.app.processEvents()
        probe = PaintProbe(self.view.viewport())
        unrelated = QRect(0, 0, 200, self.view.viewport().height())
        for preedit in ("か", "き", "く", ""):
            probe.regions.clear()
            self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
            self.app.processEvents()
            self.assertFalse(any(region.intersects(unrelated) for region in probe.regions),
                             [region.boundingRect().getRect() for region in probe.regions])
        probe.regions.clear()
        editor.insert("文")
        self.app.processEvents()
        self.assertFalse(any(region.intersects(unrelated) for region in probe.regions))

    def test_partial_paint_matches_full_paint_after_growth_scroll_and_cancel(self):
        node = self.window.outline.nodes[self.view.edit_id]
        node.text, node.note = "短文", "補足"
        self.view.rebuild()
        self.app.processEvents()
        for field in ("text", "note"):
            self.view.begin_edit(self.view.edit_id, field)
            editor = self.view.title_edit if field == "text" else self.view.note_edit
            editor._blink.stop()
            for text in ("か", "あ" * 10, "あ" * 60, "列\n次", "短", ""):
                with self.subTest(field=field, preedit=text):
                    self.app.sendEvent(editor, QInputMethodEvent(text, []))
                    self.app.processEvents()
                    # grabWindow reads the backing store without asking the
                    # widget to repaint (unlike QWidget.grab/render).
                    partial = self.window.screen().grabWindow(self.window.winId()).toImage()
                    self.assertFalse(partial.isNull())
                    self.view.viewport().update()
                    editor.update()
                    self.app.processEvents()
                    full = self.window.screen().grabWindow(self.window.winId()).toImage()
                    self.assertEqual(partial, full)


if __name__ == "__main__":
    unittest.main()
