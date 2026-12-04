"""Global vertical panning alongside local offsets and caret following."""
import os
from pathlib import Path
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PyQt5.QtCore import QEvent, Qt
from PyQt5.QtGui import QInputMethodEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication

from pomera.app import MainWindow
from pomera.model import Outline
from pomera.storage import AtomicStore


class VerticalGlobalScrollEdgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.outline = Outline()
        self.first = self.outline.selected_id
        self.outline.set_text(self.first, "あいうえお" * 30)
        self.outline.appearance = {"writing_mode": "vertical", "font_size": 16}
        self.window = MainWindow(self.outline, AtomicStore(Path(self.temp.name) / "outline.json"))
        self.window.resize(800, 440)
        self.window.show()
        self.app.processEvents()
        self.view.begin_edit(self.first, cursor=0)

    @property
    def view(self):
        return self.window.view

    @property
    def editor(self):
        return self.view.title_edit if self.view.edit_field == "text" else self.view.note_edit

    def tearDown(self):
        for editor in (self.view.title_edit, self.view.note_edit):
            self.app.sendEvent(editor, QInputMethodEvent())
        self.window.timer.stop()
        self.window.dirty = False
        self.window.close()
        self.window.deleteLater()
        self.app.sendPostedEvents(None, QEvent.DeferredDelete)
        self.temp.cleanup()

    def key(self, key, mods=Qt.NoModifier):
        QTest.keyClick(self.editor, key, mods)
        self.app.processEvents()

    def tab_arrow(self, key):
        QTest.keyPress(self.editor, Qt.Key_Tab)
        self.key(key)
        QTest.keyRelease(self.editor, Qt.Key_Tab)
        self.app.processEvents()

    def test_local_end_has_no_extra_global_blank_page_and_start_restores_range(self):
        self.tab_arrow(Qt.Key_Down)
        offset = self.view.item_scroll()
        self.assertGreater(offset, 0)
        self.assertEqual(offset, self.view.item_scroll_maximum())
        bar = self.view.verticalScrollBar()
        self.assertEqual(bar.maximum(), 0)
        before = self.outline.to_dict()
        for _ in range(4):
            self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertEqual(bar.value(), 0)
        self.assertEqual(self.view.item_scroll(), offset)
        self.assertEqual(self.outline.to_dict(), before)
        self.tab_arrow(Qt.Key_Up)
        self.assertEqual(self.view.item_scroll(), 0)
        self.assertGreater(bar.maximum(), self.view.viewport().height())
        self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertGreater(bar.value(), 0)

    def test_visible_caret_movement_does_not_snap_global_pan_back_to_top(self):
        self.editor.setCursorPosition(8)
        self.app.processEvents()
        self.assertEqual(self.view.item_scroll(), 0)
        for _ in range(2):
            self.key(Qt.Key_Down, Qt.ControlModifier)
        bar = self.view.verticalScrollBar()
        before = bar.value()
        self.assertGreater(before, 48)
        self.assertTrue(self.view.viewport().rect().contains(self.editor.caret_rect().translated(self.editor.pos())))
        self.key(Qt.Key_Up)
        self.assertEqual(bar.value(), before)
        self.assertEqual(self.editor.cursorPosition(), 7)
        self.assertTrue(self.view.viewport().rect().contains(self.editor.caret_rect().translated(self.editor.pos())))

    def test_wrapping_discards_unwrapped_pan_and_restores_valid_caret(self):
        for _ in range(4):
            self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertGreater(self.view.verticalScrollBar().value(), 0)
        before = self.outline.to_dict()["nodes"]
        self.window.set_wrap_lines(True)
        self.app.processEvents()
        bar = self.view.verticalScrollBar()
        self.assertEqual((bar.value(), bar.maximum()), (0, 0))
        self.assertTrue(self.view.viewport().rect().contains(self.editor.caret_rect().translated(self.editor.pos())))
        self.window.set_wrap_lines(False)
        self.app.processEvents()
        self.assertEqual(self.view.verticalScrollBar().value(), 0)
        self.assertGreater(self.view.verticalScrollBar().maximum(), 0)
        self.assertEqual(self.outline.to_dict()["nodes"], before)

    def test_resize_clamps_pan_and_bottom_range_matches_remaining_content(self):
        bar = self.view.verticalScrollBar()
        old_maximum = bar.maximum()
        self.assertGreater(old_maximum, 0)
        bar.setValue(old_maximum)
        self.window.resize(800, 640)
        self.app.processEvents()
        self.assertLess(bar.maximum(), old_maximum)
        self.assertLessEqual(bar.value(), bar.maximum())
        bar.setValue(bar.maximum())
        self.app.processEvents()
        frame = self.view.field_rects(self.view.row_lookup[self.first])[0]
        end = frame.top() + self.editor._layout().height - self.view.item_scroll()
        self.assertAlmostEqual(end, self.view.viewport().height() - 24, delta=1)
        maximum = bar.maximum()
        for _ in range(3):
            self.key(Qt.Key_Down, Qt.ControlModifier)
        self.assertEqual((bar.value(), bar.maximum()), (maximum, maximum))


if __name__ == "__main__":
    unittest.main()
