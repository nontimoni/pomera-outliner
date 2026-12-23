"""Horizontal edits repaint their affected rows without stale backing pixels."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, QObject, QRect, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtWidgets import QApplication
from PyQt5.QtTest import QTest

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore
from pomera.vertical import VerticalLayout


class PaintProbe(QObject):
    def __init__(self, widget):
        super().__init__(widget)
        self.regions = []
        widget.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Paint:
            self.regions.append(event.region())
        return False


class HorizontalRenderingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "短い本文")
        self.outline.set_note(self.first, "補足")
        self.second = self.outline.add_after(self.first, "別の項目")
        self.third = self.outline.add_after(self.second, "もう一つの項目")
        self.outline.appearance = {"font_size": 16, "writing_mode": "horizontal"}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.window.view.begin_edit(self.first)
        self.flash_time = self.app.cursorFlashTime()
        self.app.setCursorFlashTime(0)

    @property
    def view(self):
        return self.window.view

    def tearDown(self):
        for editor in (self.view.title_edit, self.view.note_edit):
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.app.setCursorFlashTime(self.flash_time)
        self.temp.cleanup()

    def test_stationary_preedit_and_commit_do_not_repaint_other_rows(self):
        for wrapped in (False, True):
            self.window.set_wrap_lines(wrapped)
            for field in ("text", "note"):
                with self.subTest(wrapped=wrapped, field=field):
                    self.view.begin_edit(self.first, field)
                    editor = self.view.title_edit if field == "text" else self.view.note_edit
                    editor.insert("追")  # Settle the saved/dirty tab-label change.
                    self.app.processEvents()
                    probe = PaintProbe(self.view.viewport())
                    unrelated = QRect(0, self.view.offsets[1] - self.view.verticalScrollBar().value() + 2,
                                      self.view.viewport().width(), self.view.title_height).intersected(self.view.viewport().rect())
                    self.assertFalse(unrelated.isEmpty())
                    geometry = editor.geometry()
                    for preedit in ("か", "き", "く", ""):
                        probe.regions.clear()
                        self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
                        self.app.processEvents()
                        self.assertEqual(editor.geometry(), geometry)
                        self.assertFalse(any(region.intersects(unrelated) for region in probe.regions),
                                         [region.boundingRect().getRect() for region in probe.regions])
                    probe.regions.clear()
                    event = QInputMethodEvent()
                    event.setCommitString("書")
                    self.app.sendEvent(editor, event)
                    self.app.processEvents()
                    self.assertEqual(editor.geometry(), geometry)
                    self.assertFalse(any(region.intersects(unrelated) for region in probe.regions))
                    self.view.viewport().removeEventFilter(probe)

    def test_partial_paint_only_lays_out_rows_intersecting_damage(self):
        self.app.processEvents()
        top = self.view.offsets[1] - self.view.verticalScrollBar().value()
        damage = QRect(0, top + 1, self.view.viewport().width(), self.view.offsets[2] - self.view.offsets[1] - 2)
        with patch.object(self.view, "field_document", wraps=self.view.field_document) as document:
            self.view.viewport().repaint(damage)
        self.assertTrue(document.call_args_list)
        self.assertEqual({call.args[0] for call in document.call_args_list}, {self.second})

    def test_unwrapped_typing_uses_live_layout_and_refreshes_inactive_copy_on_departure(self):
        self.window.set_wrap_lines(False)
        self.view.begin_edit(self.first)
        with patch.object(self.view, "field_document", wraps=self.view.field_document) as document:
            self.view.title_edit.insert("追記")
            self.app.processEvents()
            self.assertNotIn((self.first, "text"), [call.args for call in document.call_args_list])
        updated = self.view.title_edit.text()
        self.assertIn("追記", updated)
        self.view.begin_edit(self.second)
        self.assertEqual(self.view.field_document(self.first, "text").toPlainText(), updated)

    def test_arrow_item_movement_keeps_unrelated_row_and_page_stationary(self):
        self.outline.set_note(self.first, "")
        for wrapped in (False, True):
            with self.subTest(wrapped=wrapped):
                self.window.set_wrap_lines(wrapped)
                self.view.rebuild(self.first, cursor=1)
                self.view.verticalScrollBar().setValue(0)
                self.app.processEvents()
                self.assertEqual(self.view.node_height(self.first), self.view.node_height(self.second))
                offsets = list(self.view.offsets)
                scroll = (self.view.horizontalScrollBar().value(), self.view.verticalScrollBar().value())
                unrelated = QRect(0, self.view.offsets[2] + 2,
                                  self.view.viewport().width(), self.view.node_height(self.third) - 4)
                self.assertTrue(self.view.viewport().rect().contains(unrelated))
                probe = PaintProbe(self.view.viewport())
                try:
                    for key, selected in ((Qt.Key_Down, self.second), (Qt.Key_Up, self.first),
                                          (Qt.Key_Down, self.second), (Qt.Key_Up, self.first)):
                        probe.regions.clear()
                        QTest.keyClick(self.view.title_edit, key)
                        self.app.processEvents()
                        self.assertEqual(self.view.edit_id, selected)
                        self.assertEqual(self.view.offsets, offsets)
                        self.assertEqual((self.view.horizontalScrollBar().value(),
                                          self.view.verticalScrollBar().value()), scroll)
                        self.assertFalse(any(region.intersects(unrelated) for region in probe.regions),
                                         [region.boundingRect().getRect() for region in probe.regions])
                finally:
                    self.view.viewport().removeEventFilter(probe)

    def test_item_movement_partial_pixels_match_full_repaint(self):
        self.window.theme = "black"
        self.window.apply_theme()
        for wrapped in (False, True):
            for field in ("text", "note"):
                with self.subTest(wrapped=wrapped, field=field):
                    self.window.set_wrap_lines(wrapped)
                    self.outline.set_text(self.first, "最初の本文")
                    self.outline.set_text(self.second, "次の本文")
                    self.outline.set_note(self.first, "最初の補足")
                    self.outline.set_note(self.second, "次の補足")
                    if not wrapped:
                        # Leaving a horizontally scrolled field must restore
                        # its static text at the same saved scroll position.
                        getattr(self.outline, "set_" + field)(self.first, "長い文章" * 100)
                        getattr(self.outline, "set_" + field)(self.second, "別の長文" * 100)
                    self.view.rebuild(self.first, field=field, cursor=0)
                    self.app.processEvents()
                    editor = self.view.title_edit if field == "text" else self.view.note_edit
                    if not wrapped:
                        editor.setCursorPosition(len(editor.text()))
                        self.app.processEvents()
                        self.assertGreater(editor.horizontalScrollBar().value(), 0)
                    for selected, key in ((self.second, Qt.Key_Down), (self.first, Qt.Key_Up)):
                        if field == "text":
                            QTest.keyClick(self.view.title_edit, key)
                        else:
                            self.view.begin_edit(selected, field, cursor=len(getattr(self.outline.nodes[selected], field)))
                        self.app.processEvents()
                        self.assertEqual(self.view.edit_id, selected)
                        partial = self.window.screen().grabWindow(self.window.winId()).toImage()
                        self.assertFalse(partial.isNull())
                        self.view.viewport().update()
                        self.view.title_edit.viewport().update()
                        self.view.note_edit.viewport().update()
                        self.app.processEvents()
                        full = self.window.screen().grabWindow(self.window.winId()).toImage()
                        self.assertEqual(partial, full)

    def test_partial_paint_matches_full_after_preedit_growth_scroll_and_cancel(self):
        for wrapped in (False, True):
            self.window.set_wrap_lines(wrapped)
            for field in ("text", "note"):
                self.view.begin_edit(self.first, field)
                editor = self.view.title_edit if field == "text" else self.view.note_edit
                editor.insert("追")
                self.app.processEvents()
                for preedit in ("か", "あ" * 90, "あ" * 400, "短", ""):
                    with self.subTest(wrapped=wrapped, field=field, preedit_length=len(preedit)):
                        self.app.sendEvent(editor, QInputMethodEvent(preedit, []))
                        self.app.processEvents()
                        # Read existing pixels; QWidget.grab() would itself
                        # force the repaint whose absence is being tested.
                        partial = self.window.screen().grabWindow(self.window.winId()).toImage()
                        self.assertFalse(partial.isNull())
                        self.view.viewport().update()
                        editor.viewport().update()
                        self.app.processEvents()
                        full = self.window.screen().grabWindow(self.window.winId()).toImage()
                        self.assertEqual(partial, full)

    def test_scroll_range_clamp_positions_editor_only_after_final_range(self):
        self.outline.set_text(self.first, "長い本文" * 500)
        self.window.set_wrap_lines(True)
        self.view.begin_edit(self.first)
        self.app.processEvents()
        self.assertGreater(self.view.verticalScrollBar().value(), 0)
        # Simulate the measured result of a shortened row while the old page
        # position is still beyond its new maximum.
        self.outline.set_text(self.first, "短文")
        self.view.loading = True
        self.view.title_edit.setText("短文")
        self.view.loading = False
        with patch.object(self.view, "position_editor", wraps=self.view.position_editor) as position:
            self.view.recalculate_offsets()
        self.assertEqual(position.call_count, 1)
        self.assertLessEqual(self.view.verticalScrollBar().value(), self.view.verticalScrollBar().maximum())

    def test_item_step_does_not_paint_or_hit_the_hidden_previous_item(self):
        for wrapped in (False, True):
            for font_size in (14, 24, 36):
                with self.subTest(wrapped=wrapped, font_size=font_size):
                    self.window.set_wrap_lines(wrapped)
                    self.window.set_font_size(font_size)
                    self.view.begin_edit(self.first, cursor=1)
                    # Tab+Down pins the next item and hides the first one.
                    self.view.verticalScrollBar().setValue(0)
                    self.app.processEvents()
                    QTest.keyPress(self.view.title_edit, Qt.Key_Tab)
                    QTest.keyClick(self.view.title_edit, Qt.Key_Down)
                    QTest.keyRelease(self.view.title_edit, Qt.Key_Tab)
                    self.assertEqual(self.view.verticalScrollBar().value(), self.view.offsets[1] - 16)
                    self.assertEqual(self.view.edit_id, self.second)
                    with patch.object(self.view, "field_document", wraps=self.view.field_document) as document:
                        self.view.viewport().repaint()
                    self.assertNotIn(self.first, {call.args[0] for call in document.call_args_list})
                    self.assertFalse(any(not marker.isHidden() and marker.key[0] == self.first
                                         for marker in self.view._overflow_indicators))
                    # Nothing from the previous item should remain in the
                    # top margin (allow the page continuation marker at x=4).
                    self.app.processEvents()
                    image = self.window.screen().grabWindow(self.window.winId()).toImage()
                    origin = self.view.viewport().mapTo(self.window, self.view.viewport().rect().topLeft())
                    expected = self.window.colors["background"]
                    for y in range(16):
                        for x in range(28, self.view.viewport().width() - 28, 5):
                            self.assertEqual(image.pixelColor(origin.x() + x, origin.y() + y).name(), expected)
                    selected = self.view.edit_id
                    QTest.mouseClick(self.view.viewport(), Qt.LeftButton, pos=QRect(40, 1, 2, 2).center())
                    self.assertEqual(self.view.edit_id, selected)

    def test_item_pitch_matches_vertical_without_changing_native_wrapped_line_pitch(self):
        self.outline.set_note(self.first, "")
        for size in (12, 16, 24, 36):
            self.window.set_font_size(size)
            self.view.rebuild(self.first, cursor=0)
            expected = VerticalLayout("短い本文", self.view.font_body).width + 14
            self.assertEqual(self.view.offsets[1] - self.view.offsets[0], expected)
            self.outline.set_text(self.first, "長い文章" * 100)
            self.window.set_wrap_lines(True)
            self.view.rebuild(self.first, cursor=0)
            layout = self.view.title_edit.document().firstBlock().layout()
            self.assertGreater(layout.lineCount(), 1)
            # No extra inter-item gap is injected into wrapped display lines.
            self.assertLess(layout.lineAt(1).y() - layout.lineAt(0).y(), expected - 14)
            self.outline.set_text(self.first, "短い本文")
            self.window.set_wrap_lines(False)


if __name__ == "__main__":
    unittest.main()
